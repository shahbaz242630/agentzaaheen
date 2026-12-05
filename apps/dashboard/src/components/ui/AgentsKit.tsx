import { Fingerprint, TriangleAlert } from "lucide-react";
import { useId, type ReactNode } from "react";

// The small shared parts of the Agents tab in design A2: buttons, fields, chips, the On/Off switch,
// a card section, and the note that sits under anything a model wrote.

const FOCUS = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand";

export const BTN = [
  "inline-flex min-h-9 items-center gap-2 rounded-md border border-line-strong bg-raised px-3 py-1.5 text-[13px] font-medium text-ink",
  "hover:border-faint disabled:cursor-not-allowed disabled:opacity-45",
  FOCUS,
].join(" ");

export const BTN_PRIMARY = [
  "inline-flex min-h-9 items-center gap-2 rounded-md border border-brand bg-brand px-3 py-1.5 text-[13px] font-medium text-on-brand",
  "hover:border-brand-hover hover:bg-brand-hover disabled:cursor-not-allowed disabled:opacity-45",
  FOCUS,
].join(" ");

export const FIELD = [
  "rounded-md border border-line-strong bg-well px-[11px] py-2 text-[13.5px] text-ink caret-brand",
  "focus:border-brand focus:ring-3 focus:ring-brand-soft focus:outline-none aria-invalid:border-alert",
].join(" ");

export const LABEL = "block text-xs text-muted";

export const CHIP =
  "inline-flex items-center rounded border border-line-strong bg-well px-2 py-0.5 font-mono text-xs text-body";

// One section of an agent's card, ruled off from the next.
export function Sect({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <div className={`border-b border-line px-4 py-3.5 last:border-b-0 ${className}`}>{children}</div>;
}

interface SwitchProps {
  on: boolean;
  // The switch's name, read out. Its visible words must start with it (`text`), or be only the state word.
  label: string;
  // Shown before the state word, as in "Agents in this workspace: On".
  text?: ReactNode;
  // The word for each state, shown so the state never rests on colour alone.
  words?: [on: string, off: string];
  disabled?: boolean;
  onToggle: () => void;
  className?: string;
}

// A2's On/Off switch. Switching on asks Windows Hello (the fingerprint shows it); switching off never does.
export function OnOffSwitch({ on, label, text, words = ["On", "Off"], disabled, onToggle, className = "" }: SwitchProps) {
  const hint = useId();
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      aria-describedby={hint}
      disabled={disabled}
      onClick={onToggle}
      className={[
        "group inline-flex min-h-9 cursor-pointer items-center gap-2.5 rounded-full text-[13px] text-ink",
        "focus-visible:outline-2 focus-visible:outline-offset-3 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-45",
        className,
      ].join(" ")}
    >
      <span
        aria-hidden="true"
        className="relative h-5 w-[34px] shrink-0 rounded-full bg-line-strong transition-colors duration-200 group-aria-checked:bg-ok"
      >
        <span className="absolute top-0.5 left-0.5 size-4 rounded-full bg-on-brand shadow-thumb transition-transform duration-250 ease-out-soft group-aria-checked:translate-x-3.5 dark:bg-ink dark:group-aria-checked:bg-on-brand" />
      </span>
      <span>
        {text !== undefined && <>{text}: </>}
        <b className="font-semibold">{on ? words[0] : words[1]}</b>
      </span>
      {!on && <Fingerprint className="size-3.5 text-muted" strokeWidth={1.8} aria-hidden="true" />}
      <span id={hint} className="sr-only">
        {on ? "Switching off never asks Windows Hello." : "Switching on asks Windows Hello."}
      </span>
    </button>
  );
}

// Under anything a model wrote from outside text.
export function UntrustedNote() {
  return (
    <p className="mt-3 flex gap-2.5 rounded-md border border-dashed border-warn-line px-3 py-2.5 text-[12.5px] text-untrusted">
      <TriangleAlert className="mt-px size-4 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
      <span>
        <b className="font-semibold">Untrusted:</b> written by the model from what it read. Check before relying on it.
      </span>
    </p>
  );
}
