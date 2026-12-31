import { FlaskConical, Info } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";

import { api, type Card, type EmailsWaiting, type ProjectDetail, type RegistryPage, type Tone } from "../api";
import { AgentsPanel } from "./AgentsPanel";
import { BoardPanel, useAsking } from "./BoardPanel";
import { BuiltWith, WatchChip } from "./BuiltWith";
import { CardView } from "./CardView";
import { EmailTab } from "./EmailTab";
import { HEALTH, HEALTH_STATUS } from "./health";
import { StatusChip } from "./ui/StatusChip";
import { RemoveButton } from "./RemoveProject";
import { FoldersPanel } from "./FoldersPanel";
import { LearnedPanel } from "./Lessons";
import { ProposalsTab, useWaiting, waitingTotal } from "./ProposalsTab";
import { Panel } from "./ui/Panel";
import { DailySummaryPanel, TodayChanges } from "./Summaries";

// One job per tab (UI clean-up, 11 Dec): open alerts sit on Overview; Email appears only in a workspace
// with a connected mailbox; the message board has its own tab instead of sitting under the agents.
// Proposals (12 Dec): everything waiting for the Chairman's yes or no, moved out of the Agents tab.
export const TABS = ["overview", "proposals", "summary", "stack", "agents", "email", "messages", "folders"] as const;
export type Tab = (typeof TABS)[number];

export const TAB_LABEL: Record<Tab, string> = {
  overview: "Overview",
  proposals: "Proposals",
  summary: "Daily summary",
  agents: "Agents",
  email: "Email",
  messages: "Messages",
  folders: "Folders",
  stack: "Tech stack",
};
const ALERT_TONES: readonly Tone[] = ["alert", "warn"];
const TONE_DOT: Record<Tone, string> = { ok: "bg-ok", info: "bg-info", warn: "bg-warn", alert: "bg-alert" };

interface Props {
  detail: ProjectDetail;
  // The Customize page's connectors, for the Sources tab; ``null`` while unknown, ``"failed"`` if it could not load.
  registry: RegistryPage | null | "failed";
  tab: Tab;
  onTab: (tab: Tab) => void;
  // The project was archived or deleted for good: back to the Board, with what happened.
  onRemoved: (message: string) => void;
  // A project just added: the Agents tab asks the scout straight away.
  askScout?: boolean;
  // The agent whose own page is open on the Agents tab (null: the grid), and choosing another.
  agent?: string | null | undefined;
  onAgent?: ((agentId: string | null) => void) | undefined;
  // Opens an agent's own page on the Agents tab (a task's note on the Messages tab, ADR-049).
  onOpenAgent?: ((agentId: string) => void) | undefined;
  // Opens Customize -> Customer names (the reply drafts' link on Proposals while the name check is off, G24).
  onSetUpNames?: (() => void) | undefined;
  // Opens Customize -> Connectors (Tech stack's Connect button).
  onConnect?: (() => void) | undefined;
  // Opens the Connect screen for one of this project's services (its setup's Connect buttons).
  onConnectService?: ((connector: string) => void) | undefined;
}

