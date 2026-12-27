// The set-up as the demo's server tells it, and the steps the judge takes.
import { z } from "zod";

import { GATEWAY, pause } from "./wake";

const Why = { reason: z.string().nullable(), quote: z.string().nullable(), file: z.string().nullable() };
const Setup = z.object({
  stage: z.enum(["welcome", "scout", "team", "connections", "workspace"]),
  brought: z.object({ what: z.string().nullable(), how: z.string().nullable() }).nullable(),
  documents: z.array(z.string()),
  scout: z.object({
    state: z.enum(["idle", "working", "done", "failed"]),
    error: z.string().nullable(),
    about: z.string().nullable(),
    dropped: z.number(),
  }),
  team: z.array(z.object({ area: z.string(), agent: z.string(), what: z.string(), on: z.boolean(), ...Why })),
  suggested: z.array(z.object({ area: z.string(), name: z.string(), label: z.string(), ...Why })),
  pillars: z.array(
    z.object({
      id: z.string(),
      name: z.string(),
      what: z.string(),
      works_here: z.boolean(),
      connected: z.string().nullable(), // the id of the option
      options: z.array(z.object({ id: z.string(), name: z.string(), what: z.string(), guide: z.array(z.string()), soon: z.boolean() })),
    }),
  ),
});
export type SetupState = z.infer<typeof Setup>;
export type Pillar = SetupState["pillars"][number];

export const WHATS = ["business", "website", "shop", "app", "saas"] as const;
export const HOWS = ["github", "folder"] as const;
export interface Choice {
  what: (typeof WHATS)[number];
  how: (typeof HOWS)[number];
}

// The demo ended, or somebody signed out in another tab.
export class SignedOut extends Error {}
// The server said no, and why.
export class Refused extends Error {
  constructor(readonly code: string) {
    super(code);
  }
}

const WAIT_MS = 10_000;
const AGAIN_MS = [600, 1500]; // the pauses before the second and the third try

// Every step of the set-up may be sent twice without harm, so one that got lost on the way is sent again.
async function sent(path: string, init: RequestInit): Promise<Response> {
  for (const wait of AGAIN_MS) {
    try {
      const answer = await fetch(path, { ...init, signal: AbortSignal.timeout(WAIT_MS) });
      if (!GATEWAY.has(answer.status)) return answer;
    } catch {
      // Lost on the way.
    }
    await pause(wait);
  }
  return fetch(path, { ...init, signal: AbortSignal.timeout(WAIT_MS) });
}

async function call(path: string, init: RequestInit): Promise<Response> {
  const answer = await sent(`/api/setup${path}`, init);
  if (answer.status === 401) throw new SignedOut();
  if (answer.ok) return answer;
  const told: unknown = await answer.json().catch(() => null);
  const detail = typeof told === "object" && told !== null && "detail" in told ? told.detail : null;
  throw new Refused(typeof detail === "string" ? detail : "");
}

// Asked first by a page that opens: the set-up itself is for people who are signed in.
export async function isSignedIn(): Promise<boolean> {
  const answer = await sent("/api/session", {});
  return z.object({ signed_in: z.boolean() }).parse(await answer.json()).signed_in;
}

export async function readSetup(): Promise<SetupState> {
  const answer = await call("", { headers: { Accept: "application/json" } });
  return Setup.parse(await answer.json());
}

async function send(path: string, body?: unknown): Promise<void> {
  const headers = { "X-AgentZaaheen-Request": "1" };
  await call(
    path,
    body === undefined
      ? { method: "POST", headers }
      : { method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify(body) },
  );
}

export const steps = {
  start: (choice: Choice) => send("/start", { source: "sample", ...choice }),
  byHand: (choice: Choice) => send("/by-hand", { source: "sample", ...choice }), // when the scout cannot finish
  lookAgain: () => send("/scout"),
  team: (areas: string[]) => send("/team", { areas }),
  connect: (pillar: string, option: string) => send(`/pillars/${encodeURIComponent(pillar)}`, { option }),
  connectRest: () => send("/pillars", {}),
  finish: () => send("/finish"),
};

const WORDS: Record<string, string> = {
  "run.busy": "The scout is still reading. Please wait a moment, then try again.",
  "request.too_many": "That was very quick. Please wait a moment, then try again.",
  "setup.no_team": "Please approve a team first.",
  "setup.not_connected": "One of the five areas is still open. Please connect it first.",
  "setup.not_scouted": "The scout has not finished yet. Please go back and start it.",
};
export const LIMIT_WORDS =
  "The demo's spending limit is reached, so the scout cannot read now. You can choose the team yourself.";
export const isLimit = (code: string | null) => code === "scout.limit" || code?.startsWith("limit.") === true;

export function problemOf(error: unknown): string {
  if (!(error instanceof Refused)) return "The demo could not be reached. Please check your connection and try again.";
  if (isLimit(error.code)) return LIMIT_WORDS;
  return WORDS[error.code] ?? "That did not work, and nothing was changed. Please try again.";
}
