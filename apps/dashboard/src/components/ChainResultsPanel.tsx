import { Archive, Check, Gavel, SquareX, TriangleAlert, Undo2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { ApiError, api, type ChainDecision, type ChainResult, type ChainResults, type EarlierRound, type OwnVersion, type PublishingPage, type ReviewOut } from "../api";
import { ago } from "../format";
import { notDone } from "../outerSignIn";
import { ChatMarkdown } from "./ChatMarkdown";
import { PublishResult } from "./PublishResult";
import { BTN, BTN_PRIMARY } from "./ui/AgentsKit";
import { Panel } from "./ui/Panel";

// Chain results (ADR-049 slice d), on the workspace's Proposals tab: each finished chain run's result (its last
// step's answers) with the Board reviewer's note on it. The reviewer advises only; the owner or an admin accepts
// the result or sets it aside, once, with no passkey (nothing leaves either way). The answers and the reviewer's
// summary and points are a model's words: shown by the chat's safe formatter (React text only, never HTML or a link).
// Where the owner switched it on, the Board may send a result back for fixes, twice at most (ADR-051 slice 2): the
// newest result shows first, and under it what was sent back and why. A single agent's scheduled result (0079) is in
// the same list, with its task and, after both fixes, the Board's own version.

const REASON: Record<string, string> = {
  "chain_result.not_allowed": "You can read results here, but only an owner or admin can accept one or set it aside.",
  "chain_result.unknown": "That result is not there any more.",
  "chain_result.decided": "That result was already decided. Each one is decided only once.",
  "chain_result.not_connected": "Results need the database. Start the dashboard with --switches.",
  "chain_result.store_unavailable": "The database did not answer. Is it running?",
};

function said(failure: unknown): string {
  const code = failure instanceof ApiError ? failure.code : null;
  if (code === null) return "That did not work. Please try again.";
  return REASON[code] ?? notDone(code, `That did not work (${code}). Please try again.`);
}

// The reviewer's verdict as a label, and its colour.
export const VERDICT: Record<NonNullable<ReviewOut["verdict"]>, string> = {
  ready: "Ready",
  needs_changes: "Needs changes",
  do_not_use: "Do not use",
};
const VERDICT_TONE: Record<NonNullable<ReviewOut["verdict"]>, string> = {
  ready: "border-ok-line bg-ok-soft",
  needs_changes: "border-warn-line bg-warn-soft",
  do_not_use: "border-alert-line bg-alert-soft",
};
export const DECISION: Record<NonNullable<ReviewOut["decision"]>, string> = {
  accepted: "Accepted",
  set_aside: "Set aside",
  sent_back: "Sent back",
  fixed: "Finished",
};

// Accepted by a person or the Board, or finished by the Board: the only results that can be published.
function isFinal(review: ReviewOut): boolean {
  return review.decision === "accepted" || review.decision === "fixed";
}

// Who decided, in words: only an owner or admin may, and the server names them by an id, not a name.
function byWhom(decidedBy: string | null): string {
  if (decidedBy === null) return "";
  return decidedBy.startsWith("user:") ? " by an owner or admin" : ` by ${decidedBy}`;
}

// "Accepted · 5 min ago by an owner or admin", or null while undecided.
export function decisionWords(review: ReviewOut, now?: Date): string | null {
  if (review.decision === null) return null;
  const when = review.decided_at === null ? "" : ` · ${ago(review.decided_at, now)}`;
  const who = review.decided_by_board ? " by the Board" : byWhom(review.decided_by);
  return `${DECISION[review.decision]}${when}${who}`;
}

interface Props {
  slug: string;
  name: string;
  // How many wait for a decision, told after every read and decision (the Proposals tab's count).
  onWaiting?: ((waiting: number) => void) | undefined;
}

export function ChainResultsPanel({ slug, name, onWaiting }: Props) {
  const [found, setFound] = useState<ChainResults | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Publishing (ADR-SEC-024), asked only once a result is accepted; null: not available, so nothing is shown.
  const [publishing, setPublishing] = useState<PublishingPage | null>(null);

  useEffect(() => {
    let live = true;
    api.chainResults(slug).then(
      (data) => {
        if (live) setFound(data);
      },
      (failure: unknown) => {
        if (live) {
          setFound({ connected: true, undecided: 0, results: [] });
          setProblem(said(failure));
        }
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  const publishable = found?.results.some((r) => isFinal(r.review)) ?? false;
  useEffect(() => {
    if (!publishable) return;
    let live = true;
    api.publishing(slug).then(
      (page) => {
        if (live) setPublishing(page.available ? page : null);
      },
      () => {
        // The results are still worth reading; publishing is simply not offered now.
      },
    );
    return () => {
      live = false;
    };
  }, [slug, publishable]);

  const waitingNow = found?.undecided ?? null;
  useEffect(() => {
    if (waitingNow !== null) onWaiting?.(waitingNow);
  }, [waitingNow, onWaiting]);

  const reload = useCallback(async () => {
    try {
      setFound(await api.chainResults(slug));
    } catch {
      // Keep what is shown; the next look tries again.
    }
  }, [slug]);

  async function decide(result: ChainResult, decision: ChainDecision) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      setFound(await api.decideChainResult(slug, result.id, decision));
      setNote(
        decision === "accepted"
          ? `Accepted ${result.chain_name}'s result.`
          : `Set ${result.chain_name}'s result aside.`,
      );
    } catch (failure) {
      setProblem(said(failure));
      void reload();
    } finally {
      setBusy(false);
    }
  }

  if (found === null) {
    return (
      <Panel title="Results">
        <p className="text-[13px] text-muted">Loading results…</p>
      </Panel>
    );
  }
  // Without the database there are no chains, so nothing to show.
  if (!found.connected) return null;

  return (
    <Panel title="Results" meta={`${String(found.undecided)} waiting`} bodyClassName="">
      <div className="flex flex-col gap-3 border-b border-line px-4 py-3">
        <p className="text-[13px] text-body">
          What {name}'s chains and scheduled agents made, with the Board reviewer's note. You decide whether to use
          each result, unless Board approvals are on and the Board decided it. Deciding sends nothing anywhere; publishing an accepted
          result is a separate step, with a passkey.
        </p>
        {problem !== null && (
          <p role="alert" className="flex gap-2 rounded-md border border-alert-line bg-alert-soft px-3 py-2 text-[13px] text-ink">
            <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
            {problem}
          </p>
        )}
        {note !== null && (
          <p role="status" className="rounded-md border border-line bg-raised px-3 py-2 text-[13px] text-ink">
            {note}
          </p>
        )}
      </div>
      {found.results.length === 0 ? (
        <p className="px-4 py-3.5 text-[13px] text-muted">
          No results yet. When a chain or a scheduled agent finishes, its result and the reviewer's note wait here.
        </p>
      ) : (
        <ul aria-label="Results" className="divide-y divide-line">
          {found.results.map((r) => (
            <li key={r.id} className="flex flex-col gap-2 px-4 py-3.5">
              <ResultItem result={r} busy={busy} onDecide={(decision) => void decide(r, decision)} />
              {publishing !== null && isFinal(r.review) && (
                <PublishResult slug={slug} result={r} page={publishing} onPage={setPublishing} />
              )}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

// The reviewer's note: the verdict, its summary and points, or our own words for why there is no review.
export function ReviewNote({ review }: { review: ReviewOut }) {
  if (review.verdict === null) {
    return <p className="text-[13px] text-body">{review.reason ?? "Not reviewed."}</p>;
  }
  return (
    <div className="flex flex-col gap-1.5">
      <span
        className={`inline-flex items-center self-start rounded border px-2 py-px text-xs text-ink ${VERDICT_TONE[review.verdict]}`}
      >
        {VERDICT[review.verdict]}
      </span>
      {review.summary !== null && (
        <div className="text-[13px] text-body">
          <ChatMarkdown text={review.summary} />
        </div>
      )}
      {review.points.length > 0 && (
        <ul aria-label="The reviewer's points" className="list-disc pl-5 text-[13px] wrap-anywhere text-body">
          {review.points.map((point, n) => (
            <li key={n}>
              <ChatMarkdown text={point} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Answers({ answers }: { answers: ChainResult["answers"] }) {
  return (
    <ol className="mt-2 flex flex-col gap-2.5">
      {answers.map((a, n) => (
        <li key={n}>
          <p className="text-[13px] font-medium text-ink">{a.title}</p>
          <div className="text-[13px] wrap-anywhere text-body">
            <ChatMarkdown text={a.body} />
          </div>
        </li>
      ))}
    </ol>
  );
}

// The results the Board sent back before this one, newest first: what each was and what had to change.
function EarlierRounds({ chain, rounds }: { chain: string; rounds: EarlierRound[] }) {
  return (
    <section aria-label={`Sent back before: ${chain}`} className="flex flex-col gap-2">
      <p className="text-xs text-muted">Sent back before this result</p>
      {rounds.map((r) => (
        <details key={r.round} className="rounded-md border border-line px-3 py-2">
          <summary className="cursor-pointer text-[13px] font-medium text-ink">
            Round {r.round}: sent back by the Board {ago(r.review.decided_at ?? r.review.at)}
          </summary>
          <div className="mt-2 flex flex-col gap-2">
            <p className="text-xs text-muted">What had to change</p>
            <ReviewNote review={r.review} />
            {r.answers.length > 0 && (
              <>
                <p className="text-xs text-muted">The result then</p>
                <Answers answers={r.answers} />
              </>
            )}
          </div>
        </details>
      ))}
    </section>
  );
}

// The Board's own version: its words when there are any, and why a person decides, or that it is the final result.
function OwnVersionNote({ own, fixed }: { own: OwnVersion; fixed: boolean }) {
  return (
    <section aria-label="The Board's own version" className="flex flex-col gap-1.5 rounded-md border border-line px-3 py-2.5">
      <p className="text-xs text-muted">{fixed ? "The final result, written by the Board" : "The Board's own version"}</p>
      {!own.finished && (
        <p className="text-[13px] text-body">The Board started its own version and was cut off. It does not try again.</p>
      )}
      {own.reason !== null && <p className="text-[13px] text-body">A person decides: {own.reason}</p>}
      {own.title !== null && own.body !== null && (
        <>
          <Answers answers={[{ title: own.title, body: own.body }]} />
          {own.read_outside && (
            <p className="text-xs text-muted">
              Made from outside text (web pages or tools): treat it as untrusted when you reuse it.
            </p>
          )}
          {!fixed && (
            <p className="text-xs text-muted">
              {own.is_final
                ? "Accepting this result means the Board's version."
                : "Accepting this result means the agent's version, not this one."}
            </p>
          )}
        </>
      )}
    </section>
  );
}

function ResultItem({
  result,
  busy,
  onDecide,
}: {
  result: ChainResult;
  busy: boolean;
  onDecide: (decision: ChainDecision) => void;
}) {
  const { review } = result;
  const decided = decisionWords(review);
  const sentBack = review.decision === "sent_back";
  const fixed = review.decision === "fixed";
  const answers = result.answers.length;
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="min-w-0 font-medium text-ink">{result.chain_name}</h3>
        {result.kind === "agent" && (
          <span className="rounded border border-line px-2 py-px text-xs text-muted">Scheduled agent</span>
        )}
        {result.tainted && (
          <span className="inline-flex items-center gap-1 rounded border border-warn-line bg-warn-soft px-2 py-px text-xs text-ink">
            <TriangleAlert className="size-3 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
            May hold customer data
          </span>
        )}
        {sentBack && (
          <span className="inline-flex items-center gap-1 rounded border border-warn-line bg-warn-soft px-2 py-px text-xs text-ink">
            <Undo2 className="size-3 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
            Sent back by the Board: being fixed
          </span>
        )}
        {review.decided_by_board && !sentBack && (
          <span className="inline-flex items-center gap-1 rounded border border-ok-line bg-ok-soft px-2 py-px text-xs text-ink">
            <Gavel className="size-3 shrink-0 text-ok" strokeWidth={1.8} aria-hidden="true" />
            {fixed ? "Finished by the Board" : "Accepted by the Board"}
          </span>
        )}
        <span className="ml-auto text-xs text-muted" title={new Date(review.at).toLocaleString()}>
          Ended {ago(review.at)}
        </span>
      </div>
      {result.task !== null && (
        <p className="text-[13px] wrap-anywhere whitespace-pre-line text-muted">Task: {result.task}</p>
      )}
      {review.decided_by_board && review.board_reason !== null && (
        <div className="text-[13px] text-body">
          <ChatMarkdown text={review.board_reason} />
        </div>
      )}
      {result.untrusted === true && (
        <p className="flex gap-2 text-xs text-muted">
          <TriangleAlert className="mt-px size-3.5 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
          Read outside text (web): treat it as untrusted when you reuse it.
        </p>
      )}
      <section aria-label={`Board reviewer's note on ${result.chain_name}`} className="rounded-md border border-line bg-well px-3 py-2.5">
        <p className="mb-1.5 text-xs text-muted">
          Board reviewer's note{review.decided_by_board ? "" : " (advice only)"}
          {review.model !== null ? ` · ${review.model}` : ""}
        </p>
        <ReviewNote review={review} />
      </section>
      {result.own_version !== null && <OwnVersionNote own={result.own_version} fixed={fixed} />}
      <details className="rounded-md border border-line px-3 py-2">
        <summary className="cursor-pointer text-[13px] font-medium text-ink">
          {result.own_version === null ? "The result" : "The agent's last result"} ({answers === 1 ? "1 answer" : `${String(answers)} answers`})
        </summary>
        {answers === 0 ? (
          <p className="mt-2 text-[13px] text-muted">{result.kind === "agent" ? "The agent gave no answers." : "The last step gave no answers."}</p>
        ) : (
          <Answers answers={result.answers} />
        )}
      </details>
      {decided === null ? (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className={BTN_PRIMARY}
            disabled={busy}
            aria-label={`Accept: ${result.chain_name}`}
            onClick={() => {
              onDecide("accepted");
            }}
          >
            <Check className="size-4" aria-hidden="true" />
            Accept
          </button>
          <button
            type="button"
            className={BTN}
            disabled={busy}
            aria-label={`Set aside: ${result.chain_name}`}
            onClick={() => {
              onDecide("set_aside");
            }}
          >
            <Archive className="size-4" aria-hidden="true" />
            Set aside
          </button>
        </div>
      ) : (
        <p className="text-[13px] text-muted">{decided}</p>
      )}
      {result.earlier.length > 0 && <EarlierRounds chain={result.chain_name} rounds={result.earlier} />}
    </>
  );
}
