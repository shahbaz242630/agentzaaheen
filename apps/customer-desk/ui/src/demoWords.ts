// The server's one code for a step that is real in a customer's own install and cannot be done here.
export * from "../../../dashboard/src/outerSignIn";
import { notDone as theirs } from "../../../dashboard/src/outerSignIn";

export const NOT_HERE = "demo.not_here";
export const NOT_HERE_WORDS =
  "Not available in this demo, so nothing changed. It works in your own install, where you connect your own services.";

// The other codes the demo's server has of its own.
const WORDS: Record<string, string> = {
  [NOT_HERE]: NOT_HERE_WORDS,
  "demo.sample_only":
    "Nothing was changed: this is a sample business. In this demo only the agents of Desert Rose Trading really work. Open it to try this step.",
  "demo.no_new_projects": "This demo brings its own businesses, so you cannot add another one here.",
  "demo.not_yet": "Today's summaries are not due yet. The newest ones are from yesterday.",
  "run.workspace_off": "The project's agents are switched off. Switch them on under Agents, then try again.",
  "run.workspace_cap_used": "The spending limit is used up, so nothing was started. What is already done stays.",
  "run.agent_cap_used": "An agent's monthly cap is used up. Raise it on its page under Agents, then try again.",
  "run.no_workspace_cap": "The project has no monthly cap. Set one under Agents, then try again.",
  "run.no_agent_cap": "An agent has no monthly cap. Set one on its page under Agents, then try again.",
  "run.no_agent": "An agent that is needed is not in this project any more.",
  "run.busy": "The agents are at work already. Try again when they are done.",
  "chain.not_on": "The full round is paused. Resume it under Agents, Chains, then try again.",
  "chain.busy": "The agents are at work already. Try again when they are done.",
  "chain.unknown": "The full round is not there any more.",
  "ask.busy": "The first agent is busy with another task. Try again when it is done.",
  "request.too_many": "That was very quick. Please wait a moment, then try again.",
  "run.agent_off": "An agent that is needed is switched off. Switch it on under Agents, then try again.",
  "agents.cap_too_big": "That cap is too high. The most is 100,000 dollars a month.",
  "demo.busy": "The demo is reading other files right now. Please try again in a moment.",
  "scout.cap": "The project's monthly cap is used up, so the scout did not look. You can raise it below.",
  "demo.full": "This demo keeps no more changes of this kind for this business. Sign out and in again for a fresh one.",
  "yes.refused": "That yes was for something else or came too late, so nothing was changed. Please try again.",
  "lesson.changed": "That lesson was already decided. Look at the list again.",
};

export function notDone(code: string | null | undefined, otherwise?: string): string {
  return (code ? WORDS[code] : undefined) ?? theirs(code, otherwise);
}
