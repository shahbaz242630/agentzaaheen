// How far this demo is (GET /api/setup), read again whenever something moved. The strip and the guide share it.
import { useSyncExternalStore } from "react";
import { z } from "zod";

const Count = z.number().int().nonnegative();
const Setup = z.object({
  stage: z.enum(["welcome", "scout", "team", "connections", "workspace"]),
  others: z.boolean(), // every sample business is shown
  samples: z.array(z.object({ id: z.string(), name: z.string(), kind: z.string(), team: z.array(z.string()), added: z.boolean() })),
  team: z.array(z.object({ area: z.string(), agent: z.string(), what: z.string(), on: z.boolean() })),
  pillars: z.array(
    z.object({
      id: z.string(),
      name: z.string(),
      connected: z.string().nullable(), // the id of the option
      options: z.array(z.object({ id: z.string(), name: z.string() })),
    }),
  ),
  round: z.object({
    state: z.enum(["never", "working", "done", "failed"]),
    step: Count,
    steps: Count,
    agent: z.string().nullable(),
    areas: z.array(z.string()).optional(), // the agents that set out in it, by area
    reason: z.string().nullable().optional(), // why it stopped, when it did
    chain_id: z.string().nullable(), // null: the visitor removed the full round
    emails_read: Count,
    replies_waiting: Count,
    left_to_you: Count,
    website_faults: Count,
    faults_left: Count.optional(), // of them, those still on the website
    posts_waiting: Count,
    run: z.string().nullable().optional(), // which round this is, while it is not done
    progress: z.number().min(0).max(1).optional(), // from the real steps; 1 only when the round is done
    next: z.number().min(0).max(1).optional(), // where the next real step takes it at least
    recent: z.array(z.object({ id: z.string(), agent: z.string(), text: z.string() })).optional(), // what the agents did last
  }),
});
export type Setup = z.infer<typeof Setup>;
export type Round = Setup["round"];
export type Mate = Setup["team"][number];
export type Area = Setup["pillars"][number];

// `undefined`: not asked yet. `null`: this server has no set-up, so nothing is shown about it.
let known: Setup | null | undefined;
let asked = 0;
let ended = false; // a round of this desk has ended since the page opened
const listeners = new Set<() => void>();

function tell(next: Setup | null | undefined): void {
  known = next;
  if (next == null) ended = false;
  else if (next.round.state === "done" || next.round.state === "failed") ended = true;
  for (const listener of listeners) listener();
}

export async function readSetup(): Promise<void> {
  asked += 1;
  const mine = asked;
  let found: Setup | null = known ?? null; // an answer that cannot be read changes nothing
  try {
    const answer = await fetch("/api/setup", { headers: { Accept: "application/json" } });
    if (answer.status === 404) found = null;
    else if (answer.ok) found = Setup.parse(await answer.json());
  } catch {
    // Offline for a moment: the next change asks again.
  }
  if (mine === asked) tell(found);
}

export function forgetSetup(): void {
  asked += 1;
  tell(undefined);
}

export const useSetup = () =>
  useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    () => known,
  );

// Numbers and briefings show from the first round's end on, also while a later one works.
export function useHasRun(): boolean {
  useSetup();
  return ended;
}

// Whether the dashboard itself is on show, not the steps before it.
export function useInWorkspace(): boolean {
  const setup = useSetup();
  return setup === null || setup?.stage === "workspace";
}
