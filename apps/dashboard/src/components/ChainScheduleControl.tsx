import { CalendarClock, Fingerprint } from "lucide-react";
import { useId, useState } from "react";

import type { ChainSchedule, Weekday } from "../api";
import { BTN, BTN_PRIMARY, FIELD, LABEL } from "./ui/AgentsKit";

// A chain's own schedule (ADR-049 slice c, F22): "Runs at 06:00 on Mon-Fri (Asia/Dubai)" or "No schedule", and an
// editor with a time and weekday ticks. Saving or clearing asks Windows Hello to sign exactly that time and those
// days (the section does the asking). The time is in the tenant's time zone, the settings' one.

export const DAYS: readonly Weekday[] = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const WORKDAYS: Weekday[] = ["monday", "tuesday", "wednesday", "thursday", "friday"];
const SHORT: Record<Weekday, string> = {
  monday: "Mon",
  tuesday: "Tue",
  wednesday: "Wed",
  thursday: "Thu",
  friday: "Fri",
  saturday: "Sat",
  sunday: "Sun",
};
const HHMM = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;

// "Mon-Fri", "Mon, Wed, Fri", "Sat, Sun": three or more days in a row become a range.
export function dayWords(days: readonly Weekday[]): string {
  const picked = DAYS.map((d) => days.includes(d));
  const parts: string[] = [];
  let at = 0;
  while (at < DAYS.length) {
    if (!picked[at]) {
      at += 1;
      continue;
    }
    let end = at;
    while (end + 1 < DAYS.length && picked[end + 1]) end += 1;
    const run = DAYS.slice(at, end + 1).map((d) => SHORT[d]);
    if (run.length >= 3) parts.push(`${run[0] ?? ""}-${run[run.length - 1] ?? ""}`);
    else parts.push(...run);
    at = end + 1;
  }
  return parts.join(", ");
}

// "Runs at 06:00 on Mon-Fri (Asia/Dubai)", "Runs at 06:00 every day (Asia/Dubai)" or "No schedule".
export function scheduleWords(schedule: ChainSchedule | null, zone: string | null): string {
  if (schedule === null) return "No schedule";
  const when = schedule.days.length === DAYS.length ? "every day" : `on ${dayWords(schedule.days)}`;
  return `Runs at ${schedule.time} ${when}${zone === null ? "" : ` (${zone})`}`;
}

// Why a time and days can't be saved yet, in words, or null when they can (the server checks again).
export function whenProblem(time: string, days: readonly Weekday[]): string | null {
  if (!HHMM.test(time)) return "Pick a time of day.";
  return days.length === 0 ? "Tick at least one day." : null;
}

// The days ticked, Monday first, as the server names and signs them.
export const inOrder = (days: readonly Weekday[]) => DAYS.filter((d) => days.includes(d));

interface WhenProps {
  zone: string | null;
  time: string;
  days: Weekday[];
  onTime: (time: string) => void;
  onDays: (days: Weekday[]) => void;
}

// A local time and weekday ticks: the same fields for a chain's schedule and a single agent's.
export function WhenFields({ zone, time, days, onTime, onDays }: WhenProps) {
  const id = useId();
  return (
    <div className="flex flex-wrap items-end gap-3">
      <div>
        <label htmlFor={id} className={`${LABEL} mb-1.5`}>
          Time{zone === null ? "" : ` (${zone})`}
        </label>
        <input
          id={id}
          type="time"
          step={60}
          required
          value={time}
          onChange={(event) => {
            onTime(event.target.value);
          }}
          className={`${FIELD} block`}
        />
      </div>
      <fieldset className="flex flex-col gap-1.5">
        <legend className={`${LABEL} mb-1.5`}>Days</legend>
        <div className="flex flex-wrap gap-2">
          {DAYS.map((day) => (
            <label key={day} className="inline-flex items-center gap-1 text-[13px] text-ink">
              <input
                type="checkbox"
                checked={days.includes(day)}
                onChange={(event) => {
                  onDays(event.target.checked ? [...days, day] : days.filter((d) => d !== day));
                }}
              />
              {SHORT[day]}
            </label>
          ))}
        </div>
      </fieldset>
    </div>
  );
}

interface Props {
  name: string;
  schedule: ChainSchedule | null;
  zone: string | null;
  // Whether this person may set or clear a schedule (an admin's or the owner's): else the words only.
  mayChange?: boolean;
  busy: boolean;
  // Each answers whether it was saved, so the editor closes only then.
  onSave: (schedule: ChainSchedule) => Promise<boolean>;
  onClear: () => Promise<boolean>;
}

export function ChainScheduleControl({ name, schedule, zone, mayChange = true, busy, onSave, onClear }: Props) {
  const [editing, setEditing] = useState(false);
  const [time, setTime] = useState(schedule?.time ?? "06:00");
  const [days, setDays] = useState<Weekday[]>(schedule?.days ?? WORKDAYS);
  const why = whenProblem(time, days);

  const open = () => {
    setTime(schedule?.time ?? "06:00");
    setDays(schedule?.days ?? WORKDAYS);
    setEditing(true);
  };

  if (!editing) {
    return (
      <div className="flex flex-wrap items-center gap-2 text-[12.5px] text-muted">
        <CalendarClock className="size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
        <span>{scheduleWords(schedule, zone)}</span>
        {mayChange && (
          <button
            type="button"
            className="text-[12px] font-medium text-brand underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-brand disabled:opacity-50"
            disabled={busy}
            aria-label={`Change the schedule: ${name}`}
            onClick={open}
          >
            {schedule === null ? "Set a schedule" : "Change"}
          </button>
        )}
      </div>
    );
  }

  return (
    <form
      aria-label={`Schedule for ${name}`}
      className="mt-1 flex flex-col gap-2.5 rounded-md border border-line bg-panel p-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (why !== null) return;
        void onSave({ time, days: inOrder(days) }).then((saved) => {
          if (saved) setEditing(false);
        });
      }}
    >
      <WhenFields zone={zone} time={time} days={days} onTime={setTime} onDays={setDays} />
      {why !== null && <p className="text-[12.5px] text-muted">{why}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={BTN_PRIMARY} disabled={busy || why !== null}>
          <Fingerprint className="size-4" aria-hidden="true" />
          Save schedule with Windows Hello
        </button>
        {schedule !== null && (
          <button
            type="button"
            className={BTN}
            disabled={busy}
            onClick={() => {
              void onClear().then((cleared) => {
                if (cleared) setEditing(false);
              });
            }}
          >
            <Fingerprint className="size-4" aria-hidden="true" />
            Clear schedule
          </button>
        )}
        <button
          type="button"
          className={BTN}
          onClick={() => {
            setEditing(false);
          }}
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
