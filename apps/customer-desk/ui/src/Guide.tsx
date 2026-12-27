// "Start here": one step at a time, in a strip of its own beside the app, so it never lies over a button.
import { Check, X } from "lucide-react";
import { useState } from "react";

import { BUTTON, BUTTON_PRIMARY, FOCUS_RING } from "../../../dashboard/src/components/ui/controlStyles";
import { openStep, pickStep, showGuide, type Shown, useGuide, useSteps } from "./guideState";
import { STEPS } from "./guideSteps";
import { useInWorkspace, useSetup } from "./setupState";
import { useSignedIn } from "./signedIn";

// Why a step's part is not there: the team has not worked yet, works now, or left nothing of the kind.
function why(state: string | undefined): string {
  if (state === "never") return "The team has not worked yet. Do step 1 first.";
  if (state === "working") return "The team is still at work. Press Show me again when it is done.";
  return "Nothing of this kind waits right now. Run the team again, or go on to the next step.";
}

export function Guide() {
  const signedIn = useSignedIn();
  const inWorkspace = useInWorkspace();
  const { open, at: kept, done: ticks } = useGuide();
  const steps = useSteps();
  const round = useSetup()?.round.state;
  // What "Show me" found counts only as long as the round is as it was then.
  const [found, setFound] = useState<{ shown: Shown; round: string | undefined }>({ shown: "seen", round });
  const shown = found.round === round ? found.shown : "seen";
  const setShown = (now: Shown) => {
    setFound({ shown: now, round });
  };
  const at = steps.includes(kept) ? kept : (steps[0] ?? 0);
  const again = round === "done" || round === "failed"; // so the button says
  const done = ticks.filter((n) => steps.includes(n));
  const step = STEPS[at];
  if (!signedIn || !inWorkspace || !open || step === undefined) return null;
  const left = steps.find((n) => !done.includes(n)); // the first one still open
  const next = done.includes(at) && left !== undefined;

  return (
    <section
      aria-label="Start here"
      className="relative flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1.5 border-line-strong bg-panel py-2.5 max-[859.98px]:py-2 pr-12 pl-4 max-[859.98px]:order-last max-[859.98px]:border-t min-[860px]:flex-nowrap min-[860px]:border-b"
    >
      <ol className="flex shrink-0 items-center gap-1" aria-label={`Steps, ${String(done.length)} of ${String(steps.length)} done`}>
        {steps.map((n, place) => {
          const one = STEPS[n];
          if (one === undefined) return null;
          const ticked = done.includes(n);
          return (
            <li key={one.title}>
              <button
                type="button"
                aria-label={`Step ${String(place + 1)}: ${one.title}${ticked ? ", done" : ""}`}
                aria-current={n === at ? "step" : undefined}
                title={one.title}
                onClick={() => {
                  setShown("seen");
                  pickStep(n);
                }}
                className={[
                  "grid size-8 max-[859.98px]:size-7 place-items-center rounded-full border font-mono text-[12.5px] aria-[current=step]:border-2 aria-[current=step]:border-brand",
                  ticked ? "border-ok-line bg-ok-soft text-ok" : "border-line-strong text-body hover:text-ink",
                  FOCUS_RING,
                ].join(" ")}
              >
                {ticked ? <Check className="size-4" strokeWidth={2.4} aria-hidden="true" /> : place + 1}
              </button>
            </li>
          );
        })}
      </ol>
      <p
        role="status"
        className="max-w-[88ch] min-w-0 text-[13px] text-body max-[859.98px]:order-last max-[859.98px]:-mr-8 max-[859.98px]:basis-full min-[860px]:flex-1"
      >
        {left === undefined && <strong className="font-semibold text-ok">All steps done. Look around as you like. </strong>}
        <strong className="font-semibold text-ink">{step.title}.</strong>{" "}
        {shown === "lost" ? "This place did not open. Please open it from the menu." : shown === "empty" ? why(round) : <span className={next ? "max-[859.98px]:hidden" : ""}>{again ? step.text.replace("Run now", "Run again") : step.text}</span>}
      </p>
      <div className="flex shrink-0 gap-2 max-[859.98px]:ml-auto">
        <button
          type="button"
          className={`${next ? `${BUTTON} max-[859.98px]:hidden` : BUTTON_PRIMARY} min-h-9 whitespace-nowrap`}
          onClick={() => {
            void openStep(at).then(setShown);
          }}
        >
          Show me
        </button>
        {next && (
          <button
            type="button"
            className={`${BUTTON_PRIMARY} min-h-9 whitespace-nowrap`}
            onClick={() => {
              setShown("seen");
              pickStep(left);
            }}
          >
            Next step
          </button>
        )}
      </div>
      <button
        type="button"
        aria-label="Close the guide"
        onClick={() => {
          showGuide(false);
        }}
        className={`absolute top-1.5 right-2 grid size-9 place-items-center rounded-md text-muted hover:bg-raised hover:text-ink min-[860px]:top-1/2 min-[860px]:-translate-y-1/2 ${FOCUS_RING}`}
      >
        <X className="size-4" aria-hidden="true" />
      </button>
    </section>
  );
}
