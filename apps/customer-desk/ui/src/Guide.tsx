// "Start here": one step at a time, in a strip of its own beside the app, so it never lies over a button.
import { Check, X } from "lucide-react";
import { useState } from "react";

import { BUTTON, BUTTON_PRIMARY, FOCUS_RING } from "../../../dashboard/src/components/ui/controlStyles";
import { openStep, pickStep, showGuide, useGuide } from "./guideState";
import { STEPS } from "./guideSteps";
import { useInWorkspace } from "./setupState";
import { useSignedIn } from "./signedIn";

export function Guide() {
  const signedIn = useSignedIn();
  const inWorkspace = useInWorkspace();
  const { open, at, done } = useGuide();
  const [lost, setLost] = useState(false);
  const step = STEPS[at];
  if (!signedIn || !inWorkspace || !open || step === undefined) return null;
  const left = STEPS.findIndex((_, n) => !done.includes(n)); // the first one still open
  const next = done.includes(at) && left !== -1;

  return (
    <section
      aria-label="Start here"
      className="relative flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-line-strong bg-panel py-2.5 pr-12 pl-4 max-[859.98px]:order-last max-[859.98px]:border-t min-[860px]:flex-nowrap min-[860px]:border-b"
    >
      <ol className="flex shrink-0 items-center gap-1" aria-label={`Steps, ${String(done.length)} of ${String(STEPS.length)} done`}>
        {STEPS.map((one, n) => {
          const ticked = done.includes(n);
          return (
            <li key={one.title}>
              <button
                type="button"
                aria-label={`Step ${String(n + 1)}: ${one.title}${ticked ? ", done" : ""}`}
                aria-current={n === at ? "step" : undefined}
                title={one.title}
                onClick={() => {
                  setLost(false);
                  pickStep(n);
                }}
                className={[
                  "grid size-8 place-items-center rounded-full border font-mono text-[12.5px] aria-[current=step]:border-2 aria-[current=step]:border-brand",
                  ticked ? "border-ok-line bg-ok-soft text-ok" : "border-line-strong text-body hover:text-ink",
                  FOCUS_RING,
                ].join(" ")}
              >
                {ticked ? <Check className="size-4" strokeWidth={2.4} aria-hidden="true" /> : n + 1}
              </button>
            </li>
          );
        })}
      </ol>
      <p
        role="status"
        className="max-w-[88ch] min-w-0 text-[13px] text-body max-[859.98px]:order-last max-[859.98px]:-mr-8 max-[859.98px]:basis-full min-[860px]:flex-1"
      >
        {left === -1 && <strong className="font-semibold text-ok">All steps done. Look around as you like. </strong>}
        <strong className="font-semibold text-ink">{step.title}.</strong>{" "}
        {lost ? "This place did not open. Please open it from the menu." : step.text}
      </p>
      <div className="flex shrink-0 gap-2 max-[859.98px]:ml-auto">
        <button
          type="button"
          className={`${next ? `${BUTTON} max-[859.98px]:hidden` : BUTTON_PRIMARY} min-h-9 whitespace-nowrap`}
          onClick={() => {
            void openStep(at).then((found) => {
              setLost(!found);
            });
          }}
        >
          Show me
        </button>
        {next && (
          <button
            type="button"
            className={`${BUTTON_PRIMARY} min-h-9 whitespace-nowrap`}
            onClick={() => {
              setLost(false);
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
