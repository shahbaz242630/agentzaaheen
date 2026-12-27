// Small parts the set-up's steps share, so a thing looks the same in each: what is worked on, its thin line, its files.
import { FileText, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

// A tick that is drawn once, when what it stands for has happened. ``still``: it was there before.
export function Tick({ className = "size-4 text-ok", still = false, after = 0 }: { className?: string; still?: boolean; after?: number }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.6} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className={`shrink-0 ${className}`}>
      <path d="m4.5 12.5 5 5L19.5 7" pathLength={1} className={still ? undefined : "setup-tick"} style={{ animationDelay: `${after}ms` }} />
    </svg>
  );
}

export function Connected({ still = false, after = 0 }: { still?: boolean; after?: number }) {
  return (
    <span className="flex shrink-0 items-center gap-1.5 text-[13px] font-medium text-ok">
      <Tick still={still} after={after} />
      <span className="max-[519.98px]:sr-only">Sample connected</span>
    </span>
  );
}

export function Pic({ icon: Icon, done = false }: { icon: LucideIcon; done?: boolean }) {
  return (
    <span className={`grid size-8 shrink-0 place-items-center rounded-full transition-colors duration-300 ${done ? "bg-ok-soft text-ok" : "bg-brand-soft text-brand"}`} aria-hidden="true">
      <Icon className="size-4" strokeWidth={1.9} />
    </span>
  );
}

interface ThingProps {
  icon: LucideIcon;
  name: ReactNode;
  text: ReactNode;
  state?: ReactNode;
  line: ReactNode;
  children?: ReactNode;
}

// The thing a step works on: a framed list whose upper edge is the line that shows how far the work is.
export function Thing({ icon, name, text, state, line, children }: ThingProps) {
  return (
    <div className="overflow-hidden rounded-[10px] border border-line">
      <div className="setup-thing flex items-center gap-3 px-4 py-2">
        <Pic icon={icon} />
        <div className="min-w-0 flex-1">
          <div className="truncate text-[14px] font-semibold text-ink">{name}</div>
          <div className="text-[13px] text-muted">{text}</div>
        </div>
        {state}
      </div>
      {line}
      {children}
    </div>
  );
}

interface ThinProps {
  done: number; // of 1
  label?: string; // for a screen reader, when the line itself is the news
  going?: boolean; // full, but not finished yet
  className?: string;
}

export function Thin({ done, label, going = false, className = "duration-150 ease-linear" }: ThinProps) {
  const told = label === undefined ? { "aria-hidden": true } : { role: "progressbar", "aria-label": label, "aria-valuenow": Math.round(done * 100), "aria-valuemin": 0, "aria-valuemax": 100 };
  return (
    <div {...told} className="h-0.5 overflow-hidden bg-line">
      <div className={`h-full origin-left transition-[transform,background-color] ${done >= 1 && !going ? "bg-ok" : "bg-brand"} ${className}`} style={{ transform: `scaleX(${done})` }} />
    </div>
  );
}

// Work whose end nobody knows yet.
export const Going = () => (
  <div className="h-0.5 overflow-hidden bg-line" aria-hidden="true">
    <div className="setup-going h-full w-1/3 bg-brand" />
  </div>
);

export type FileState = "waits" | "reading" | "next" | "here";
const LINES = ["w-11/12", "w-4/5", "w-full", "w-3/5"];

interface FilesProps {
  label: string;
  documents: readonly string[];
  stateOf: (n: number) => FileState;
  drawn?: "still" | "together" | "turns"; // the ticks: there before, each as its file comes, or one after the other
}

// Upload and scout show the same rows in the same place. While a file is read, soft lines stand for its text.
export function Files({ label, documents, stateOf, drawn = "together" }: FilesProps) {
  return (
    <ul aria-label={label} className="divide-y divide-line">
      {documents.map((name, n) => {
        const state = stateOf(n);
        const read = state === "reading" || state === "next";
        return (
          <li key={name} className="setup-file flex items-center gap-3 px-4">
            <span className="grid w-8 shrink-0 place-items-center" aria-hidden="true">
              <FileText className={`size-4 transition-colors duration-300 ${state === "reading" ? "text-brand" : "text-muted"}`} strokeWidth={1.8} />
            </span>
            <span className={`min-w-0 truncate text-[14px] transition-colors duration-300 min-[520px]:w-52 min-[520px]:shrink-0 ${state === "waits" ? "text-muted" : "text-ink"}`}>{name}</span>
            <span className={`min-w-10 flex-1 space-y-[7px] transition-opacity duration-300 ${read ? "" : "opacity-0"}`} aria-hidden="true">
              {[0, 1].map((line) => (
                <span key={line} className={`setup-soft block h-1.5 rounded-full ${LINES[(n + line * 2) % LINES.length] ?? "w-full"} ${state === "reading" ? "setup-soft-now" : ""}`} />
              ))}
            </span>
            <span className="grid w-4 shrink-0 place-items-center">{state === "here" && <Tick still={drawn === "still"} after={drawn === "turns" ? n * 90 : 0} />}</span>
          </li>
        );
      })}
    </ul>
  );
}
