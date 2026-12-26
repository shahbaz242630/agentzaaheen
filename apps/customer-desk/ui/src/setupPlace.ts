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

export function placeOf(setup: SetupState): Place {
  const { at, choice } = kept();
  const from = setup.brought ?? choice;
  return {
    at:
      setup.stage === "welcome"
        ? at === "bring" || at === "scout"
          ? at
          : "welcome"
        : setup.stage === "scout" || setup.stage === "team"
          ? setup.stage
          : "connect",
    choice: {
      what: WHATS.find((one) => one === from.what) ?? FIRST.what,
      how: HOWS.find((one) => one === from.how) ?? FIRST.how,
    },
  };
}
