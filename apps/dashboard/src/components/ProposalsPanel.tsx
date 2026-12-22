import { Ban, Check, Fingerprint, RotateCcw, SquareX, TriangleAlert, X } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type Decided, type Proposal } from "../api";
import { notDone } from "../outerSignIn";
import { PasskeyProblem, approveProposalWithPasskey } from "../passkey";
import { BTN, BTN_PRIMARY } from "./ui/AgentsKit";
import { Panel } from "./ui/Panel";

// What agents proposed in this workspace (F20 3b-2a/3c), on the workspace's Proposals tab (V1 review, 12 Dec).
// Nothing an agent proposes goes out until the Chairman approves it with Windows Hello; then its exact arguments
// are sent once. Each says which agent made it. The arguments were written by an agent: shown as plain text,
// never as markup.

const REASON: Record<string, string> = {
  "proposals.read_only": "Proposals need the database. Start the dashboard with --switches.",
  "proposals.store_unavailable": "The database did not answer. Is it running?",
  "proposal.unknown": "That proposal is not in this project.",
  "proposal.already_decided": "That proposal was already decided.",
  "proposal.held": "This proposal would carry something that must not leave, so it can never be approved.",
  "proposal.cannot_send": "Agent Zaaheen cannot send this kind of proposal yet.",
  "proposal.not_given": "The agent no longer has this tool (taken away, or its server changed). Nothing was sent.",
  "proposal.needs_passkey": "This needs Windows Hello.",
  "proposal.passkey_failed": "Windows Hello did not confirm it, so nothing was sent. Please try again.",
  "proposal.not_allowed": "Approving needs the database and your passkey.",
  "proposal.not_failed": "Only a proposal whose send failed can be proposed again.",
  "passkey.no_passkey": "Set up your passkey first (start the dashboard with --enrol-passkey).",
};
const PROBLEM: Record<PasskeyProblem["reason"], string> = {
  unsupported: "This browser can't use Windows Hello here. Use Edge or Chrome.",
  wrong_address: "Open the dashboard at http://localhost to use Windows Hello.",
  cancelled: "Windows Hello was closed, so nothing was sent.",
};

// Why a send did not go through, in plain words (the call's own verdict).
const OUTCOME: Record<string, string> = {
  "mcp_call.done": "Sent.",
  "mcp_call.error_answer": "The server answered that it failed.",
  "mcp_call.maybe_sent": "It went out, then the connection failed: the server may have acted on it.",
  "mcp_call.changed": "The server's tools had changed, so it was switched off and nothing was sent.",
  "mcp_call.customer_data": "It held customer data, so nothing was sent.",
  "mcp_call.secret": "It held a key or password, so nothing was sent.",
  "mcp_call.day_limit": "The server's daily limit was reached, so nothing was sent.",
  "mcp_call.paused": "The server is paused after failing several times, so nothing was sent.",
  "mcp_call.bad_arguments": "Its arguments no longer fit the tool, so nothing was sent.",
  "mcp_call.not_approved": "The server is no longer approved, so nothing was sent.",
};

const REACHED: Record<NonNullable<Proposal["reached"]>, string> = {
  yes: "It reached the server.",
  maybe: "It may have reached the server.",
  no: "It never left Agent Zaaheen.",
};

const STATUS: Record<Proposal["status"], string> = {
  proposed: "Waiting for you",
  approved: "Approved; the send did not finish",
  sent: "Sent",
  failed: "Not sent",
  rejected: "Rejected",
  expired: "Expired",
};

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code);
}

function when(iso: string | null): string {
  return iso === null ? "" : new Date(iso).toLocaleString();
}

// Who made a proposal, in words: the agent's title in this workspace, a built-in job by its name, or honest
// words when the agent is gone or the run is not known. An agent's title was chosen by a person: plain text.
const UUID_LIKE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export function madeBy(agent: string | null | undefined, titles: ReadonlyMap<string, string>): string {
  if (agent == null) return "an agent";
  const title = titles.get(agent);
  if (title !== undefined) return title;
  return UUID_LIKE.test(agent) ? "an agent no longer in this workspace" : `the ${agent} job`;
}

interface Props {
  slug: string;
  name: string;
  // How many wait for a decision, told after every read and decision (the Proposals tab's count).
  onWaiting?: ((waiting: number) => void) | undefined;
}

