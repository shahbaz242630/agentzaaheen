// What stays while the steps change: the product's name and the way out above, the line that shows how far the judge
// is, and one window of a steady size with Back and the one main button always in the same place.
import { ArrowDown, ArrowLeft, LoaderCircle, type LucideIcon, TriangleAlert } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";

import { BrandMark } from "../../../dashboard/src/components/ui/BrandMark";
import { FOCUS_RING } from "../../../dashboard/src/components/ui/controlStyles";
import { ThemeToggle } from "../../../dashboard/src/components/ui/ThemeToggle";
import type { At } from "./setupPlace";
import { Tick } from "./SetupParts";
import { useCalm } from "./useCalm";

const PRESS = `setup-press inline-flex items-center justify-center gap-2 rounded-lg border font-medium whitespace-nowrap ${FOCUS_RING}`;
const TALL = "min-h-9 px-4 max-[859.98px]:min-h-11";
const QUIET = `${PRESS} border-line-strong bg-panel text-ink hover:border-muted`;
const MAIN = `${PRESS} border-brand bg-brand text-on-brand hover:border-brand-hover hover:bg-brand-hover`;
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
      <div className="setup-wide flex min-h-14 items-center gap-2.5 py-2">
        <BrandMark />
        <span className="text-[15px] font-semibold tracking-[-0.01em] text-ink max-[519.98px]:sr-only">Agent Zaaheen</span>
        <span className="ml-auto" />
        <ThemeToggle compact />
        {onSkip !== null && (
          <button type="button" aria-disabled={off} className={`${QUIET} min-h-9 px-3 text-[13px] aria-disabled:opacity-60`} onClick={onSkip}>
            {busy && <LoaderCircle className="size-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />}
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
    <nav aria-label="Set-up steps" className="setup-wide setup-steps">
      <p className="mb-2 text-[13px] text-muted min-[700px]:hidden">
        Step {now + 1} of {STEPS.length}: <span className="font-medium text-ink">{STEPS[now]?.name}</span>
      </p>
      <ol className="grid grid-cols-4 gap-3">
        {STEPS.map((step, n) => {
          const done = n < now;
          return (
            <li key={step.at} aria-current={n === now ? "step" : undefined}>
              <span
                className={`mb-2 flex items-center gap-1.5 text-[13.5px] font-medium transition-colors max-[699.98px]:sr-only ${n === now ? "text-ink" : done ? "text-body" : "text-muted"}`}
              >
                {step.name}
                {done && <Tick className="size-3.5 text-ok" />}
                {done && <span className="sr-only">, done</span>}
              </span>
              <span className="block h-0.5 overflow-hidden rounded-full bg-line-strong/60" aria-hidden="true">
                <span
                  className="block h-full origin-left rounded-full bg-brand transition-transform duration-500 ease-out-soft"
                  style={{ transform: `scaleX(${done ? 1 : n === now ? Math.max(part, 0.06) : 0})` }}
                />
              </span>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

interface BodyProps {
  icon: LucideIcon;
  title: string;
  note: string; // at the end of the window's head: what is real here, or how far it is
  lead: ReactNode;
  explain: readonly string[];
  from?: "next" | "back" | "here"; // where the judge comes from; "here": the same things go on, so nothing slides
  children: ReactNode;
}

const COMES = { next: "setup-forward", back: "setup-back", here: "" };

// One step. A new heading takes the focus, so a keyboard and a screen reader follow.
export function Body({ icon: Icon, title, note, lead, explain, from = "next", children }: BodyProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus({ preventScroll: true });
  }, [title]);
  return (
    <>
      <header className="setup-pad flex min-h-12 shrink-0 items-center gap-2.5 border-b border-line py-2">
        <Icon className="size-4 shrink-0 text-brand" strokeWidth={2} aria-hidden="true" />
        <h1 ref={heading} tabIndex={-1} className="text-[15px] font-semibold text-ink outline-none">
          {title}
        </h1>
        <span className="ml-auto pl-3 text-right text-[13px] text-muted max-[519.98px]:sr-only">{note}</span>
      </header>
      <Scroller>
        <div className={`setup-pad setup-room min-w-0 ${COMES[from]}`}>
          <div className="mb-4 max-w-[70ch] text-[14px] text-body">{lead}</div>
          {children}
        </div>
        <aside aria-label="What is really happening" className="setup-pad setup-room border-line min-[860px]:border-l max-[859.98px]:border-t">
          <div className="min-[860px]:sticky min-[860px]:top-4">
            <h2 className="text-[13px] font-semibold text-ink">What is really happening</h2>
            <ul className="mt-2 space-y-2.5 text-[13px] leading-[1.5] text-body">
              {explain.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          </div>
        </aside>
      </Scroller>
    </>
  );
}

// The part of the window that scrolls when a step is long. A small button says so while there is more to see; on a
// phone everybody scrolls, and there it would only be in the way.
function Scroller({ children }: { children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  const inner = useRef<HTMLDivElement>(null);
  const [more, setMore] = useState(false);
  const calm = useCalm();
  const look = useCallback(() => {
    const at = box.current;
    if (at !== null) setMore(at.scrollHeight - at.scrollTop - at.clientHeight > 28);
  }, []);
  useEffect(() => {
    const watch = new ResizeObserver(look);
    if (box.current !== null) watch.observe(box.current);
    if (inner.current !== null) watch.observe(inner.current);
    return () => {
      watch.disconnect();
    };
  }, [look]);
  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      <div ref={box} tabIndex={-1} onScroll={look} className="min-h-0 flex-1 outline-none overflow-x-hidden overflow-y-auto">
        <div ref={inner} className="grid min-h-full max-[859.98px]:content-start min-[860px]:grid-cols-[minmax(0,1fr)_15rem]">
          {children}
        </div>
      </div>
      <button
        type="button"
        tabIndex={more ? 0 : -1}
        aria-hidden={!more}
        className={`setup-more hidden min-[860px]:inline-flex min-h-8 items-center gap-1.5 rounded-full border border-line-strong bg-panel px-3 text-[13px] font-medium text-body shadow-float hover:text-ink ${FOCUS_RING} ${more ? "" : "pointer-events-none opacity-0"}`}
        onClick={() => {
          box.current?.scrollBy({ top: box.current.clientHeight * 0.8, behavior: calm ? "auto" : "smooth" });
          box.current?.focus({ preventScroll: true }); // this button goes at the end, and the arrow keys go on from here
        }}
      >
        More below
        <ArrowDown className="size-3.5" aria-hidden="true" />
      </button>
    </div>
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
    <footer className="setup-pad shrink-0 border-t border-line py-[13px]">
      {problem !== null && <Problem>{problem}</Problem>}
      <div className={`flex items-center gap-2 ${other === undefined ? "" : "max-[519.98px]:flex-wrap"}`}>
        <button type="button" aria-disabled={locked} className={`${QUIET} ${TALL} aria-disabled:opacity-60`} onClick={back}>
          <ArrowLeft className="size-4" aria-hidden="true" />
          Back
        </button>
        <span className="flex-1" />
        {other !== undefined && <FootButton act={other} look={QUIET} locked={locked} />}
        <FootButton act={main} look={`${MAIN} ${other === undefined ? "" : "max-[519.98px]:basis-full"}`} locked={locked} />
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
