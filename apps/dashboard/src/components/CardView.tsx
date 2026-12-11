import { Info, TriangleAlert, type LucideIcon } from "lucide-react";

import type { Card, Metric, Tone } from "../api";
import { ago, explainUnknown, formatValue, freshnessLabel } from "../format";
import { LiveBadge } from "./ui/LiveBadge";
import { SAMPLE_HATCH, SampleBadge } from "./ui/SampleBadge";
import { STATUS_LOOK } from "./ui/StatusChip";

// Each line's tone has its own shape and a word for screen readers, so it never rests on colour alone.
const TONE_LOOK: Record<Tone, { icon: LucideIcon; word: string; text: string }> = {
  ok: { icon: STATUS_LOOK.up.icon, word: "Good", text: "text-ok" },
  info: { icon: Info, word: "Note", text: "text-info" },
  warn: { icon: STATUS_LOOK.degraded.icon, word: "Needs a look", text: "text-warn" },
  alert: { icon: STATUS_LOOK.down.icon, word: "Problem", text: "text-alert" },
};

// Design A2's note on a card whose numbers are made up.
export const NOT_CONNECTED_NOTE = "Not connected yet. These numbers are made up to show the layout.";

interface Props {
  card: Card;
  now?: Date;
}

// One card of a workspace, drawn from the API's card data alone (design A2): its first number large,
// the rest as a list, percentages with a meter, and its lines with what is wrong first.
export function CardView({ card, now }: Props) {
  const fresh = card.freshness === "fresh";
  const [lead, ...rest] = card.metrics;
  const anyKnown = card.metrics.some((m) => m.value.kind !== "unknown");
  return (
    <article
      aria-labelledby={`card-${card.id}`}
      className={`flex flex-col rounded-lg border border-line shadow-panel ${card.sample ? SAMPLE_HATCH : "bg-panel"}`}
    >
      <header className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3.5 pt-3">
        <h3 id={`card-${card.id}`} className="text-[13.5px] font-semibold tracking-[-0.005em] text-ink">
          {card.title}
        </h3>
        <span className="text-[12px] text-muted">{card.source}</span>
        <span className="ml-auto">
          {card.sample ? (
            <SampleBadge />
          ) : (
            fresh && <LiveBadge title={`Live data from ${card.source}`} />
          )}
        </span>
      </header>

      <div className="flex-1 px-3.5 pt-3 pb-3.5">
        {lead !== undefined && <Lead metric={lead} />}
        {rest.length > 0 && (
          <dl className="mt-3.5 grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-2 text-[13px]">
            {rest.map((metric, index) => (
              <Row key={`${String(index)}-${metric.label}`} metric={metric} />
            ))}
          </dl>
        )}
        {card.entries.length > 0 && (
          <ul className="mt-3 flex flex-col gap-1.5">
            {card.entries.map((entry, index) => {
              const look = TONE_LOOK[entry.tone];
              const Icon = look.icon;
              const boxed = entry.tone === "alert" ? "rounded-[5px] border border-alert-line bg-alert-soft px-2.5 py-1.5" : "";
              return (
                <li key={index} className={`flex items-start gap-2 text-[13px] leading-snug ${boxed}`}>
                  <Icon className={`mt-0.5 size-3.5 shrink-0 ${look.text}`} strokeWidth={1.8} aria-hidden="true" />
                  <span className="min-w-0 flex-1 text-body">
                    <span className="sr-only">{look.word}: </span>
                    {entry.text}
                  </span>
                  {entry.at !== null && (
                    <span className="tabular shrink-0 text-[12px] text-muted">{ago(entry.at, now)}</span>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {card.sample && (
          <p className="mt-2.5 text-[12.5px] text-muted">{anyKnown ? NOT_CONNECTED_NOTE : "Not connected yet."}</p>
        )}
      </div>

      <footer className="flex flex-wrap justify-between gap-2 border-t border-line px-3.5 py-2 text-xs text-muted">
        {card.sample && <span>sample, not real</span>}
        {!(card.sample && card.freshness === "never") && (
          <span className={`inline-flex items-center gap-1.5 ${card.sample ? "" : "ml-auto"}`}>
            {!fresh && <TriangleAlert className="size-3.5 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />}
            {freshnessLabel(card.freshness, card.last_success_at, now)}
          </span>
        )}
      </footer>
    </article>
  );
}

function shown(metric: Metric): { text: string; unknown: boolean; why: string | undefined } {
  const unknown = metric.value.kind === "unknown";
  return {
    text: formatValue(metric.value),
    unknown,
    why: metric.value.kind === "unknown" ? explainUnknown(metric.value.reason) : undefined,
  };
}

// The card's first number, large; the label reads first to screen readers but sits after it on screen.
function Lead({ metric }: { metric: Metric }) {
  const value = shown(metric);
  return (
    <dl>
      <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
        <dt className="order-2 text-[13px] text-muted">{metric.label}</dt>
        <dd
          className={`tabular order-1 text-[30px] leading-none font-semibold tracking-[-0.025em] ${value.unknown ? "text-unknown" : "text-ink"}`}
          title={value.why}
        >
          {value.text}
        </dd>
        {metric.detail !== null && <dd className="order-3 basis-full text-[13px] text-muted">{metric.detail}</dd>}
      </div>
    </dl>
  );
}

function Row({ metric }: { metric: Metric }) {
  const value = shown(metric);
  const percent = metric.value.kind === "percent" ? metric.value.basis_points / 100 : null;
  return (
    <>
      <dt className="min-w-0 text-muted">
        {metric.label}
        {metric.detail !== null && <span className="block text-xs text-faint">{metric.detail}</span>}
      </dt>
      <dd className={`tabular text-right font-medium ${value.unknown ? "text-unknown" : "text-ink"}`} title={value.why}>
        {value.text}
      </dd>
      {percent !== null && (
        <dd className="col-span-2 -mt-0.5">
          <div
            role="meter"
            aria-label={metric.label}
            aria-valuenow={percent}
            aria-valuemin={0}
            aria-valuemax={100}
            className="h-1.5 overflow-hidden rounded-[3px] border border-line bg-well"
          >
            <span className="block h-full rounded-[3px] bg-brand" style={{ width: `${String(percent)}%` }} />
          </div>
        </dd>
      )}
    </>
  );
}
