// One slim line over the app (on Home the page itself says it, HomeView) about the team's round: ready, at work, or what it did in the real numbers.
import { Check, ChevronRight, Play, Store, TriangleAlert } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";

import { ApiError, api } from "../../../dashboard/src/api";
import { BUTTON, BUTTON_PRIMARY } from "../../../dashboard/src/components/ui/controlStyles";
import { notDone } from "./demoWords";
import { openPlace } from "./guideState";
import { LIVE } from "./guideSteps";
import { useHomeTells } from "./homeTells";
import { SETUP_MOVED, useRounds } from "./live";
import { type Round, type Setup, forgetSetup, readSetup, useSetup } from "./setupState";
import { useSignedIn } from "./signedIn";

const LOOK_MS = 1500; // while the team works, beside what the server tells by itself
const FAILED = "That did not work. Please try again.";

const count = (n: number, one: string, more = `${one}s`) => `${String(n)} ${n === 1 ? one : more}`;

// What the round did, in the numbers the project's own pages show. A part with nothing in it is left out.
export function didWords(round: Round): string[] {
  const { emails_read, replies_waiting, posts_waiting, left_to_you, website_faults } = round;
  const drafts = [
    ...(replies_waiting > 0 ? [count(replies_waiting, "reply", "replies")] : []),
    ...(posts_waiting > 0 ? [count(posts_waiting, "post")] : []),
  ];
  const one = replies_waiting + posts_waiting === 1;
  return [
    ...(emails_read > 0 ? [`${count(emails_read, "email")} read`] : []),
    ...(drafts.length > 0 ? [`${drafts.join(" and ")} ${one ? "waits" : "wait"} for your yes`] : []),
    ...(left_to_you > 0 ? [`${count(left_to_you, "email")} left to you`] : []),
    ...(website_faults > 0 ? [`${count(website_faults, "website fault")} found`] : []),
  ];
}

// Only while signed in: before that the server tells nothing, and a refused listener would stay deaf (./live).
export function RoundStrip() {
  return useSignedIn() ? <Strip /> : null;
}

function Strip() {
  const rounds = useRounds();
  const setup = useSetup();
  const working = setup?.round.state === "working";

  useEffect(() => {
    const read = () => void readSetup();
    read();
    window.addEventListener(SETUP_MOVED, read);
    return () => {
      window.removeEventListener(SETUP_MOVED, read);
    };
  }, [rounds]);
  useEffect(() => forgetSetup, []);

  useEffect(() => {
    if (!working) return;
    const timer = window.setInterval(() => void readSetup(), LOOK_MS);
    return () => {
      window.clearInterval(timer);
    };
  }, [working]);

  const atHome = useHomeTells();
  if (setup == null || setup.stage !== "workspace" || atHome) return null;
  const { round } = setup;
  if (!canRun(round)) return null;
  return (
    <section
      aria-label="Your team's round"
      className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-b border-line bg-brand-soft px-4 py-2 text-[13px] text-body"
    >
      <Mark state={round.state} />
      <div role="status" className="min-w-0 flex-1 basis-52">
        <strong className="font-semibold text-ink">{titleOf(round)}</strong> {saidOf(round)}
      </div>
      {round.state === "working" && <Steps at={round.step} of={round.steps} />}
      <RoundActions setup={setup}>{round.state === "done" && !setup.others && <ShowOthers />}</RoundActions>
    </section>
  );
}

// Nothing here to run: the visitor took the full round away before it ever ended.
export const canRun = (round: Round) => round.chain_id !== null || round.state === "done";

export function titleOf(round: Round): string {
  if (round.state === "working") return `${round.agent ?? "Your team"} is at work.`;
  if (round.state === "failed") return "Your team stopped before the end.";
  return round.state === "done" ? "Your team is done." : "Your team is ready.";
}

function saidOf(round: Round): string {
  if (round.state === "working") return `Step ${String(Math.max(1, round.step))} of ${String(round.steps)}`;
  if (round.state === "failed") return "What is already done stays.";
  if (round.state === "never") return "The agents work one after the other, and the Board checks each draft.";
  const did = didWords(round);
  return did.length > 0 ? `${did.join(", ")}.` : "Nothing new was found.";
}

