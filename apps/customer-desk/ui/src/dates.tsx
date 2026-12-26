// Every date day first and every time on a 24-hour clock, whatever language the judge's browser speaks. The page
// asks for "the browser's own" way in many places, and the browser's own date and time boxes cannot be told at all.
// Reading this file is enough to change those ways: the dashboard's date boxes import it (words.mjs).
import type { ChangeEvent, ComponentProps } from "react";

import { formatWhen } from "../../../dashboard/src/format";

type Options = Intl.DateTimeFormatOptions;
type Way = (this: Date, locale?: Intl.LocalesArgument, options?: Options) => string;

const OURS = "en-GB";
const HOURS = { hourCycle: "h23" } as const;
const theirs = (name: "toLocaleString" | "toLocaleDateString" | "toLocaleTimeString") =>
  Reflect.get<Date, string>(Date.prototype, name) as Way;

// A call that names its own language is left as it is.
function install(): void {
  const [both, day, time] = [theirs("toLocaleString"), theirs("toLocaleDateString"), theirs("toLocaleTimeString")];
  Date.prototype.toLocaleString = function (this: Date, locale?: Intl.LocalesArgument, options?: Options) {
    if (locale !== undefined) return both.call(this, locale, options);
    // "26 Dec 2026, 13:56": the way the page writes a moment elsewhere.
    if (options === undefined && !Number.isNaN(this.getTime())) return formatWhen(this.toISOString());
    return both.call(this, OURS, { ...options, ...HOURS });
  };
  Date.prototype.toLocaleDateString = function (this: Date, locale?: Intl.LocalesArgument, options?: Options) {
    if (locale !== undefined) return day.call(this, locale, options);
    return day.call(this, OURS, options ?? { day: "numeric", month: "short", year: "numeric" });
  };
  Date.prototype.toLocaleTimeString = function (this: Date, locale?: Intl.LocalesArgument, options?: Options) {
    if (locale !== undefined) return time.call(this, locale, options);
    return time.call(this, OURS, { ...options, ...HOURS });
  };
}

install();

const DAY = new Intl.DateTimeFormat(OURS, {
  weekday: "short",
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "UTC", // a day has no time zone
});

// The page's field look fills its row; these two are only as wide as what they hold.
const narrow = (look: string) => look.replace("w-full", "");

// The browser's own date box, unseen but still what is clicked, tapped and typed in; over it the day in our words.
export function DayField({ value, className = "", ...rest }: ComponentProps<"input"> & { value: string }) {
  return (
    <span className={`relative inline-block focus-within:border-brand focus-within:ring-3 focus-within:ring-brand-soft ${narrow(className)}`}>
      <span aria-hidden="true">{value === "" ? "Choose a day" : DAY.format(new Date(`${value}T00:00:00Z`)).replace(",", "")}</span>
      <input
        {...rest}
        type="date"
        value={value}
        className="absolute inset-0 size-full cursor-pointer opacity-0"
        onClick={(event) => {
          try {
            event.currentTarget.showPicker();
          } catch {
            // An older browser: its box still takes the day by hand.
          }
        }}
      />
    </span>
  );
}

interface TimeProps {
  id?: string;
  value: string; // "07:00", or empty
  className?: string;
  onChange: (event: { target: { value: string } }) => void; // as the box it stands in for
}

const two = (n: number) => String(n).padStart(2, "0");
const DAY_HOURS = Array.from({ length: 24 }, (_, n) => two(n));
const FIVES = Array.from({ length: 12 }, (_, n) => two(n * 5));

// Hours and minutes to choose from.
export function TimeField({ id, value, className = "", onChange }: TimeProps) {
  const [hour = "", minute = ""] = value.split(":");
  const minutes = minute === "" || FIVES.includes(minute) ? FIVES : [...FIVES, minute].sort();
  const pick = (next: string) => {
    onChange({ target: { value: next } });
  };
  const box = `${narrow(className)} w-auto font-mono`;
  return (
    <span className="flex items-center gap-1.5">
      <select
        id={id}
        aria-label="Hour"
        className={box}
        value={hour}
        onChange={(event: ChangeEvent<HTMLSelectElement>) => {
          pick(`${event.target.value}:${minute || "00"}`);
        }}
      >
        {hour === "" && <option value="">--</option>}
        {DAY_HOURS.map((one) => (
          <option key={one}>{one}</option>
        ))}
      </select>
      <span aria-hidden="true">:</span>
      <select
        aria-label="Minutes"
        className={box}
        value={minute}
        onChange={(event: ChangeEvent<HTMLSelectElement>) => {
          pick(`${hour || "00"}:${event.target.value}`);
        }}
      >
        {minute === "" && <option value="">--</option>}
        {minutes.map((one) => (
          <option key={one}>{one}</option>
        ))}
      </select>
    </span>
  );
}
