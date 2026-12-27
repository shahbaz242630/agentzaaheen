// Why an agent or a chain cannot start now, in words, or null: the button is off beforehand and says it.
import type { AgentOut } from "../../../dashboard/src/api";

const FREE = "head-of-operations"; // code puts its report together, so it costs nothing and no cap stops it
const usedUp = ({ role_id, cap_minor, spent_minor }: AgentOut) => role_id !== FREE && cap_minor !== null && spent_minor >= cap_minor;

// ``on``: the project's own switch.
export function whyNoTask(slug: string, agent: AgentOut, on: boolean): string | null {
  if (slug !== "desert-rose") return "This business is a sample: its agents do not run here.";
  if (!on) return "The agents of this project are switched off. Switch them on first, under All agents.";
  if (!agent.enabled) return "This agent is switched off. Switch it on above first.";
  if (usedUp(agent)) return "This agent's monthly cap is used up. Raise it in Settings below.";
  return null;
}

// ``where``: where the switches are, seen from the button.
export function whyNoRun(
  slug: string,
  steps: readonly { agent_id: string }[],
  agents: readonly AgentOut[],
  on: boolean,
  where: "above" | "under Agents" = "above",
): string | null {
  if (slug !== "desert-rose") return "This business is a sample: its agents do not run here.";
  if (!on) return `The agents of this project are switched off. Switch them on ${where} first.`;
  const team = agents.filter((one) => steps.some((step) => step.agent_id === one.id));
  const off = team.find((one) => !one.enabled);
  if (off !== undefined) return `${off.title} is switched off. Switch it on ${where} first.`;
  const spent = team.find(usedUp);
  return spent === undefined ? null : `${spent.title}'s monthly cap is used up. Raise it on its own page${where === "above" ? "" : ", under Agents"}.`;
}
