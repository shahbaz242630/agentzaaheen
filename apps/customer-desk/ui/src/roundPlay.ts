// Plays what the agents did (`round.recent`) one after the other, for every place that shows it at once.
// The page asks every 1.5 s and may learn of several at a time. It never falls behind the end: with the
// round's end the line is emptied at once.
import { useEffect, useSyncExternalStore } from "react";

import type { Round } from "./setupState";

export type Doing = NonNullable<Round["recent"]>[number];

const LEAST_MS = 650; // so each can be read
const LOOK_MS = 1500; // about the time until more is known
const MOST_WAITING = 5;

interface Shown {
  now: Doing | null;
  before: Doing | null; // on its way out
}
const NOTHING: Shown = { now: null, before: null };

let shown = NOTHING;
let run: string | null = null;
let seen = new Set<string>();
let waiting: Doing[] = [];
let timer: number | undefined;
let since = 0; // when the present one came
const listeners = new Set<() => void>();

function show(next: Shown): void {
  shown = next;
  for (const listener of listeners) listener();
}

function play(): void {
  window.clearTimeout(timer);
  timer = undefined;
  const next = waiting.shift();
  if (next === undefined) return;
  since = Date.now();
  show({ now: next, before: shown.now });
  if (waiting.length > 0) timer = window.setTimeout(play, Math.max(LEAST_MS, LOOK_MS / (waiting.length + 1)));
}

function forget(): void {
  window.clearTimeout(timer);
  timer = undefined;
  waiting = [];
  seen = new Set();
  run = null;
  if (shown !== NOTHING) show(NOTHING);
}

// Told the same round by several places; only what is new counts.
function hear(round: Round): void {
  if (round.state !== "working") {
    forget();
    return;
  }
  const mine = round.run ?? null;
  const first = mine !== run;
  if (first) forget();
  run = mine;
  const fresh = (round.recent ?? []).filter((one) => !seen.has(one.id));
  for (const one of fresh) seen.add(one.id);
  if (fresh.length === 0) return;
  // A page opened in the middle begins with the newest.
  waiting = first ? fresh.slice(-2) : [...waiting, ...fresh].slice(-MOST_WAITING);
  if (timer === undefined) timer = window.setTimeout(play, Math.max(0, LEAST_MS - (Date.now() - since)));
}

// One function for every render: a new one each time would leave and come back, and forget what was playing.
function listen(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) forget();
  };
}

export function usePlayed(round: Round): Shown {
  useEffect(() => {
    hear(round);
  }, [round]);
  const played = useSyncExternalStore(listen, () => shown);
  return round.state === "working" ? played : NOTHING;
}
