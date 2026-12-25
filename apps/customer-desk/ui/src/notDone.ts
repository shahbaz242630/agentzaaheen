// The dashboard asks notDone() for the words of a refusal no panel has its own words for. The demo's server
// refuses some steps on purpose, so it says which and where to go instead. The rest is the dashboard's own.
import { notDone as own } from "../../../dashboard/src/outerSignIn";

export { OUTER_SIGN_IN_ENDED, OUTER_SIGN_IN_WORDS, OuterSignInEndedContext, useOuterSignInEnded } from "../../../dashboard/src/outerSignIn";

const WORDS: Record<string, string> = {
  "demo.sample_only":
    "Nothing was changed: this is a sample business. In this demo only the agents of Desert Rose Trading really work. Open it to try this step.",
  "demo.no_new_projects": "This demo has four ready businesses, so you cannot add another one here.",
  "demo.not_yet": "Today's summaries are made at 05:00. The newest ones are from yesterday.",
  "demo.full": "This demo keeps no more changes of this kind for this business. Sign out and in again for a fresh one.",
  "yes.refused": "That yes was for something else or came too late, so nothing was changed. Please try again.",
  "lesson.changed": "That lesson was already decided. Look at the list again.",
};

export function notDone(code: string | null | undefined, otherwise?: string): string {
  return (code ? WORDS[code] : undefined) ?? own(code, otherwise);
}
