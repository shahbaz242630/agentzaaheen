// How far this demo is (GET /api/setup), read again whenever something moved. The strip and the guide share it.
import { useSyncExternalStore } from "react";
import { z } from "zod";

const Count = z.number().int().nonnegative();
const Setup = z.object({
  stage: z.enum(["welcome", "scout", "team", "connections", "workspace"]),
  others: z.boolean(), // the three sample businesses are shown
  round: z.object({
    state: z.enum(["never", "working", "done", "failed"]),
    step: Count,
    steps: Count,
    agent: z.string().nullable(),
    chain_id: z.string().nullable(), // null: the visitor removed the full round
    emails_read: Count,
    replies_waiting: Count,
    left_to_you: Count,
    website_faults: Count,
    posts_waiting: Count,
  }),
});
export type Setup = z.infer<typeof Setup>;
export type Round = Setup["round"];

// `undefined`: not asked yet. `null`: this server has no set-up, so nothing is shown about it.
let known: Setup | null | undefined;
let asked = 0;
const listeners = new Set<() => void>();

function tell(next: Setup | null | undefined): void {
  known = next;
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

// Whether the dashboard itself is on show, not the steps before it.
export function useInWorkspace(): boolean {
  const setup = useSetup();
  return setup === null || setup?.stage === "workspace";
}
