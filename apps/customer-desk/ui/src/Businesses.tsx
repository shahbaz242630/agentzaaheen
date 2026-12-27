// Home's businesses side by side: what each one is, its own team and what waits there. A card opens only that one.
import { ArrowRight, MessageCircleQuestion } from "lucide-react";

import type { ChainResults, EmailsWaiting, ProjectSummary, Proposal, WorkspaceAgents } from "../../../dashboard/src/api";
import { agentIcon } from "../../../dashboard/src/components/agentIcons";
import { HEALTH, HEALTH_STATUS } from "../../../dashboard/src/components/health";
import { actionCount, type Seen } from "../../../dashboard/src/components/homeData";
import { BUTTON, FOCUS_RING } from "../../../dashboard/src/components/ui/controlStyles";
import { StatusChip } from "../../../dashboard/src/components/ui/StatusChip";
import { askOnHome } from "./guideState";
import { LIVE } from "./guideSteps";

const ASK_ALL = "Which of my businesses needs me first, and why?";

interface Props {
  workspaces: readonly ProjectSummary[];
  agents: Seen<WorkspaceAgents>;
  proposals: Seen<readonly Proposal[]>;
  emails: Seen<EmailsWaiting>;
  chains: Seen<ChainResults>;
  onOpen: (slug: string) => void;
}

function waitsSay(n: number): string {
  if (n === 0) return "Nothing waits for you";
  return n === 1 ? "1 thing waits for you" : `${String(n)} things wait for you`;
}

export function Businesses({ workspaces, agents, proposals, emails, chains, onOpen }: Props) {
  return (
    <section aria-label="Your businesses" className="@container">
      <ul className="grid gap-3 @min-[30rem]:grid-cols-2 @min-[60rem]:grid-cols-4">
        {workspaces.map((one) => {
          const read = [agents, proposals, emails, chains].every((part) => part[one.id] !== undefined);
          const waits = actionCount([one], proposals, emails, 0, chains);
          const live = one.name === LIVE;
          return (
            <li key={one.id} className="flex">
              <button
                type="button"
                id={`business-${one.id}`}
                onClick={() => {
                  onOpen(one.id);
                }}
                className={`group flex w-full flex-col gap-3 rounded-[10px] border border-line p-3.5 text-left transition-colors hover:border-line-strong hover:bg-tile-hover ${FOCUS_RING}`}
              >
                <span className="block w-full">
                  <span className="flex items-center justify-between gap-2">
                    <span className="text-[14px] font-semibold text-ink">{one.name}</span>
                    <span className={`flex shrink-0 items-center gap-1.5 text-[12px] ${live ? "font-medium text-ok" : "text-muted"}`}>
                      {live ? "Yours" : "Sample"}
                      <ArrowRight className="size-3.5 text-muted transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
                    </span>
                  </span>
                  <span className="block text-[13px] text-muted">{one.summary}</span>
                </span>
                <Crew found={agents[one.id]} />
                <span className="mt-auto flex w-full flex-wrap items-center justify-between gap-x-3 gap-y-1 text-[13px]">
                  <span className={waits > 0 ? "font-medium text-ink" : "text-muted"}>{read ? waitsSay(waits) : "Reading…"}</span>
                  <StatusChip status={HEALTH_STATUS[one.health]} label={HEALTH[one.health].label} />
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      {workspaces.length > 1 && (
        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-[10px] bg-brand-soft px-3.5 py-2.5 text-[13px] text-body">
          <p className="min-w-0 flex-1 basis-56">Your agents really work for {LIVE}. The others are samples to look at. You can ask about all of them at once.</p>
          <button type="button" className={`${BUTTON} min-h-9`} onClick={() => void askOnHome(ASK_ALL)}>
            <MessageCircleQuestion className="size-4" aria-hidden="true" />
            Ask which needs me first
          </button>
        </div>
      )}
    </section>
  );
}

function Crew({ found }: { found: WorkspaceAgents | "failed" | undefined }) {
  if (found === undefined || found === "failed") {
    return <span className="text-[13px] text-muted">{found === undefined ? "Reading its team…" : "Its team could not be read"}</span>;
  }
  const agents = found.agents.filter((one) => one.enabled);
  return (
    <span className="block w-full text-[12.5px] leading-snug text-body">
      <span className="mb-1.5 flex flex-wrap gap-1" aria-hidden="true">
        {agents.map((one) => {
          const Icon = agentIcon(one.role_id);
          return (
            <span key={one.id} className="grid size-6 place-items-center rounded-full bg-brand-soft text-brand">
              <Icon className="size-3.5" strokeWidth={1.9} />
            </span>
          );
        })}
      </span>
      <span className="font-medium text-ink">Its team:</span> {agents.map((one) => one.title).join(", ")}
    </span>
  );
}
