import { ChevronLeft, ChevronRight } from "lucide-react";
import { useEffect, useState } from "react";

import type { DaysWithData, TimelineChange } from "../api";
import { BUTTON_GHOST, FIELD, LINK_BUTTON } from "./ui/controlStyles";

// The date picker of the daily summaries, the briefings and the timeline (V1 review 4 and 5). Days are the
// owner's own dates (ISO, made by the server in the settings' time zone); times are shown in the viewer's.

// ``day`` moved by ``by`` days, as an ISO date (UTC arithmetic: a date has no time zone).
export function shiftDay(day: string, by: number): string {
  const [year, month, date] = day.split("-").map(Number);
  const at = new Date(Date.UTC(year ?? 1970, (month ?? 1) - 1, (date ?? 1) + by));
  return at.toISOString().slice(0, 10);
}

// A moment in the viewer's own time, hours and minutes ("05:00" for a summary made at 05:00 Dubai, in Dubai).
export function localTime(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

// The nearest days before and after ``day`` that have data (``null`` where there is none).
export function nearestDays(days: readonly string[], day: string): { before: string | null; after: string | null } {
  let before: string | null = null;
  let after: string | null = null;
  for (const d of days) {
    if (d < day && (before === null || d > before)) before = d;
    if (d > day && (after === null || d < after)) after = d;
  }
  return { before, after };
}

type Days = { state: "loading" } | { state: "ready"; data: DaysWithData } | { state: "failed" };

// The days that have data, read once per ``key`` (a workspace's address, or "board"). ``read`` must be a
// stable function (one of ``api``'s). A failure only leaves the picker without them.
export function useDays(read: (key: string) => Promise<DaysWithData>, key: string): DaysWithData | null {
  const [days, setDays] = useState<{ key: string; days: Days }>({ key, days: { state: "loading" } });
  useEffect(() => {
    let live = true;
    read(key).then(
      (data) => {
        if (live) setDays({ key, days: { state: "ready", data } });
      },
      () => {
        if (live) setDays({ key, days: { state: "failed" } });
      },
    );
    return () => {
      live = false;
    };
  }, [read, key]);
  return days.key === key && days.days.state === "ready" ? days.days.data : null;
}

interface PickerProps {
  // The field's name for screen readers ("Summary day").
  label: string;
  // The day shown now.
  value: string;
  // The days that have data and today; ``null`` while unknown (then only today's limit is guessed).
  days: DaysWithData | null;
  onPick: (day: string) => void;
}

// Previous and next day, and the browser's own calendar between the first day with data and today.
export function DayPicker({ label, value, days, onPick }: PickerProps) {
  const today = days?.today ?? null;
  const oldest = days !== null && days.days.length > 0 ? days.days[days.days.length - 1] : undefined;
  const min = oldest !== undefined && oldest < value ? oldest : value;
  const max = today !== null && today > value ? today : value;
  const pick = (day: string) => {
    if (day === "" || day === value) return;
    onPick(day < min ? min : day > max ? max : day);
  };
  const icon = "size-4";
  return (
    <div className="flex flex-wrap items-center gap-2">
      <button
        type="button"
        className={BUTTON_GHOST}
        aria-label="Previous day"
        disabled={value <= min}
        onClick={() => {
          pick(shiftDay(value, -1));
        }}
      >
        <ChevronLeft className={icon} aria-hidden="true" />
      </button>
      <input
        type="date"
        aria-label={label}
        className={`${FIELD} w-auto py-[5px] font-mono text-[13px]`}
        min={min}
        max={max}
        value={value}
        onChange={(event) => {
          pick(event.target.value);
        }}
      />
      <button
        type="button"
        className={BUTTON_GHOST}
        aria-label="Next day"
        disabled={value >= max}
        onClick={() => {
          pick(shiftDay(value, 1));
        }}
      >
        <ChevronRight className={icon} aria-hidden="true" />
      </button>
    </div>
  );
}

// "No summary was made that day", with the nearest days that have one to jump to.
export function NoneThatDay({
  what,
  day,
  days,
  onPick,
  words,
}: {
  what: string;
  day: string;
  days: DaysWithData | null;
  onPick: (day: string) => void;
  words: (day: string) => string;
}) {
  const near = days === null ? { before: null, after: null } : nearestDays(days.days, day);
  return (
    <p className="text-sm text-muted">
      No {what} was made that day.
      {near.before !== null && (
        <>
          {" "}
          Nearest before:{" "}
          <button
            type="button"
            className={LINK_BUTTON}
            onClick={() => {
              if (near.before !== null) onPick(near.before);
            }}
          >
            {words(near.before)}
          </button>
          .
        </>
      )}
      {near.after !== null && (
        <>
          {" "}
          Nearest after:{" "}
          <button
            type="button"
            className={LINK_BUTTON}
            onClick={() => {
              if (near.after !== null) onPick(near.after);
            }}
          >
            {words(near.after)}
          </button>
          .
        </>
      )}
    </p>
  );
}

const KIND_DOT: Record<string, string> = {
  "site.down": "bg-alert",
  "site.up": "bg-ok",
};
const STATE_DOT: Record<string, string> = {
  ok: "bg-ok",
  warn: "bg-warn",
  alert: "bg-alert",
  // a hosted backend's own states (backend.changed)
  fine: "bg-ok",
  paused: "bg-alert",
  unhealthy: "bg-alert",
  failed: "bg-alert",
  removed: "bg-alert",
  unread: "bg-warn",
  unknown: "bg-warn",
};

// One day's changes, oldest first, each at the viewer's own time. ``empty``: what to say when there are none.
export function ChangeList({ changes, empty }: { changes: readonly TimelineChange[]; empty: string }) {
  if (changes.length === 0) return <p className="text-sm text-muted">{empty}</p>;
  return (
    // One shared grid, so the time column is as wide as its longest time ("12:00 AM") and never wraps.
    <ol className="grid grid-cols-[auto_auto_minmax(0,1fr)] gap-x-2 gap-y-1.5">
      {changes.map((c, n) => (
        <li key={`${c.at}-${String(n)}`} className="col-span-3 grid grid-cols-subgrid items-baseline text-[13px]">
          <time dateTime={c.at} className="font-mono text-xs whitespace-nowrap text-muted tabular">
            {localTime(c.at)}
          </time>
          <span
            className={`size-2 translate-y-[-1px] rounded-full ${KIND_DOT[c.kind] ?? STATE_DOT[c.to_state] ?? "bg-unknown"}`}
            aria-hidden="true"
          />
          <span className="text-ink">{c.line}</span>
        </li>
      ))}
    </ol>
  );
}
