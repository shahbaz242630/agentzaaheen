// The first thing a judge sees: what this is, in one picture, and one button.
import { ArrowRight, LoaderCircle, UserRound } from "lucide-react";
import { useEffect, useRef } from "react";

import { BrandMark } from "../../../dashboard/src/components/ui/BrandMark";
import { BUTTON_PRIMARY } from "../../../dashboard/src/components/ui/controlStyles";
import { AgentIcon } from "../../../dashboard/src/components/agentIcons";
import type { SetupState } from "./setupApi";
import { Problem } from "./SetupFrame";
import { roleOf } from "./setupRoles";

const NEXT = [
  ["Bring your business", "Here it is a sample one, ready to use."],
  ["The scout reads it", "It says which agents would help, and why."],
  ["Choose your team", "You approve every agent."],
  ["Connect five areas", "Email, monitoring, code, content and payments."],
] as const;

interface Props {
  team: SetupState["team"];
  busy: boolean;
  problem: string | null;
  onStart: () => void;
}

export function Welcome({ team, busy, problem, onStart }: Props) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
  }, []);
  return (
    <main className="min-h-0 flex-1 overflow-y-auto">
      <div className="setup-rise mx-auto grid min-h-full w-full max-w-[1120px] items-center gap-x-14 gap-y-8 px-5 py-7 min-[860px]:px-8 min-[980px]:grid-cols-2">
        <div>
          <h1 ref={heading} tabIndex={-1} className="text-[32px] leading-[1.15] font-semibold tracking-[-0.025em] text-balance text-ink outline-none max-[519.98px]:text-[27px]">
            AI agents that run your daily work, with you in charge
          </h1>
          <p className="mt-3 max-w-[54ch] text-[15px] text-body">
            Agent Zaaheen gives your business a team of AI agents that works around the clock and learns from your
            corrections. Nothing goes out without your yes.
          </p>
          <div className="mt-5">
            {problem !== null && <Problem>{problem}</Problem>}
            <button type="button" aria-disabled={busy} className={`${BUTTON_PRIMARY} min-h-11 px-5 text-[14.5px]`} onClick={onStart}>
              Start set-up
              {busy ? (
                <LoaderCircle className="size-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />
              ) : (
                <ArrowRight className="size-4" aria-hidden="true" />
              )}
            </button>
            <p className="mt-2 text-[13px] text-muted">Four short steps, about two minutes. No account or key is needed.</p>
          </div>
          <ol className="mt-6 border-t border-line">
            {NEXT.map(([title, text], n) => (
              <li key={title} className="flex gap-3 border-b border-line py-2 text-[13.5px]">
                <span className="figure w-4 shrink-0 text-muted">{n + 1}</span>
                <span className="text-body">
                  <strong className="font-medium text-ink">{title}.</strong> {text}
                </span>
              </li>
            ))}
          </ol>
        </div>
        <Picture team={team} />
      </div>
    </main>
  );
}

const BOX = "rounded-lg border border-line bg-panel shadow-panel";
const WIRE = "mx-auto h-5 w-px bg-line-strong";

// Who does what: the owner, the Board, the agents.
function Picture({ team }: { team: SetupState["team"] }) {
  return (
    <figure aria-label="How it works: you lead the Board, and the Board leads the agents" className="min-w-0">
      <div className={`${BOX} mx-auto flex w-full max-w-[22rem] items-center gap-3 px-4 py-3`}>
        <span className="grid size-[34px] shrink-0 place-items-center rounded-[7px] bg-raised text-ink" aria-hidden="true">
          <UserRound className="size-[18px]" strokeWidth={1.8} />
        </span>
        <span>
          <strong className="block text-[14px] font-semibold text-ink">You</strong>
          <span className="block text-[13px] text-body">Have the last word on every step</span>
        </span>
      </div>
      <div className={WIRE} />
      <div className={`${BOX} mx-auto flex w-full max-w-[22rem] items-center gap-3 px-4 py-3`}>
        <BrandMark className="size-[34px]" />
        <span>
          <strong className="block text-[14px] font-semibold text-ink">The Board</strong>
          <span className="block text-[13px] text-body">Gives out the work and checks the results</span>
        </span>
      </div>
      <div className={WIRE} />
      <ul className={`${BOX} divide-y divide-line`}>
        {team.map((one) => (
          <li key={one.area} className="flex items-center gap-3 px-4 py-2.5">
            <AgentIcon roleId={roleOf(one.area)} />
            <span className="min-w-0">
              <strong className="block text-[13.5px] font-medium text-ink">{one.agent}</strong>
              <span className="block text-[12.5px] text-muted">{one.what}</span>
            </span>
          </li>
        ))}
      </ul>
    </figure>
  );
}
