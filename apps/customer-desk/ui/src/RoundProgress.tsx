// The moving part of a round: a bar from the real steps, and what the agents are doing in a few words.
import "./round.css";

import { useEffect, useRef, useState } from "react";

import { type Doing as Activity, usePlayed } from "./roundPlay";
import type { Round } from "./setupState";
import { useCalm } from "./useCalm";

const ENDING_MS = 900; // the full bar, before it goes

export const useDoing = (round: Round): Activity | null => usePlayed(round).now;

// Between two looks it glides on, always short of where the next real step takes it.
function reached({ state, progress = 0, next = progress }: Round): number {
  return state === "done" ? 1 : progress + (next - progress) * 0.85;
}

// True while a round works, and for a moment after it is done: the bar is seen to fill up.
function useMoving(round: Round): boolean {
  const [was, setWas] = useState(false);
  const { state } = round;
  const worked = useRef(false);
  useEffect(() => {
    if (state === "working") {
      worked.current = true;
      setWas(true);
      return;
    }
    const filling = worked.current && state === "done";
    worked.current = false;
    if (!filling) {
      setWas(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setWas(false);
    }, ENDING_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [state]);
  return state === "working" || (state === "done" && was);
}

// `edge`: along the lower edge of the strip, only to look at.
export function Bar({ round, edge = false }: { round: Round; edge?: boolean }) {
  const moving = useMoving(round);
  if (!moving || round.progress === undefined) return null;
  const at = reached(round);
  const said = edge
    ? { "aria-hidden": true }
    : {
        role: "progressbar",
        "aria-label": "How far the round is",
        "aria-valuemin": 0,
        "aria-valuemax": 100,
        "aria-valuenow": Math.floor((round.state === "done" ? 1 : round.progress) * 100),
      };
  return (
    <span className={`round-bar ${edge ? "round-bar-edge" : ""}`} data-state={round.state} {...said}>
      <span className="round-bar-fill" style={{ transform: `scaleX(${String(at)})` }} />
    </span>
  );
}

// The title names the agent at work, so only what another one did a moment ago has its name with it.
function Words({ one, atWork }: { one: Activity; atWork: string | null }) {
  return (
    <>
      {one.agent !== atWork && <span className="font-medium text-ink">{one.agent}: </span>}
      {one.text}
    </>
  );
}

// The present activity comes in and the one before goes out, in the same place. A screen reader hears the
// agent's step from the title beside it, not each of these. `own`: in the agent's own row.
export function Doing({ round, own = false, className = "" }: { round: Round; own?: boolean; className?: string }) {
  const { now, before } = usePlayed(round);
  const calm = useCalm();
  if (round.state !== "working" || now === null) return null;
  const leaving = !calm && (!own || before?.agent === now.agent) ? before : null;
  return (
    <span className={`round-doing text-body ${className}`} aria-hidden="true">
      {leaving !== null && (
        <span key={leaving.id} className="round-words round-goes">
          <Words one={leaving} atWork={round.agent} />
        </span>
      )}
      <span key={now.id} className="round-words round-comes">
        <Words one={now} atWork={round.agent} />
      </span>
    </span>
  );
}

// Both together, as Home shows them.
export function RoundLine({ round }: { round: Round }) {
  if (!useMoving(round)) return null;
  return (
    <div className="round-line" data-state={round.state}>
      <Bar round={round} />
      <Doing round={round} className="mt-2 text-[13px]" />
    </div>
  );
}
