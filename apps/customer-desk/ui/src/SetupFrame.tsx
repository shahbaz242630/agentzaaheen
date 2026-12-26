// What stays while the steps change: the product's name and the way out above, the line that shows how far the judge
// is, and the buttons below, always in sight.
import { ArrowLeft, Check, LoaderCircle, TriangleAlert } from "lucide-react";
import { type ReactNode, useEffect, useRef } from "react";

import { BrandMark } from "../../../dashboard/src/components/ui/BrandMark";
import { BUTTON, BUTTON_GHOST, BUTTON_PRIMARY } from "../../../dashboard/src/components/ui/controlStyles";
import { ThemeToggle } from "../../../dashboard/src/components/ui/ThemeToggle";
import type { At } from "./setupPlace";

const WIDE = "mx-auto w-full max-w-[1120px] px-5 min-[860px]:px-8";
const TALL = "min-h-10 whitespace-nowrap px-4 max-[859.98px]:min-h-11";
const STEPS: readonly { at: At; name: string }[] = [
  { at: "bring", name: "Your business" },
  { at: "scout", name: "The scout" },
  { at: "team", name: "Your team" },
  { at: "connect", name: "Connections" },
];

export interface Act {
  label: string;
  onClick: () => void;
  busy?: boolean; // this one is being done
  off?: boolean; // not possible yet
}

export function Top({ busy, off, onSkip }: { busy: boolean; off: boolean; onSkip: (() => void) | null }) {
  return (
    <header className="shrink-0 border-b border-line bg-panel">
      <div className={`${WIDE} flex items-center gap-2.5 py-2.5`}>
        <BrandMark />
        <span className="text-[15px] font-semibold tracking-[-0.015em] text-ink max-[519.98px]:sr-only">Agent Zaaheen</span>
        <span className="ml-auto" />
        <ThemeToggle compact />
        {onSkip !== null && (
          <button type="button" aria-disabled={off} className={`${BUTTON_GHOST} min-h-9 aria-disabled:opacity-60`} onClick={onSkip}>
            {busy ? "Setting it up…" : "Skip, set it up for me"}
          </button>
        )}
      </div>
    </header>
  );
}

// ``part``: how much of the present step is done, from 0 to 1.
export function Line({ at, part }: { at: At; part: number }) {
  const now = STEPS.findIndex((step) => step.at === at);
  return (
    <nav aria-label="Set-up steps" className="shrink-0 bg-panel">
      <div className={`${WIDE} pt-3 pb-3.5`}>
        <p className="mb-2 text-[12.5px] text-muted min-[700px]:hidden">
          Step {now + 1} of {STEPS.length}: <span className="font-medium text-ink">{STEPS[now]?.name}</span>
        </p>
        <ol className="grid grid-cols-4 gap-2">
          {STEPS.map((step, n) => {
            const done = n < now;
            return (
              <li key={step.at} aria-current={n === now ? "step" : undefined}>
                <span
                  className={`mb-2 flex items-center gap-1.5 text-[12.5px] max-[699.98px]:sr-only ${n === now ? "font-medium text-ink" : done ? "text-body" : "text-muted"}`}
                >
                  {done && <Check className="size-3.5 text-ok" strokeWidth={2.4} aria-hidden="true" />}
                  {step.name}
                  {done && <span className="sr-only">, done</span>}
                </span>
                <span className="block h-[3px] overflow-hidden rounded-full bg-line" aria-hidden="true">
                  <span
                    className="block h-full origin-left rounded-full bg-brand transition-transform duration-500 ease-out-soft"
                    style={{ transform: `scaleX(${done ? 1 : n === now ? Math.max(part, 0.06) : 0})` }}
                  />
                </span>
              </li>
            );
          })}
        </ol>
      </div>
    </nav>
  );
}

interface BodyProps {
  title: string;
  lead: ReactNode;
  explain: readonly string[];
  back?: boolean; // the judge came here with Back
  children: ReactNode;
}

// One step. Its heading takes the focus, so a keyboard and a screen reader follow.
export function Body({ title, lead, explain, back = false, children }: BodyProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
  }, []);
  return (
    <main className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto border-t border-line">
      <div className={`${WIDE} grid gap-x-10 gap-y-7 pt-6 pb-8 min-[980px]:grid-cols-[minmax(0,1fr)_16.5rem] ${back ? "setup-back" : "setup-forward"}`}>
        <div className="min-w-0">
          <h1 ref={heading} tabIndex={-1} className="text-[24px] leading-tight font-semibold tracking-[-0.02em] text-ink outline-none">
            {title}
          </h1>
          <div className="mt-2 max-w-[66ch] text-[14.5px] text-body">{lead}</div>
          <div className="mt-5">{children}</div>
        </div>
        <aside aria-label="What is really happening" className="self-start border-line min-[980px]:mt-1 min-[980px]:border-l min-[980px]:pl-6 max-[979.98px]:border-t max-[979.98px]:pt-5">
          <h2 className="text-[13px] font-semibold text-ink">What is really happening</h2>
          <ul className="mt-2.5 space-y-2.5 text-[13px] leading-[1.5] text-body">
            {explain.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </aside>
      </div>
    </main>
  );
}

interface FootProps {
  back: () => void;
  main: Act;
  other?: Act | undefined;
  locked: boolean; // something is being done, so no second click counts
  problem: string | null;
}

export function Foot({ back, main, other, locked, problem }: FootProps) {
  return (
    <footer className="shrink-0 border-t border-line-strong bg-panel">
      <div className={`${WIDE} py-3`}>
        {problem !== null && <Problem>{problem}</Problem>}
        <div className={`flex items-center gap-2 ${other === undefined ? "" : "max-[519.98px]:flex-wrap"}`}>
          <button type="button" aria-disabled={locked} className={`${BUTTON} ${TALL} aria-disabled:opacity-60`} onClick={back}>
            <ArrowLeft className="size-4" aria-hidden="true" />
            Back
          </button>
          <span className="flex-1" />
          {other !== undefined && <FootButton act={other} look={BUTTON} locked={locked} />}
          <FootButton act={main} look={`${BUTTON_PRIMARY} ${other === undefined ? "" : "max-[519.98px]:basis-full"}`} locked={locked} />
        </div>
      </div>
    </footer>
  );
}

// Kept in the tab order while it waits: a button that is switched off would drop the focus.
function FootButton({ act, look, locked }: { act: Act; look: string; locked: boolean }) {
  const off = act.off === true;
  return (
    <button
      type="button"
      aria-disabled={off || locked}
      className={`${look} ${TALL} ${off ? "cursor-not-allowed opacity-45" : ""}`}
      onClick={() => {
        if (!off && !locked) act.onClick();
      }}
    >
      {act.busy === true && <LoaderCircle className="size-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />}
      {act.label}
    </button>
  );
}

export function Problem({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="mb-2.5 flex items-start gap-1.5 text-[13px] text-alert">
      <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      {children}
    </p>
  );
}
