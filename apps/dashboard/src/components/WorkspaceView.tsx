import { FlaskConical } from "lucide-react";
import { type KeyboardEvent, useId, useRef } from "react";

import type { Card, ProjectDetail, RegistryPage, Tone, Use } from "../api";
import { AgentsPanel } from "./AgentsPanel";
import { BuiltWith } from "./BuiltWith";
import { CardView } from "./CardView";
import { HEALTH, HEALTH_STATUS } from "./health";
import { StatusChip } from "./ui/StatusChip";
import { RemoveButton } from "./RemoveProject";
import { FoldersPanel } from "./FoldersPanel";
import { DailySummaryPanel } from "./Summaries";

// Design A2's order (Overview, Agents, Folders), then the two tabs this dashboard keeps beside them.
export const TABS = ["overview", "agents", "folders", "alerts", "sources"] as const;
export type Tab = (typeof TABS)[number];

export const TAB_LABEL: Record<Tab, string> = {
  overview: "Overview",
  agents: "Agents",
  alerts: "Alerts",
  sources: "Sources",
  folders: "Folders",
};
const USE_WORDS: Record<Use, string> = { live: "connected", failed: "could not be read", needs_key: "needs a key" };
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
  // Opens Customize -> Customer names (the drafts page's link while the name check is off, G24).
  onSetUpNames?: (() => void) | undefined;
}

// One workspace (ADR-039): everything on this page belongs to it only.
export function WorkspaceView({ detail, registry, tab, onTab, onRemoved, askScout = false, onSetUpNames }: Props) {
  const { project } = detail;
  const ids = useId();
  const tabs = useRef<Partial<Record<Tab, HTMLButtonElement | null>>>({});

  // Arrow keys move between the tabs, Home and End jump to the first and last (the ARIA tabs pattern).
  function onKey(event: KeyboardEvent<HTMLDivElement>) {
    const at = TABS.indexOf(tab);
    const next =
      event.key === "ArrowRight"
        ? TABS[(at + 1) % TABS.length]
        : event.key === "ArrowLeft"
          ? TABS[(at - 1 + TABS.length) % TABS.length]
          : event.key === "Home"
            ? TABS[0]
            : event.key === "End"
              ? TABS[TABS.length - 1]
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
              {project.escalations === 0 ? "Nothing waiting for you" : `${String(project.escalations)} waiting for you`}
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
        {TABS.map((t) => (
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
            onClick={() => {
              onTab(t);
            }}
            className={[
              "min-h-11 shrink-0 border-b-2 px-3.5 text-[13.5px] whitespace-nowrap focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand",
              t === tab ? "border-brand text-ink" : "border-transparent text-muted hover:text-ink",
            ].join(" ")}
          >
            {TAB_LABEL[t]}
          </button>
        ))}
      </div>

      <div role="tabpanel" id={`${ids}-panel`} aria-labelledby={`${ids}-${tab}`} tabIndex={0} className="focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand">
        {tab === "overview" && <Overview detail={detail} registry={registry} />}
        {tab === "agents" && (
          <AgentsPanel slug={project.id} name={project.name} askScout={askScout} onSetUpNames={onSetUpNames} />
        )}
        {tab === "alerts" && <Alerts cards={detail.cards} />}
        {tab === "sources" && <Sources slug={project.id} registry={registry} />}
        {tab === "folders" && <FoldersPanel key={`folders-${project.id}`} slug={project.id} name={project.name} />}
      </div>
    </section>
  );
}

function Overview({ detail, registry }: { detail: ProjectDetail; registry: RegistryPage | null | "failed" }) {
  const { project, cards } = detail;
  return (
    <div className="flex flex-col gap-3">
      {project.sample && (
        <p className="flex items-center gap-2 rounded-lg border border-dashed border-sample-line px-3.5 py-2.5 text-[13px] text-ink">
          <FlaskConical className="size-4 shrink-0 text-sample" aria-hidden="true" />
          {cards.every((card) => card.sample)
            ? "Sample data: these numbers are made up to show the layout. Real numbers come next."
            : "Cards marked Sample data use made-up numbers. The others are real."}
        </p>
      )}
      <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,17rem),1fr))] gap-3">
        {cards.map((card) => (
          <CardView key={card.id} card={card} />
        ))}
      </div>
      {/* Keyed by workspace, so another workspace never shows this one's profile or summary while loading. */}
      <BuiltWith key={project.id} slug={project.id} registry={registry} />
      <DailySummaryPanel key={`summary-${project.id}`} slug={project.id} />
    </div>
  );
}

function Alerts({ cards }: { cards: readonly Card[] }) {
  const open = cards.flatMap((card) =>
    card.entries.filter((e) => ALERT_TONES.includes(e.tone)).map((e) => ({ card: card.title, ...e })),
  );
  if (open.length === 0) return <p className="text-sm text-muted">No open alerts.</p>;
  return (
    <ul className="flex flex-col divide-y divide-line rounded-2xl border border-line bg-panel">
      {open.map((alert, n) => (
        <li key={`${alert.card}-${String(n)}`} className="flex items-start gap-3 px-5 py-3">
          <span className={`mt-1.5 size-2.5 shrink-0 rounded-full ${TONE_DOT[alert.tone]}`} aria-hidden="true" />
          <span className="text-sm text-ink">
            <span className="font-medium">{alert.card}:</span> {alert.text}
          </span>
        </li>
      ))}
    </ul>
  );
}

function Sources({ slug, registry }: { slug: string; registry: RegistryPage | null | "failed" }) {
  if (registry === "failed") {
    return (
      <p role="alert" className="text-sm text-alert">
        Could not load the sources.
      </p>
    );
  }
  if (registry === null) return <p className="text-sm text-muted">Loading…</p>;
  const used = registry.connectors.flatMap((c) =>
    c.uses.filter((u) => u.project_id === slug).map((u) => ({ id: c.id, name: c.name, status: u.status })),
  );
  if (used.length === 0) return <p className="text-sm text-muted">No sources connected yet.</p>;
  return (
    <ul className="flex flex-col divide-y divide-line rounded-2xl border border-line bg-panel">
      {used.map((source) => (
        <li key={source.id} className="flex items-center justify-between gap-3 px-5 py-3 text-sm">
          <span className="font-medium text-ink">{source.name}</span>
          <span className={source.status === "live" ? "text-muted" : "text-alert"}>{USE_WORDS[source.status]}</span>
        </li>
      ))}
    </ul>
  );
}
