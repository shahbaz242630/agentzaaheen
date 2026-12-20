import { Pencil, ShieldCheck, X } from "lucide-react";
import { type ReactNode, useId, useState } from "react";

import { ago } from "../../format";
import { BUTTON, BUTTON_GHOST } from "./controlStyles";
import type { CardTone } from "./SlickCard";

// The parts every key's own page shares (Customize, 20 Dec): a titled box for each part of the page, the
// saved line, the card's status in words, and the "Replace" button that opens the input only when asked.

// A key's card status: "Saved", "Saved · restart to use", or the words for nothing saved.
export function keyStatus(
  saved: boolean,
  changed = false,
  unsaved: { status: string; tone: CardTone } = { status: "Not saved", tone: "plain" },
): { status: string; tone: CardTone } {
  if (saved && changed) return { status: "Saved · restart to use", tone: "warn" };
  if (saved) return { status: "Saved", tone: "ok" };
  return unsaved;
}

// One titled part of a detail page ("What it does", "Saved key").
export function DetailBox({ title, children }: { title: string; children: ReactNode }) {
  const heading = useId();
  return (
    <section
      aria-labelledby={heading}
      className="flex flex-col gap-2.5 rounded-lg border border-line bg-panel px-4 py-3.5 text-[13px] text-body shadow-panel"
    >
      <h3 id={heading} className="text-[13.5px] font-semibold text-ink">
        {title}
      </h3>
      {children}
    </section>
  );
}

// "Locked in the vault, ending in wxyz, saved 2 h ago." Only the parts that are known.
export function SavedLine({ endsWith = null, savedAt = null, lead = "Locked in the vault" }: {
  endsWith?: string | null;
  savedAt?: string | null;
  lead?: string;
}) {
  return (
    <p className="inline-flex items-start gap-1.5">
      <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
      <span>
        {lead}
        {endsWith !== null ? `, ending in ${endsWith}` : ""}
        {savedAt !== null ? `, saved ${ago(savedAt)}` : ""}.
      </span>
    </p>
  );
}

interface ChangeProps {
  // Something is saved: the input waits behind "Replace".
  saved: boolean;
  // The words on the button that opens the input ("Replace", "Add a token").
  openLabel?: string;
  // Open from the start (nothing saved yet and the key is needed). Default: open when nothing is saved.
  startOpen?: boolean;
  // The other buttons beside "Replace" (Test, Remove), shown while the input is closed.
  actions?: ReactNode;
  // The input; call `done` once it is sent, which closes it again.
  children: (done: () => void) => ReactNode;
}

// The input for a new value, opened only when asked: no wall of empty boxes and greyed buttons.
export function ReplaceOpens({ saved, openLabel = "Replace", startOpen = !saved, actions, children }: ChangeProps) {
  // null: follow the default (open while nothing is saved), so a save closes it by itself.
  const [chosen, setChosen] = useState<boolean | null>(null);
  const open = chosen ?? startOpen;
  if (!open) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className={BUTTON}
          onClick={() => {
            setChosen(true);
          }}
        >
          <Pencil className="size-3.5" aria-hidden="true" />
          {openLabel}
        </button>
        {actions}
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      {children(() => {
        setChosen(null);
      })}
      {(saved || !startOpen) && (
        <div>
          <button
            type="button"
            className={BUTTON_GHOST}
            onClick={() => {
              setChosen(false);
            }}
          >
            <X className="size-3.5" aria-hidden="true" />
            Cancel
          </button>
        </div>
      )}
    </div>
  );
}
