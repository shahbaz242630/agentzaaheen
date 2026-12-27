// The real page reads most screens once, when they open: its agents take minutes. Here an agent is done in
// seconds, so the page is told when an agent got further, and when the owner did something, on any screen.
import { useSyncExternalStore } from "react";

import { useSignedIn } from "./signedIn";
import { answered, awake } from "./wake";

const PULSE = "/api/workspaces/desert-rose/pulse";
// Said on the window after each step of the set-up, so what shows how far it is asks again (./setupState).
export const SETUP_MOVED = "az-demo:setup-moved";
const QUIET_MS = 700; // several steps close together are one change
const REOPEN_MS = 5000; // a browser gives up for good when a reconnect is answered with an error

interface Pulse {
  mark: string; // moves when an agent got further
  yours: string; // moves with each step of the owner
}
// How often each happened since the page opened.
export interface Rounds {
  agents: number;
  owner: number;
}

let last: Pulse | null = null;
let rounds: Rounds = { agents: 0, owner: 0 };
let source: EventSource | null = null;
let timer: number | undefined;
let reopening: number | undefined;
const listeners = new Set<() => void>();

async function look(): Promise<void> {
  try {
    const answer = await fetch(PULSE, { headers: { Accept: "application/json" } });
    if (!answer.ok) return;
    const now = (await answer.json()) as Pulse;
    const agents = last !== null && last.mark !== now.mark;
    const owner = last !== null && last.yours !== now.yours;
    last = now;
    if (!agents && !owner) return;
    rounds = { agents: rounds.agents + Number(agents), owner: rounds.owner + Number(owner) };
    for (const listener of listeners) listener();
    // Home, the menu and the bell already read again on these two, so they need nothing of their own.
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new Event("agentzaaheen:tasks-seen"));
  } catch {
    // The next event looks again.
  }
}

function soon(): void {
  if (source === null) return;
  window.clearTimeout(timer);
  timer = window.setTimeout(() => void look(), QUIET_MS);
}

// Moves when a change of the owner starts and again when it ends, so whoever read before or during it knows.
let changes = 0;
let going = 0;
export const ownChanges = () => changes;
export const changing = () => going > 0;

// A step on a sample business changes no desk the server tells about, so the page's own steps count too.
const plainFetch = window.fetch.bind(window);
window.fetch = async (input, init) => {
  const path = typeof input === "string" ? input : "";
  const step = init?.method !== undefined && init.method !== "GET" && !/\/(?:read|options|seen|chat|conversation)$/.test(path);
  if (!step) {
    if (init?.method !== undefined && init.method !== "GET") await awake();
    const read = await plainFetch(input, init);
    answered();
    return read;
  }
  changes += 1;
  going += 1;
  let answer: Response;
  try {
    await awake();
    answer = await plainFetch(input, init);
    answered();
  } finally {
    changes += 1;
    going -= 1;
  }
  if (answer.ok) {
    if (source !== null) void look(); // the owner's own step shows at once
    if (path.startsWith("/api/setup")) window.dispatchEvent(new Event(SETUP_MOVED));
  }
  return answer;
};

function listen(): void {
  const opened = new EventSource("/api/events");
  source = opened;
  opened.addEventListener("desk", soon);
  opened.addEventListener("error", () => {
    if (source !== opened || opened.readyState !== EventSource.CLOSED) return; // it comes back by itself
    window.clearTimeout(reopening);
    reopening = window.setTimeout(() => {
      if (source !== opened) return;
      listen();
      soon(); // what happened meanwhile
    }, REOPEN_MS);
  });
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (source === null) listen();
  return () => {
    listeners.delete(listener);
    if (listeners.size > 0) return;
    source?.close();
    source = null;
    last = null;
    window.clearTimeout(timer);
    window.clearTimeout(reopening);
  };
}

export function useRounds(): Rounds {
  return useSyncExternalStore(subscribe, () => rounds);
}

// Moves with every change, so a panel can read again in place and keep what it said about the owner's own step.
export function useFresh(): number {
  const { agents, owner } = useRounds();
  return agents + owner;
}

function Listening() {
  useRounds();
  return null;
}

// Listens on every page while the demo is open, so Home and the bell follow too.
export function Follow() {
  return useSignedIn() ? <Listening /> : null;
}
