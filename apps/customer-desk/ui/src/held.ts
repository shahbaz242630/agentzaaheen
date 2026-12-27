// Why the full round cannot start now, in words, or null: said beside the button instead of after it.
import { useEffect, useState } from "react";

import { api } from "../../../dashboard/src/api";
import { useRounds } from "./live";
import { useSetup } from "./setupState";
import { whyNoRun } from "./whyNot";

const LIVE = "desert-rose";

async function look(chain: string | null): Promise<string | null> {
  const [team, chains] = await Promise.all([api.agents(LIVE), api.chains(LIVE)]);
  const full = chains.chains.find((one) => one.id === chain);
  if (full !== undefined && full.state !== "on") return "The full round is paused. Resume it under Agents, Chains.";
  const why = whyNoRun(LIVE, full?.steps ?? [], team.agents, team.enabled, "under Agents");
  if (why !== null) return why;
  const other = chains.chains.find((one) => one.id !== chain && one.last_run?.state === "running");
  return other === undefined ? null : `"${other.name}" is running now. The full round can start when it is done.`;
}

export function useHeld(): string | null {
  const rounds = useRounds();
  const round = useSetup()?.round;
  const chain = round?.chain_id ?? null;
  const state = round?.state;
  const [held, setHeld] = useState<string | null>(null);
  useEffect(() => {
    if (state === undefined) return;
    let live = true;
    look(chain).then(
      (found) => {
        if (live) setHeld(found);
      },
      () => undefined, // not known: the server still says no in words
    );
    return () => {
      live = false;
    };
  }, [rounds, chain, state]);
  return state === "working" ? null : held;
}
