import { useEffect, useState } from "react";

const ZONE = "Asia/Dubai";
const DAY = new Intl.DateTimeFormat("en-GB", { timeZone: ZONE, weekday: "short", day: "numeric", month: "short" });
const TIME = new Intl.DateTimeFormat("en-GB", { timeZone: ZONE, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

// "Fri 5 Dec" and "07:00" in Dubai, whatever the computer's own time zone.
export function dubaiWords(at: Date): { day: string; time: string } {
  return { day: DAY.format(at).replace(",", ""), time: TIME.format(at) };
}

const systemNow = () => new Date();

// The Chairman's local time, ticking. Read out once, not on every tick.
export function DubaiClock({ now = systemNow }: { now?: () => Date }) {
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
  const { day, time } = dubaiWords(at);
  return (
    <time dateTime={at.toISOString()} className="flex items-center gap-3.5 font-mono text-[12.5px] text-body tabular">
      <span>{day}</span>
      <span>
        {time} Dubai
      </span>
    </time>
  );
}
