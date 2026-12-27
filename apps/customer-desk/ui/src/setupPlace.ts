// Where the judge is. The server knows the big steps; the small ones before the scout starts are kept in this tab.
import { type Choice, HOWS, type SetupState, WHATS } from "./setupApi";

export type At = "welcome" | "bring" | "scout" | "team" | "connect";
interface Place {
  at: At;
  choice: Choice;
}

const KEY = "az-demo-setup";
const FIRST: Choice = { what: "business", how: "folder" };

export function keepPlace(place: Place): void {
  try {
    sessionStorage.setItem(KEY, JSON.stringify(place));
  } catch {
    // storage blocked: a reload then starts at the welcome
  }
}

// For a fresh demo.
export function forgetPlace(): void {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // storage blocked: nothing was kept
  }
}

function kept(): { at?: unknown; choice: Partial<Record<keyof Choice, unknown>> } {
  try {
    const found = JSON.parse(sessionStorage.getItem(KEY) ?? "null") as { at?: unknown; choice?: object } | null;
    return { at: found?.at, choice: found?.choice ?? {} };
  } catch {
    return { choice: {} };
  }
}

// Whether a step can be shown: the team only after the scout (or without it, by hand), the areas only after the yes.
export function canShow(at: unknown, { stage }: SetupState): at is At {
  if (at === "team") return stage === "team" || stage === "connections";
  if (at === "connect") return stage === "connections";
  return at === "welcome" || at === "bring" || at === "scout";
}

// The step and the choice this tab showed last, also when the judge had gone back. Without them: as far as the server is.
export function placeOf(setup: SetupState): Place {
  const { at, choice } = kept();
  const from = { ...setup.brought, ...choice };
  const far = setup.stage === "connections" || setup.stage === "workspace" ? "connect" : setup.stage;
  return {
    at: canShow(at, setup) ? at : far,
    choice: {
      what: WHATS.find((one) => one === from.what) ?? FIRST.what,
      how: HOWS.find((one) => one === from.how) ?? FIRST.how,
    },
  };
}
