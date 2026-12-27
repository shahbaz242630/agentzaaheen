// After a quiet time (a sleeping laptop, a router that forgets) the browser still holds connections that are long
// gone, and the first click on one is lost. So the page keeps its way to the server open while somebody looks at
// it, and after a longer pause it opens a new one before it sends the click.
const QUIET_MS = 10_000;
const LOOK_MS = 5000;
const NEXT_MS = 700; // a dead connection never answers, so the next question does not wait for the last one
const TRIES = 8; // a browser may hold six dead connections at once

// What the way to the server says when it did not get through. The demo itself uses 503 for words of its own.
export const GATEWAY: ReadonlySet<number> = new Set([502, 504, 520, 521, 522, 523, 524, 530]);

const plainFetch = window.fetch.bind(window);
let heard = Date.now(); // when the server last answered
let asking: Promise<void> | null = null;

export const pause = (ms: number) => new Promise<void>((done) => setTimeout(done, ms));

export function answered(): void {
  heard = Date.now();
}

// It asks what opens no desk, so a page left open does not keep one in use.
async function ask(): Promise<void> {
  const enough = new AbortController();
  const one = async (n: number) => {
    await pause(n * NEXT_MS);
    enough.signal.throwIfAborted();
    const answer = await plainFetch("/api/demo", { cache: "no-store", signal: enough.signal });
    if (GATEWAY.has(answer.status)) throw new Error("not there yet");
    answered();
  };
  const late = pause((TRIES + 2) * NEXT_MS);
  // When nothing comes back, the step itself is sent all the same, and says what is wrong.
  await Promise.race([Promise.any(Array.from({ length: TRIES }, (_, n) => one(n))).catch(() => undefined), late]);
  enough.abort();
}

export async function awake(): Promise<void> {
  if (Date.now() - heard < QUIET_MS) return;
  asking ??= ask().finally(() => {
    asking = null;
  });
  await asking;
}

function look(): void {
  if (document.visibilityState === "visible") void awake();
}
document.addEventListener("visibilitychange", look);
window.setInterval(look, LOOK_MS);
