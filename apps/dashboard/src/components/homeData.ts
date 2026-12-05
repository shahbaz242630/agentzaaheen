// The Home screen's figures, worked out only from what the API already gives (design A2, slice 2).
// Nothing here is made up: a figure that cannot be worked out is said to be unknown or left out.

import type { BoardMessage, Card, Metric, ProjectDetail, ProjectSummary, Proposal, WorkspaceAgents } from "../api";
import { capWords, formatValue, money } from "../format";
import { DEFAULT_SETTINGS, usableZone, zoneLabel } from "../settings";
import { zoneWords } from "./ui/ZoneClock";

// What one workspace's read gave: its data, "failed", or nothing yet (undefined, still loading).
export type Seen<T> = Record<string, T | "failed">;

// One line about a workspace's agents: honest when there are none, or when they can't be read.
export function agentLine(found: WorkspaceAgents | "failed" | undefined): string {
  if (found === undefined) return "Agents: …";
  if (found === "failed") return "Agents: could not be read";
  if (found.agents.length === 0) return "Agents: none yet";
  const on = found.agents.filter((a) => a.enabled).length;
  const counts = `${String(found.agents.length)} (${String(on)} on)`;
  return `Agents: ${counts} · spent ${money(found.spent_minor)} · cap ${capWords(found.cap_minor)}`;
}

// "Good morning", "Good afternoon" or "Good evening", by the time in the settings' zone (Dubai by default).
export function greeting(at: Date, zone: string = DEFAULT_SETTINGS.time_zone): { hello: string; time: string } {
  const { time } = zoneWords(at, zone);
  const hour = Number(time.slice(0, 2));
  const hello = hour >= 5 && hour < 12 ? "Good morning." : hour >= 12 && hour < 17 ? "Good afternoon." : "Good evening.";
  return { hello, time: `${time} ${zoneLabel(usableZone(zone))}.` };
}

// One tile's key number: the first known number of a fresh card, real cards before sample ones.
export interface KeyFigure {
  value: string;
  label: string;
  // From a card fed by a connected source (shown with "live"), or a sample card (shown hatched).
  live: boolean;
}

function firstKnown(card: Card): Metric | undefined {
  if (card.freshness !== "fresh") return undefined;
  return card.metrics.find((m) => m.value.kind !== "unknown");
}

export function keyFigure(detail: ProjectDetail): KeyFigure | null {
  const ordered = [...detail.cards.filter((c) => !c.sample), ...detail.cards.filter((c) => c.sample)];
  for (const card of ordered) {
    const metric = firstKnown(card);
    if (metric !== undefined) {
      const label = metric.label === card.title ? metric.label : `${metric.label} · ${card.title}`;
      return { value: formatValue(metric.value), label, live: !card.sample };
    }
  }
  return null;
}

// Proposals still waiting for the Chairman's Windows Hello, newest first.
export function waitingProposals(found: readonly Proposal[]): Proposal[] {
  return found
    .filter((p) => p.status === "proposed")
    .sort((a, b) => Date.parse(b.created_at ?? "") - Date.parse(a.created_at ?? ""));
}

// The newest weekly minutes of a board, if the Board Secretary wrote some in the last 7 days.
export function weekMinutes(messages: readonly BoardMessage[], now: Date): BoardMessage | null {
  const weekAgo = now.getTime() - 7 * 24 * 60 * 60 * 1000;
  const minutes = messages
    .filter((m) => m.author === "secretary" && Date.parse(m.posted_at) >= weekAgo)
    .sort((a, b) => Date.parse(b.posted_at) - Date.parse(a.posted_at));
  return minutes[0] ?? null;
}

// The agent spend of every workspace this month, or null while any is unread or could not be read.
export function spendThisMonth(workspaces: readonly ProjectSummary[], agents: Seen<WorkspaceAgents>): string | null {
  let total = 0;
  for (const w of workspaces) {
    const found = agents[w.id];
    if (found === undefined || found === "failed") return null;
    total += found.spent_minor;
  }
  return money(total);
}

function count(n: number, one: string, many = `${one}s`): string {
  return `${String(n)} ${n === 1 ? one : many}`;
}

// The headline's bold first sentence: how many projects are all good, and how many need a look.
export function healthSentence(workspaces: readonly ProjectSummary[]): string {
  const total = workspaces.length;
  if (total === 0) return "No projects yet.";
  const good = workspaces.filter((w) => w.health === "ok").length;
  const look = workspaces.filter((w) => w.health === "warn" || w.health === "alert").length;
  const unknown = total - good - look;
  const parts = [
    good === total
      ? `All ${count(total, "project")} ${total === 1 ? "is" : "are"} all good`
      : `${String(good)} of ${count(total, "project")} ${good === 1 ? "is" : "are"} all good`,
  ];
  if (look > 0) parts.push(`${String(look)} ${look === 1 ? "needs" : "need"} a look`);
  if (unknown > 0) parts.push(`${String(unknown)} unknown`);
  return `${parts.join("; ")}.`;
}

// The headline's second sentence: what is waiting, by project, in plain words.
export function waitingSentence(
  workspaces: readonly ProjectSummary[],
  proposals: Seen<readonly Proposal[]>,
  requests: number,
): string {
  const parts: string[] = [];
  for (const w of workspaces) {
    const found = proposals[w.id];
    const waiting = found === undefined || found === "failed" ? 0 : waitingProposals(found).length;
    const bits: string[] = [];
    if (w.escalations > 0) bits.push(`${count(w.escalations, "thing")} escalated to you`);
    if (waiting > 0) bits.push(`${count(waiting, "proposal")} waiting for your approval`);
    if (bits.length > 0) parts.push(`${w.name} has ${bits.join(" and ")}`);
  }
  if (requests > 0) parts.push(`${count(requests, "Customize request")} ${requests === 1 ? "waits" : "wait"} for you`);
  if (parts.length === 0) return "Nothing is waiting for you.";
  return `${parts.join("; ")}.`;
}
