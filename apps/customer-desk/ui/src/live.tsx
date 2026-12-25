// The real page reads most screens once, when they open: its agents take minutes. Here an agent is done in
// seconds, so the page listens to the demo's own events and is told when an agent got further.
import { useSyncExternalStore } from "react";

import { useSignedIn } from "./signedIn";

const PULSE = "/api/workspaces/desert-rose/pulse";
const QUIET_MS = 700; // several steps close together are one change

let mark: string | null = null;
let round = 0; // how often an agent got further since the page opened
let source: EventSource | null = null;
let timer: number | undefined;
const listeners = new Set<() => void>();

async function look(): Promise<void> {
  try {
    const answer = await fetch(PULSE, { headers: { Accept: "application/json" } });
    if (!answer.ok) return;
    const { mark: now } = (await answer.json()) as { mark: string };
    const moved = mark !== null && mark !== now;
    mark = now;
    if (!moved) return;
    round += 1;
    for (const listener of listeners) listener();
    // Home and the bell already read again on these two, so they need nothing of their own.
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new Event("agentzaaheen:tasks-seen"));
  } catch {
    // The next event looks again.
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (source === null) {
    source = new EventSource("/api/events");
    source.addEventListener("desk", () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void look(), QUIET_MS);
    });
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size > 0) return;
    source?.close();
    source = null;
    mark = null;
    window.clearTimeout(timer);
  };
}

// A number that goes up each time an agent got further.
export function useRound(): number {
  return useSyncExternalStore(subscribe, () => round);
}

function Listening() {
  useRound();
  return null;
}

// Listens on every page while the demo is open, so Home and the bell follow too.
export function Follow() {
  return useSignedIn() ? <Listening /> : null;
}