export function ProposalsPanel({ slug, name, onWaiting }: Props) {
  const [items, setItems] = useState<Proposal[] | null>(null);
  const [titles, setTitles] = useState<ReadonlyMap<string, string>>(new Map());
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api.proposals(slug).then(
      (data) => {
        if (live) setItems(data);
      },
      (failure: unknown) => {
        if (live) {
          setItems([]);
          setProblem(said(failure));
        }
      },
    );
    // The agents' titles, to say who made each one; without them it says "an agent".
    api.agents(slug).then(
      (data) => {
        if (live) setTitles(new Map(data.agents.map((a) => [a.id, a.title])));
      },
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [slug]);

  const waitingNow = items?.filter((p) => p.status === "proposed").length ?? null;
  useEffect(() => {
    if (waitingNow !== null) onWaiting?.(waitingNow);
  }, [waitingNow, onWaiting]);

  async function decide(change: () => Promise<Decided>) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      const done = await change();
      setItems(done.proposals);
      if (done.verdict === "proposal.sent") setNote("Sent once, exactly as proposed.");
      if (done.verdict === "proposal.send_failed")
        setNote(`Approved, but not sent. ${(done.outcome && OUTCOME[done.outcome]) ?? ""}`.trim());
      if (done.verdict === "proposal.rejected") setNote("Rejected. Nothing was sent.");
      if (done.verdict === "proposal.proposed_again") setNote("Proposed again. Approve it below when you are ready.");
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  if (items === null) {
    return (
      <Panel title="Agent proposals">
        <p className="text-[13px] text-muted">Loading proposals…</p>
      </Panel>
    );
  }
  const waiting = items.filter((p) => p.status === "proposed").length;

  return (
    <Panel title="Agent proposals" meta={`${String(waiting)} waiting`} bodyClassName="">
      <div className="flex flex-col gap-3 border-b border-line px-4 py-3">
        <p className="text-[13px] text-body">
          What {name}'s agents would do. Nothing goes out until you approve it with Windows Hello; then it is sent
          once, exactly as shown.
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
      {items.length === 0 ? (
        <p className="px-4 py-3.5 text-[13px] text-muted">No proposals yet.</p>
      ) : (
        <ul className="divide-y divide-line">
          {items.map((p) => (
            <li key={p.id} className="flex flex-col gap-2 px-4 py-3.5">
              <p className="font-medium text-ink">
                {p.server !== null && p.server_tool !== null ? `${p.server_tool} on ${p.server}` : p.tool}
              </p>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="inline-flex items-center gap-1 rounded border border-line-strong bg-well px-2 py-px text-xs text-body">
                  {STATUS[p.status]}
                </span>
                {p.tainted && (
                  <span className="inline-flex items-center gap-1 rounded border border-warn-line bg-warn-soft px-2 py-px text-xs text-ink">
                    <TriangleAlert className="size-3 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
                    Made after reading outside text
                  </span>
                )}
                {p.held && (
                  <span className="inline-flex items-center gap-1 rounded border border-alert-line bg-alert-soft px-2 py-px text-xs text-ink">
                    <Ban className="size-3 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
                    Held: can never go
                  </span>
                )}
              </div>
              <p className="text-xs text-muted">
                Made by {madeBy(p.agent, titles)} · proposed {when(p.created_at)}
              </p>
              <pre className="overflow-x-auto rounded-md border border-line bg-well px-3 py-2.5 font-mono text-xs whitespace-pre-wrap text-body">
                {JSON.stringify(p.arguments, null, 2)}
              </pre>
              {(p.status === "sent" || p.status === "failed") && (
                <p className="text-[13px] text-muted">
                  {p.outcome !== null && p.status === "failed" ? `${OUTCOME[p.outcome] ?? p.outcome} ` : ""}
                  {p.reached !== null ? REACHED[p.reached] : ""}
                </p>
              )}
              <div className="flex flex-wrap gap-2">
                {p.status === "proposed" && !p.held && (
                  <button
                    type="button"
                    className={BTN_PRIMARY}
                    disabled={busy}
                    onClick={() => void decide(() => approveProposalWithPasskey(slug, p.id))}
                  >
                    <Fingerprint className="size-4" aria-hidden="true" />
                    Approve with Windows Hello
                  </button>
                )}
                {p.status === "proposed" && (
                  <button
                    type="button"
                    className={BTN}
                    disabled={busy}
                    onClick={() => void decide(() => api.rejectProposal(slug, p.id))}
                  >
                    <X className="size-4" aria-hidden="true" />
                    Reject
                  </button>
                )}
                {p.status === "failed" && (
                  <button
                    type="button"
                    className={BTN}
                    disabled={busy}
                    onClick={() => void decide(() => api.proposeAgain(slug, p.id))}
                  >
                    <RotateCcw className="size-4" aria-hidden="true" />
                    Propose again
                  </button>
                )}
                {p.status === "sent" && (
                  <span className="inline-flex items-center gap-1 text-[13px] text-ok">
                    <Check className="size-4" aria-hidden="true" />
                    Sent {when(p.finished_at)}
                  </span>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