// One workspace (ADR-039): everything on this page belongs to it only.
export function WorkspaceView({
  detail,
  registry,
  tab,
  onTab,
  onRemoved,
  askScout = false,
  agent,
  onAgent,
  onOpenAgent,
  onSetUpNames,
  onConnect,
  onConnectService,
}: Props) {
  const { project } = detail;
  const ids = useId();
  const tabs = useRef<Partial<Record<Tab, HTMLButtonElement | null>>>({});
  const hasMailbox = useMailbox(project.id);
  const { waiting, setProposals, setDrafts, setChainResults, setLessons } = useWaiting(project.id);
  const waitingNow = waitingTotal(waiting);
  // Agents asking you something on the Messages tab (12 Dec): its own count, like Proposals.
  const { asking, setAsking } = useAsking(project.id);
  const askingNow = asking ?? 0;
  // The header's "waiting for you" (live test, 21 Dec): emails waiting for a person, everything on Proposals and
  // the agents' questions, as Home counts them; a read that failed or has not answered adds nothing.
  const emails = useEmailsWaiting(project.id);
  const waitingForYou = project.escalations + waitingNow + askingNow + (emails?.waiting ?? 0);
  // The Email tab only where a mailbox is connected (or while we cannot tell, so nothing is ever hidden by
  // an error); a page already on it keeps it.
  const shown = TABS.filter((t) => t !== "email" || hasMailbox !== false || tab === "email");

  // Arrow keys move between the tabs, Home and End jump to the first and last (the ARIA tabs pattern).
  function onKey(event: KeyboardEvent<HTMLDivElement>) {
    const at = shown.indexOf(tab);
    const next =
      event.key === "ArrowRight"
        ? shown[(at + 1) % shown.length]
        : event.key === "ArrowLeft"
          ? shown[(at - 1 + shown.length) % shown.length]
          : event.key === "Home"
            ? shown[0]
            : event.key === "End"
              ? shown[shown.length - 1]
              : null;
    if (next == null) return;
    event.preventDefault();
    onTab(next);
    tabs.current[next]?.focus();
  }

  return (
    <section aria-labelledby="workspace-title" className="flex flex-col">
      <header className="mb-4 flex flex-wrap items-end gap-4">
        <div className="min-w-0 flex-[1_1_20rem]">
          <h1 id="workspace-title" className="text-[26px] leading-tight font-semibold tracking-[-0.015em] text-ink">
            {project.name}
          </h1>
          <p className="mt-1 flex flex-wrap items-center gap-x-3.5 gap-y-1 text-[13px] text-muted">
            <StatusChip status={HEALTH_STATUS[project.health]} label={HEALTH[project.health].label} />
            <span>
              {project.summary}
              {" · "}
              {waitingLine(waitingForYou, emails?.severe ?? 0)}
            </span>
            <span className="text-faint">Everything on this page belongs to {project.name} only.</span>
          </p>
        </div>
        <span className="ml-auto">
          <RemoveButton slug={project.id} name={project.name} onRemoved={onRemoved} />
        </span>
      </header>

      <div
        role="tablist"
        aria-label={`${project.name} sections`}
        onKeyDown={onKey}
        className="mb-[18px] flex gap-0.5 overflow-x-auto shadow-[inset_0_-1px_0_var(--color-line)]"
      >
        {shown.map((t) => (
          <button
            key={t}
            ref={(button) => {
              tabs.current[t] = button;
            }}
            type="button"
            role="tab"
            id={`${ids}-${t}`}
            aria-selected={t === tab}
            aria-controls={`${ids}-panel`}
            tabIndex={t === tab ? 0 : -1}
            aria-label={
              t === "proposals" && waitingNow > 0
                ? `${TAB_LABEL[t]}, ${String(waitingNow)} waiting`
                : t === "messages" && askingNow > 0
                  ? `${TAB_LABEL[t]}, ${String(askingNow)} asking you`
                  : undefined
            }
            onClick={() => {
              onTab(t);
            }}
            className={[
              "min-h-11 shrink-0 border-b-2 px-3.5 text-[13.5px] whitespace-nowrap focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand",
              t === tab ? "border-brand text-ink" : "border-transparent text-muted hover:text-ink",
            ].join(" ")}
          >
            {TAB_LABEL[t]}
            {t === "proposals" && waitingNow > 0 && (
              <span aria-hidden="true" className="ml-1.5 font-mono text-xs font-semibold text-alert tabular">
                {waitingNow}
              </span>
            )}
            {t === "messages" && askingNow > 0 && (
              <span aria-hidden="true" className="ml-1.5 font-mono text-xs font-semibold text-alert tabular">
                {askingNow}
              </span>
            )}
          </button>
        ))}
      </div>

      <div role="tabpanel" id={`${ids}-panel`} aria-labelledby={`${ids}-${tab}`} tabIndex={0} className="focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand">
        {tab === "overview" && <Overview detail={detail} />}
        {/* Keyed by workspace, so another workspace never shows this one's summary while loading. */}
        {tab === "summary" && <DailySummaryPanel key={`summary-${project.id}`} slug={project.id} />}
        {tab === "proposals" && (
          <ProposalsTab
            slug={project.id}
            name={project.name}
            hasMailbox={hasMailbox}
            drafts={waiting.drafts}
            onProposals={setProposals}
            onDrafts={setDrafts}
            onChainResults={setChainResults}
            onLessons={setLessons}
            onSetUpNames={onSetUpNames}
          />
        )}
        {tab === "agents" && (
          <AgentsPanel
            key={`agents-${project.id}`}
            slug={project.id}
            name={project.name}
            askScout={askScout}
            agent={agent}
            onAgent={onAgent}
            onConnect={onConnectService}
          />
        )}
        {tab === "email" && (
          <EmailTab
            key={`email-${project.id}`}
            slug={project.id}
            name={project.name}
            drafts={waiting.drafts}
            onOpenProposals={() => {
              onTab("proposals");
            }}
          />
        )}
        {tab === "messages" && (
          <BoardPanel
            key={`board-${project.id}`}
            slug={project.id}
            name={project.name}
            onAsking={setAsking}
            onOpenTask={onOpenAgent}
          />
        )}
        {tab === "stack" && (
          <div className="flex flex-col gap-3">
            {/* Keyed by workspace, so another workspace never shows this one's profile while loading. */}
            <BuiltWith key={project.id} slug={project.id} registry={registry} onConnect={onConnect} />
            <Sources slug={project.id} registry={registry} />
          </div>
        )}
        {tab === "folders" && <FoldersPanel key={`folders-${project.id}`} slug={project.id} name={project.name} />}
      </div>
    </section>
  );
}