// What the owner may do about the round now, and what went wrong with it.
export function RoundActions({ setup, children }: { setup: Setup; children?: ReactNode }) {
  const { round } = setup;
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function act(step: () => Promise<unknown>) {
    setBusy(true);
    setProblem(null);
    try {
      await step();
      await readSetup();
    } catch (failure) {
      setProblem(notDone(failure instanceof ApiError ? failure.code : null, FAILED));
    }
    setBusy(false);
  }
  const chain = round.chain_id;
  const run = () => void act(() => api.runChain("desert-rose", chain ?? ""));
  const review = () => void openPlace({ project: LIVE, tab: "Proposals" });

  if (round.state === "working" || !canRun(round)) return null;
  return (
    <div className="flex flex-wrap items-center gap-2">
      {problem !== null && (
        <p role="alert" className="basis-full text-[13px] text-alert">
          {problem}
        </p>
      )}
      {round.state === "done" ? (
        <Action onClick={review}>
          Review
          <ChevronRight className="size-4" aria-hidden="true" />
        </Action>
      ) : (
        <Action onClick={run} busy={busy} mark="run">
          <Play className="size-4" aria-hidden="true" />
          {round.state === "failed" ? "Run again" : "Run now"}
        </Action>
      )}
      {children}
    </div>
  );
}

// Adds the sample businesses that are not there yet, then shows all four on Home.
export function ShowOthers() {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState(false);

  async function show() {
    setBusy(true);
    setProblem(false);
    try {
      const answer = await fetch("/api/setup/others", { method: "POST", headers: { "X-AgentZaaheen-Request": "1" } });
      if (!answer.ok) throw new Error(String(answer.status));
      window.dispatchEvent(new Event("focus")); // Home and the menu read their projects again
      await openPlace("Home");
      await readSetup();
    } catch {
      setProblem(true);
    }
    setBusy(false);
  }
  return (
    <div>
      <Action onClick={() => void show()} busy={busy} plain>
        <Store className="size-4" aria-hidden="true" />
        See it with four businesses
      </Action>
      {problem && (
        <p role="alert" className="mt-1 text-[13px] text-alert">
          {FAILED}
        </p>
      )}
    </div>
  );
}

interface ActionProps {
  onClick: () => void;
  busy?: boolean;
  plain?: boolean;
  mark?: string; // what the guide finds it by
  children: ReactNode;
}

function Action({ onClick, busy = false, plain = false, mark, children }: ActionProps) {
  return (
    <button
      type="button"
      disabled={busy}
      data-demo={mark}
      onClick={onClick}
      className={`${plain ? BUTTON : BUTTON_PRIMARY} min-h-9 whitespace-nowrap`}
    >
      {children}
    </button>
  );
}

export function Mark({ state }: { state: Round["state"] }) {
  const shape = "size-4 shrink-0 max-[859.98px]:hidden";
  if (state === "done") return <Check className={`${shape} text-ok`} strokeWidth={2.4} aria-hidden="true" />;
  if (state === "failed") return <TriangleAlert className={`${shape} text-warn`} aria-hidden="true" />;
  return (
    <span className={`${shape} grid place-items-center`} aria-hidden="true">
      <span className={`size-2 rounded-full bg-brand ${state === "working" ? "motion-safe:animate-pulse" : ""}`} />
    </span>
  );
}

// The steps as short bars: done, at work, still to come.
export function Steps({ at, of }: { at: number; of: number }) {
  return (
    <span className="flex min-h-9 items-center gap-1" aria-hidden="true">
      {Array.from({ length: of }, (_, n) => (
        <span
          key={n}
          className={`h-1.5 w-7 rounded-full ${
            n + 1 < at ? "bg-brand" : n + 1 === Math.max(1, at) ? "bg-brand motion-safe:animate-pulse" : "bg-line-strong"
          }`}
        />
      ))}
    </span>
  );
}
