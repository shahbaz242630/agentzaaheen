import { ArrowLeft } from "lucide-react";
import { type ReactNode, useEffect, useId, useRef } from "react";

import { BTN } from "./AgentsKit";

// The Customize page's one card shape (Chairman, 20 Dec): an icon, a name, a short status in words and,
// when the item can be switched, its switch. Everything else (what it does, keys, versions, buttons)
// lives in its DetailPage, which opens in place of the grid like an agent's page on the Agents tab.

export type CardTone = "ok" | "warn" | "alert" | "plain";

const DOT: Record<CardTone, string> = {
  ok: "bg-ok",
  warn: "bg-warn",
  alert: "bg-alert",
  plain: "bg-line-strong",
};

export function CardGrid({ label, children }: { label: string; children: ReactNode }) {
  return (
    <ul aria-label={label} className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,15.5rem),1fr))] gap-3">
      {children}
    </ul>
  );
}

interface CardProps {
  icon: ReactNode;
  title: string;
  // A few words, never colour alone: "Live", "Off", "Key ends in 5 days".
  status?: string;
  tone?: CardTone;
  // One short line under the name, at most two lines shown.
  line?: string;
  // The item's switch (an OnOffSwitch), kept clickable above the card's open button.
  control?: ReactNode;
  onOpen: () => void;
}

// One card in a CardGrid (renders its own <li>). The whole card opens the details; the control stays separate.
export function SlickCard({ icon, title, status, tone = "plain", line, control, onOpen }: CardProps) {
  return (
    <li className="flex">
      <article className="relative flex w-full flex-col gap-2 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel hover:border-line-strong">
        <div className="flex items-center gap-2.5">
          <span aria-hidden="true" className="grid size-[30px] shrink-0 place-items-center rounded-[7px] border border-line bg-raised text-body">
            {icon}
          </span>
          <h3 className="min-w-0 flex-1 text-[14.5px] font-semibold tracking-[-0.015em] text-ink">
            <button
              type="button"
              onClick={onOpen}
              className="text-left after:absolute after:inset-0 after:rounded-lg focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-brand"
            >
              {title}
            </button>
          </h3>
        </div>
        {line !== undefined && <p className="line-clamp-2 text-[12.5px] text-muted">{line}</p>}
        {(status !== undefined || control !== undefined) && (
          <div className="mt-auto flex items-center gap-2 pt-1">
            {status !== undefined && (
              <span className="inline-flex items-center gap-1.5 text-[12px] text-body">
                <span aria-hidden="true" className={`size-2 rounded-full ${DOT[tone]}`} />
                {status}
              </span>
            )}
            {control !== undefined && <div className="relative z-10 ml-auto">{control}</div>}
          </div>
        )}
      </article>
    </li>
  );
}

interface DetailProps {
  // The back button's words: "All connectors".
  back: string;
  onBack: () => void;
  icon: ReactNode;
  title: string;
  subtitle?: string;
  // The item's switch or main button, at the right of the header.
  control?: ReactNode;
  children?: ReactNode;
}

// An item's own page, in place of the grid. Focus moves to the back button when it opens.
export function DetailPage({ back, onBack, icon, title, subtitle, control, children }: DetailProps) {
  const heading = useId();
  const backButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    backButton.current?.focus();
  }, [title]);
  return (
    <article aria-labelledby={heading} className="flex flex-col gap-3">
      <div>
        <button ref={backButton} type="button" className={BTN} onClick={onBack}>
          <ArrowLeft className="size-4" strokeWidth={1.8} aria-hidden="true" />
          {back}
        </button>
      </div>
      <header className="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel">
        <span aria-hidden="true" className="grid size-[38px] shrink-0 place-items-center rounded-[8px] border border-line bg-raised text-body">
          {icon}
        </span>
        <div className="min-w-0 flex-[1_1_16rem]">
          <h2 id={heading} className="text-[17px] font-semibold tracking-[-0.015em] text-ink">
            {title}
          </h2>
          {subtitle !== undefined && <p className="text-[13px] text-muted">{subtitle}</p>}
        </div>
        {control !== undefined && <div className="ml-auto">{control}</div>}
      </header>
      {children}
    </article>
  );
}

// A folded "Details" section for developer detail (versions, hashes, key field names), closed by default.
export function TechDetails({ children }: { children: ReactNode }) {
  return (
    <details className="rounded-lg border border-line bg-panel px-4 py-2.5 text-[12.5px] text-muted shadow-panel">
      <summary className="cursor-pointer text-body">Details</summary>
      <div className="mt-2 flex flex-col gap-1 font-mono text-[11.5px]">{children}</div>
    </details>
  );
}