function Overview({ detail }: { detail: ProjectDetail }) {
  const { project, cards } = detail;
  const waiting = cards.filter((card) => !card.connected && !card.sample);
  const shownCards = cards.filter((card) => card.connected || card.sample);
  return (
    <div className="flex flex-col gap-3">
      <Alerts cards={cards} />
      {project.sample && (
        <p className="flex items-center gap-2 rounded-lg border border-dashed border-sample-line px-3.5 py-2.5 text-[13px] text-ink">
          <FlaskConical className="size-4 shrink-0 text-sample" aria-hidden="true" />
          {cards.every((card) => card.sample)
            ? "Sample data: these numbers are made up to show the layout. Real numbers come next."
            : "Cards marked Sample data use made-up numbers. The others are real."}
        </p>
      )}
      {shownCards.length > 0 && (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,17rem),1fr))] gap-3">
          {shownCards.map((card) => (
            <CardView key={card.id} card={card} />
          ))}
        </div>
      )}
      {/* Services offered but never connected: one line, not a card each (live test, 21 Dec). */}
      {waiting.length > 0 && (
        <p className="flex items-start gap-2 rounded-lg border border-line bg-panel px-3.5 py-2.5 text-[13px] text-body shadow-panel">
          <Info className="mt-0.5 size-3.5 shrink-0 text-info" strokeWidth={1.8} aria-hidden="true" />
          <span>
            Not connected yet: {waiting.map((card) => card.title).join(", ")}. Connect them on the Customize page to
            see their live numbers.
          </span>
        </p>
      )}
      {/* What the agents learned from the Not important marks (ADR-050): owners and admins only. */}
      <LearnedPanel key={`learned-${project.id}`} slug={project.id} />
      {/* What went down, came back and changed colour today (V1 review 5); keyed so another project's never shows. */}
      <TodayChanges key={`today-${project.id}`} slug={project.id} />
    </div>
  );
}

