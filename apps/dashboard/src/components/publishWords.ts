// The plain words the publishing screens share (ADR-SEC-024).
import { ApiError, type Protection } from "../api";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem } from "../passkey";

export const SET_UP_PLACE = "Customize, Project connections, GitHub publishing";

const REASON: Record<string, string> = {
  "publishing.not_available": "Publishing needs the database. Start the dashboard with --switches.",
  "publishing.not_allowed": "Only an owner or admin of this project can do that.",
  "publishing.store_unavailable": "The database did not answer. Is it running?",
};

// Why something did not work: the server's own words when it sent them, else ours.
export function publishSaid(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  if (!(failure instanceof ApiError)) return notDone(null);
  if (failure.why !== null) return failure.why;
  return (failure.code && REASON[failure.code]) ?? notDone(failure.code);
}

// What guards the default branch, only as far as GitHub showed it. "Could not check" is never "protected".
export function protectionWords(protection: Protection, base: string): { words: string; ok: boolean } {
  switch (protection) {
    case "pull_request":
      return { words: `Changes to ${base} need a pull request.`, ok: true };
    case "some_rules":
      return {
        words: `GitHub has some rules on ${base}, but we could not see whether changes need a pull request. Check it on GitHub.`,
        ok: false,
      };
    case "none":
      return {
        words: `${base} is not protected: this key could change it directly. On GitHub, add a rule that changes to ${base} need a pull request.`,
        ok: false,
      };
    case "unknown":
      return { words: `We could not check whether ${base} is protected. Check it on GitHub.`, ok: false };
  }
}

export function publicWords(isPublic: boolean): string {
  return isPublic ? "Public: anyone can read it" : "Private";
}
