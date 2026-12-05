import { useEffect, useState } from "react";

import { usableZone, zoneLabel } from "../../settings";

// "Fri 5 Dec" and "07:00" in ``zone``, whatever the computer's own time zone.
export function zoneWords(at: Date, zone: string): { day: string; time: string } {
  const timeZone = usableZone(zone);
  const day = new Intl.DateTimeFormat("en-GB", { timeZone, weekday: "short", day: "numeric", month: "short" });
  const time = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  return { day: day.format(at).replace(",", ""), time: time.format(at) };
}

const systemNow = () => new Date();

// The owner's local time in the zone from the settings, ticking, named after its place ("07:00 Dubai").
export function ZoneClock({ zone, now = systemNow }: { zone: string; now?: () => Date }) {
  const [at, setAt] = useState(now);
  useEffect(() => {
    // Check every 10 s so the minute changes on time without a busy timer.
    const timer = setInterval(() => {
      setAt(now());
    }, 10_000);
    return () => {
      clearInterval(timer);
    };
  }, [now]);
  const { day, time } = zoneWords(at, zone);
  return (
    <time dateTime={at.toISOString()} className="flex items-center gap-3.5 font-mono text-[12.5px] text-body tabular">
      <span>{day}</span>
      <span>
        {time} {zoneLabel(usableZone(zone))}
      </span>
    </time>
  );
}