// Whether this workspace has a connected mailbox: ``null`` while unknown or if the list could not be read.
// The Email tab shows when the project has a mailbox, or still keeps emails (one disconnected, or a demo project).
function useMailbox(slug: string): boolean | null {
  const [has, setHas] = useState<{ slug: string; has: boolean | null }>({ slug, has: null });
  useEffect(() => {
    let live = true;
    api.connections().then(
      (page) => {
        const mine = page.projects.find((p) => p.slug === slug);
        if (mine?.services.some((s) => s.mailbox != null)) {
          if (live) setHas({ slug, has: true });
          return;
        }
        api.emailsRecent(slug).then(
          (recent) => {
            if (live) setHas({ slug, has: recent.total > 0 });
          },
          () => {
            if (live) setHas({ slug, has: false });
          },
        );
      },
      () => {
        if (live) setHas({ slug, has: null });
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  return has.slug === slug ? has.has : null;
}

// The header's count of what waits for a person, and how many of its emails are severe.
export function waitingLine(total: number, severe: number): string {
  if (total === 0) return "Nothing waiting for you";
  const what = `${String(total)} waiting for you`;
  return severe > 0 ? `${what} (${String(severe)} severe)` : what;
}

// How many emails of the last 7 days wait for a person here (Home's count); ``null`` while unknown or failed.
function useEmailsWaiting(slug: string): EmailsWaiting | null {
  const [seen, setSeen] = useState<{ slug: string; found: EmailsWaiting | null }>({ slug, found: null });
  useEffect(() => {
    let live = true;
    api.emailsWaiting(slug).then(
      (found) => {
        if (live) setSeen({ slug, found });
      },
      () => {
        if (live) setSeen({ slug, found: null });
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  return seen.slug === slug ? seen.found : null;
}

// Open alerts at the top of Overview; nothing at all while there are none.
function Alerts({ cards }: { cards: readonly Card[] }) {
  const open = cards.flatMap((card) =>
    card.entries.filter((e) => ALERT_TONES.includes(e.tone) && e.colours !== false).map((e) => ({ card: card.title, ...e })),
  );
  if (open.length === 0) return null;
  return (
    <Panel title="Open alerts" meta={String(open.length)} bodyClassName="">
      <ul className="flex flex-col divide-y divide-line">
        {open.map((alert, n) => (
          <li key={`${alert.card}-${String(n)}`} className="flex items-start gap-3 px-4 py-2.5">
            <span className={`mt-1.5 size-2.5 shrink-0 rounded-full ${TONE_DOT[alert.tone]}`} aria-hidden="true" />
            <span className="text-sm text-ink">
              <span className="font-medium">{alert.card}:</span> {alert.text}
            </span>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

// Every service Agent Zaaheen reads for this project, found in the code or not (its health checks too),
// each with how it stands right now.
function Sources({ slug, registry }: { slug: string; registry: RegistryPage | null | "failed" }) {
  let body: ReactNode;
  if (registry === "failed") {
    body = (
      <p role="alert" className="p-4 text-sm text-alert">
        Could not load the services.
      </p>
    );
  } else if (registry === null) {
    body = <p className="p-4 text-sm text-muted">Loading…</p>;
  } else {
    const used = registry.connectors.flatMap((c) =>
      c.uses.filter((u) => u.project_id === slug).map((u) => ({ id: c.id, name: c.name, status: u.status })),
    );
    body =
      used.length === 0 ? (
        <p className="p-4 text-sm text-muted">No services connected yet.</p>
      ) : (
        <ul className="divide-y divide-line">
          {used.map((source) => (
            <li key={source.id} className="flex items-center justify-between gap-3 px-4 py-2.5 text-[13.5px]">
              <span className="font-medium text-ink">{source.name}</span>
              <WatchChip watch={source.status} />
            </li>
          ))}
        </ul>
      );
  }
  return (
    <Panel title="What Agent Zaaheen reads for this project" bodyClassName="">
      {body}
    </Panel>
  );
}
