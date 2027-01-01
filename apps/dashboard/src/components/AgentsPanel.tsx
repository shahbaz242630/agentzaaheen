import { ArrowLeft, CalendarClock, ChevronRight, CircleCheck, Fingerprint, Plus, SquareX, TriangleAlert, X } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import {
  ApiError,
  api,
  type AgentOut,
  type AgentSchedulesOut,
  type AgentStatus,
  type Giving,
  type RoleChoice,
  type RoleUpdate,
  type ScoutReport,
  type SwitchChange,
  type ToolChoice,
  type WorkspaceAgents,
} from "../api";
import { capWords, centsFrom, money } from "../format";
import { notDone } from "../outerSignIn";
import { PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { AgentScheduleSection, agentScheduleWords } from "./AgentScheduleSection";
import { AgentTaskBox } from "./AgentTasks";
import { AgentIcon } from "./agentIcons";
import { ChainsSection } from "./ChainsSection";
import { EmailDraftGrant } from "./EmailDraftsPanel";
import { ScoutPanel } from "./ScoutPanel";
import { BTN, CHIP, FIELD, LABEL, OnOffSwitch, Sect } from "./ui/AgentsKit";

export { capWords, centsFrom, money };

type Load<T> = { state: "loading" } | { state: "ready"; data: T } | { state: "failed" };

const REASON: Record<string, string> = {
  "agents.read_only": "Agents need the database. Start the dashboard with --switches.",
  "agents.store_unavailable": "The database did not answer. Is it running?",
  "agents.already_given": "This workspace already has that agent.",
  "agents.unknown_role": "That role is not in the library any more.",
  "agents.unknown_agent": "That agent is not in this workspace.",
  "agents.not_allowed": "That is not allowed from here.",
  "agents.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "agents.role_current": "This agent already has the newest version of its role.",
  "agents.role_changed": "The role changed again since you opened this page. Reload it and look once more.",
  "agents.bad_cap": "A cap must be zero or more.",
  "registry.no_passkey": "Set up your passkey first (start the dashboard with --enrol-passkey).",
  "agent_tools.passkey_failed": "Windows Hello did not confirm it, so the tool was not given. Please try again.",
  "agent_tools.not_allowed": "Giving tools needs the database and your passkey.",
  "agent_tools.unknown_agent": "That agent is not in this workspace.",
  "agent_tools.unknown_server": "That MCP server is not there any more.",
  "agent_tools.not_approved": "That server is not approved with this tool list any more. Look at the MCP tab.",
  "agent_tools.unknown_tool": "That server does not list this tool.",
  "agent_tools.above_permission": "This tool acts, and this agent's role may only read or draft.",
  "agent_tools.full": "An agent can have at most 6 tools. Take one away first.",
  "agent_tools.name_clash": "This agent already has a tool with the same name.",
  "agent_tools.already_given": "This agent already has that tool.",
  "agent_tools.not_given": "This agent did not have that tool.",
};
const PROBLEM: Record<PasskeyProblem["reason"], string> = {
  unsupported: "This browser can't use Windows Hello here. Use Edge or Chrome.",
  wrong_address: "Open the dashboard at http://localhost to use Windows Hello.",
  cancelled: "Windows Hello was closed, so nothing changed.",
};

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code);
}

// The model an agent runs on, in words. local-gemma is our own model on our server, never a cloud one.
function modelWords(model: string): string {
  return model === "local-gemma" ? "Gemma (our server)" : model;
}

const PERMISSION: Record<RoleChoice["permission"], string> = {
  read: "read only",
  draft: "reads and drafts",
  act: "acts: only ever a proposal for you",
};

// How much of a cap is spent, for the small bar beside the figures (the figures say it in words).
function share(spent: number, cap: number | null): number {
  if (cap === null || cap === 0) return spent > 0 ? 100 : 0;
  return Math.min(100, Math.round((spent / cap) * 100));
}

interface Props {
  slug: string;
  name: string;
  // A project just added: the scout is asked straight away.
  askScout?: boolean;
  // The agent whose page is open (its id), or null for the grid. Left out: the panel keeps it itself.
  agent?: string | null | undefined;
  onAgent?: ((agentId: string | null) => void) | undefined;
  // Opens the Connect screen for one of this project's services.
  onConnect?: ((connector: string) => void) | undefined;
  // How often the grid looks again while an agent works (tests make it short).
  pollMs?: number;
}

const STATUS_POLL_MS = 10_000;

// The Agents tab (ADR-039; revamped 12 Dec): one slim line for the workspace's switch and cap, then a grid
// of slim cards, on agents first, then off ones, then a "+" card for each role not added yet. A card opens
// the agent's own page in the same place (task box, tasks, settings folded away); Back returns to the grid.
// Going riskier (on, a higher cap) asks Windows Hello to sign that exact change; going safer never does.
export function AgentsPanel({ slug, name, askScout = false, agent, onAgent, onConnect, pollMs = STATUS_POLL_MS }: Props) {
  const [loaded, setLoaded] = useState<Load<WorkspaceAgents>>({ state: "loading" });
  const [roles, setRoles] = useState<RoleChoice[]>([]);
  const [choices, setChoices] = useState<ToolChoice[]>([]);
  // When agents start by themselves (0077): null until read.
  const [schedules, setSchedules] = useState<AgentSchedulesOut | "failed" | null>(null);
  const [statuses, setStatuses] = useState<AgentStatus[]>([]);
  const [suggested, setSuggested] = useState<Map<string, string>>(new Map());
  const [problem, setProblem] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [own, setOwn] = useState<string | null>(null);
  // Whether the scout's part is open, once it was opened or closed here: a first approval must not close it.
  const [scoutOpen, setScoutOpen] = useState<boolean | null>(null);
  // The scout's newest advice (read by its panel below) marks the roles it suggests among the "+" cards.
  const onReport = useCallback((report: ScoutReport | null) => {
    const advised = (report?.roles ?? []).filter((r) => r.recommend);
    setSuggested(new Map(advised.map((r) => [r.role_id, r.reason])));
  }, []);
  const selected = agent !== undefined ? agent : own;
  const choose = onAgent ?? setOwn;

  useEffect(() => {
    let live = true;
    api.agents(slug).then(
      (data) => {
        if (live) setLoaded({ state: "ready", data });
      },
      () => {
        if (live) setLoaded({ state: "failed" });
      },
    );
    api.roles().then(
      (data) => {
        if (live) setRoles(data);
      },
      () => {
        if (live) setRoles([]);
      },
    );
    api.agentTools(slug).then(
      (data) => {
        if (live) setChoices(data);
      },
      () => {
        if (live) setChoices([]);
      },
    );
    api.agentSchedules(slug).then(
      (data) => {
        if (live) setSchedules(data);
      },
      () => {
        if (live) setSchedules("failed");
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  // Each agent's newest task (idle / working / finished), read again when the grid shows and while one works.
  const loadStatus = useCallback(async () => {
    try {
      setStatuses(await api.agentStatus(slug));
    } catch {
      setStatuses([]);
    }
  }, [slug]);
  // The grid shows when no agent is chosen, or the chosen one is not (or no longer) in this workspace.
  const onGrid =
    selected === null || (loaded.state === "ready" && !loaded.data.agents.some((a) => a.id === selected));
  useEffect(() => {
    if (!onGrid) return;
    let live = true;
    api.agentStatus(slug).then(
      (found) => {
        if (live) setStatuses(found);
      },
      () => {
        if (live) setStatuses([]);
      },
    );
    return () => {
      live = false;
    };
  }, [onGrid, slug]);
  const refreshStatus = useCallback(() => {
    void loadStatus();
  }, [loadStatus]);
  const working = statuses.some((s) => s.state === "queued" || s.state === "running");
  useEffect(() => {
    if (!onGrid || !working) return;
    const timer = window.setInterval(() => void loadStatus(), pollMs);
    return () => {
      window.clearInterval(timer);
    };
  }, [onGrid, working, loadStatus, pollMs]);

  async function act(change: () => Promise<WorkspaceAgents>) {
    setBusy(true);
    setProblem(null);
    try {
      setLoaded({ state: "ready", data: await change() });
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  const setWorkspace = (change: SwitchChange) =>
    act(() =>
      withPasskeyIfNeeded(
        () => api.setWorkspace(slug, change),
        () => api.workspaceOptions(slug, change),
        (credential) => api.setWorkspace(slug, change, credential),
      ),
    );
  const setAgent = (one: AgentOut, change: SwitchChange) =>
    act(() =>
      withPasskeyIfNeeded(
        () => api.setAgent(slug, one.id, change),
        () => api.agentOptions(slug, one.id, change),
        (credential) => api.setAgent(slug, one.id, change, credential),
      ),
    );

  const updateRole = (one: AgentOut, version: string) =>
    act(() =>
      withPasskeyIfNeeded(
        () => api.updateAgentRole(slug, one.id, version),
        () => api.agentRoleOptions(slug, one.id, version),
        (credential) => api.updateAgentRole(slug, one.id, version, credential),
      ),
    );

  const giveTool = (one: AgentOut, giving: Giving) =>
    act(() =>
      withPasskeyIfNeeded(
        () => api.giveTool(slug, one.id, giving),
        () => api.toolOptions(slug, one.id, giving),
        (credential) => api.giveTool(slug, one.id, giving, credential),
      ),
    );

  // The whole project was set up with one approval: read what it changed here.
  function approved() {
    setScoutOpen(true);
    setNotice(`${name} is set up. Agents with a schedule start by themselves at their times.`);
    api.agents(slug).then(
      (data) => {
        setLoaded({ state: "ready", data });
      },
      () => {
        setLoaded({ state: "failed" });
      },
    );
    api.agentSchedules(slug).then(setSchedules, () => {
      setSchedules("failed");
    });
  }

  if (loaded.state === "loading") return <p className="text-sm text-muted">Loading…</p>;
  if (loaded.state === "failed") {
    return (
      <p role="alert" className="flex items-center gap-2 text-sm text-alert">
        <SquareX className="size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
        Could not load the agents.
      </p>
    );
  }
  const data = loaded.data;
  if (!data.switches) {
    return (
      <div className="rounded-lg border border-dashed border-line-strong bg-panel p-5">
        <h2 className="text-[15px] font-semibold text-ink">No agents yet</h2>
        <p className="mt-1 text-[13px] text-muted">{REASON["agents.read_only"]}</p>
      </div>
    );
  }
  const given = new Set(data.agents.map((a) => a.role_id));
  const roleOf = new Map(roles.map((r) => [r.id, r]));
  const statusOf = new Map(statuses.map((s) => [s.agent_id, s]));
  const startsOf = new Map(
    schedules === null || schedules === "failed"
      ? []
      : schedules.schedules.filter((s) => s.on).map((s) => [s.agent_id, agentScheduleWords(s)]),
  );
  const open = selected === null ? undefined : data.agents.find((a) => a.id === selected);

  const alert = problem !== null && (
    <p role="alert" className="flex gap-2 rounded-lg border border-alert-line bg-alert-soft px-4 py-2.5 text-[13px] text-ink">
      <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
      {problem}
    </p>
  );

  if (open !== undefined) {
    return (
      <div className="@container flex flex-col gap-3">
        {alert}
        <AgentPage
          slug={slug}
          agent={open}
          role={roleOf.get(open.role_id)}
          choices={choices}
          schedules={schedules}
          onSchedules={setSchedules}
          busy={busy}
          onBack={() => {
            choose(null);
          }}
          onSwitch={(change) => void setAgent(open, change)}
          onUpdateRole={(version) => void updateRole(open, version)}
          onGive={(giving) => void giveTool(open, giving)}
          onTake={(tool) => void act(() => api.takeTool(slug, open.id, tool))}
        />
      </div>
    );
  }

  const scoutShown = scoutOpen ?? (askScout || data.agents.length === 0);
  // On agents first, then off ones; then a "+" for each role not added yet, the scout's suggestions first.
  const agents = [...data.agents].sort((a, b) => Number(b.enabled) - Number(a.enabled));
  const free = roles
    .filter((r) => !given.has(r.id))
    .sort((a, b) => Number(suggested.has(b.id)) - Number(suggested.has(a.id)));

  return (
    <div className="@container flex flex-col gap-3">
      {alert}
      {notice !== null && (
        <p role="status" className="flex gap-2 rounded-md border border-ok-line bg-ok-soft px-3 py-2.5 text-[13px] text-ink">
          <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" strokeWidth={1.8} aria-hidden="true" />
          {notice}
        </p>
      )}
      {/* A project's first step, so it comes first: the scout reads its code and says which agents fit. */}
      {/* Closed at first when there are agents. Its picks are marked on the + cards. */}
      <details
        open={scoutShown}
        onToggle={(event) => {
          // A browser also says this when the part is first shown open: only what the person changed counts.
          const { open: isOpen } = event.currentTarget;
          if (event.target === event.currentTarget && isOpen !== scoutShown) setScoutOpen(isOpen);
        }}
        className="group rounded-lg border border-line bg-panel shadow-panel"
      >
        <summary className="flex min-h-11 cursor-pointer items-center gap-2 px-4 text-[13.5px] font-medium text-ink focus-visible:outline-2 focus-visible:outline-brand">
          <ChevronRight className="size-4 shrink-0 text-muted transition-transform group-open:rotate-90" aria-hidden="true" />
          Set up {name} with the scout
        </summary>
        <div className="border-t border-line p-3">
          <ScoutPanel
            key={slug}
            slug={slug}
            name={name}
            roles={roles}
            given={given}
            busy={busy}
            capMinor={data.cap_minor}
            onApproved={approved}
            onConnect={onConnect}
            askNow={askScout}
            onReport={onReport}
          />
        </div>
      </details>
      <WorkspaceLine name={name} data={data} busy={busy} onChange={(change) => void setWorkspace(change)} />

      <section aria-labelledby="agent-list">
        <h2 id="agent-list" className="sr-only">
          Agents
        </h2>
        {data.agents.length === 0 && (
          <p className="mb-3 text-[13px] text-muted">
            No agents yet. Ask the scout above, or press + on a role to add it; nothing runs until you switch it on and give it a cap.
          </p>
        )}
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,15.5rem),1fr))] gap-3">
          {agents.map((one) => (
            <li key={one.id} className="flex">
              <AgentCard
                agent={one}
                role={roleOf.get(one.role_id)}
                status={statusOf.get(one.id)}
                starts={startsOf.get(one.id)}
                busy={busy}
                onOpen={() => {
                  choose(one.id);
                }}
                onSwitch={(change) => void setAgent(one, change)}
              />
            </li>
          ))}
          {free.map((role) => (
            <li key={role.id} className="flex">
              <AddCard
                role={role}
                why={suggested.get(role.id)}
                disabled={busy}
                onAdd={() => void act(() => api.giveAgent(slug, role.id))}
              />
            </li>
          ))}
        </ul>
      </section>

      {/* Agent chains (ADR-049): agents that work one after another; hidden when the server has no chains. */}
      {/* Each chain poll (while a chain runs) reads the cards' small status again too: a chain's steps are tasks. */}
      <ChainsSection key={slug} slug={slug} agents={data.agents} pollMs={pollMs} onRefresh={refreshStatus} />
    </div>
  );
}

// The workspace's switch and monthly cap on one slim line; the cap field opens only when asked for.
function WorkspaceLine({
  name,
  data,
  busy,
  onChange,
}: {
  name: string;
  data: WorkspaceAgents;
  busy: boolean;
  onChange: (change: SwitchChange) => void;
}) {
  const [editing, setEditing] = useState(false);
  return (
    <section
      aria-labelledby="workspace-switch"
      className="flex flex-wrap items-center gap-x-[18px] gap-y-2 rounded-lg border border-line bg-panel px-4 py-2 shadow-panel"
    >
      <h2 id="workspace-switch" className="sr-only">
        {name}'s agents are {data.enabled ? "on" : "paused"}
      </h2>
      <OnOffSwitch
        on={data.enabled}
        label="Agents in this workspace"
        text="Agents in this workspace"
        words={["On", "Paused"]}
        disabled={busy}
        onToggle={() => {
          onChange({ enabled: !data.enabled, cap_minor: data.cap_minor });
        }}
      />
      <span className="flex flex-wrap items-center gap-2.5 text-[13px] text-body">
        <span>
          Monthly cap <span className="figure text-ink">{capWords(data.cap_minor)}</span>
        </span>
        <span aria-hidden="true" className="h-1.5 w-[90px] overflow-hidden rounded-[3px] border border-line bg-well">
          <span
            className="block h-full rounded-[3px] bg-brand"
            style={{ width: `${String(share(data.spent_minor, data.cap_minor))}%` }}
          />
        </span>
        <span>
          spent <span className="figure text-ink">{money(data.spent_minor)}</span> this month
        </span>
        {data.cap_minor === null && <span className="text-muted">· nothing can spend until you set a cap</span>}
      </span>
      <button
        type="button"
        className={`${BTN} sm:ml-auto`}
        aria-expanded={editing}
        onClick={() => {
          setEditing((was) => !was);
        }}
      >
        {editing ? "Close" : "Change cap"}
      </button>
      {editing && (
        <CapField
          label={`Monthly cap for ${name} (USD)`}
          cap={data.cap_minor}
          disabled={busy}
          onSave={(cap) => {
            onChange({ enabled: data.enabled, cap_minor: cap });
          }}
          className="basis-full pb-1"
        />
      )}
    </section>
  );
}

type Shown = { words: string; tone: "idle" | "working" | "finished" | "failed" };

// The card's small status from the agent's newest task: working while one waits or runs; finished (or could
// not finish) until its result is read; idle otherwise.
function shownStatus(status: AgentStatus | undefined): Shown {
  if (status === undefined) return { words: "Idle", tone: "idle" };
  if (status.state === "queued" || status.state === "running") return { words: "Working", tone: "working" };
  if (status.seen) return { words: "Idle", tone: "idle" };
  return status.state === "finished"
    ? { words: "Finished", tone: "finished" }
    : { words: "Could not finish", tone: "failed" };
}

const TONE: Record<Shown["tone"], string> = {
  idle: "bg-faint",
  working: "bg-brand motion-safe:animate-pulse",
  finished: "bg-ok",
  failed: "bg-alert",
};

interface CardProps {
  agent: AgentOut;
  role: RoleChoice | undefined;
  status: AgentStatus | undefined;
  // When it starts by itself, e.g. "Every day at 20:00"; undefined: only when asked.
  starts: string | undefined;
  busy: boolean;
  onOpen: () => void;
  onSwitch: (change: SwitchChange) => void;
}

// One agent as a slim card: its name opens its page (the whole card is the target), its switch stays apart.
function AgentCard({ agent, role, status, starts, busy, onOpen, onSwitch }: CardProps) {
  const shown = shownStatus(status);
  return (
    <article className="relative flex w-full flex-col gap-2 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel hover:border-line-strong">
      <div className="flex items-center gap-2.5">
        <AgentIcon roleId={agent.role_id} />
        <h3 className="min-w-0 flex-1 text-[14.5px] font-semibold tracking-[-0.015em] text-ink">
          <button
            type="button"
            onClick={onOpen}
            className="text-left after:absolute after:inset-0 after:rounded-lg focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-brand"
          >
            {agent.title}
          </button>
        </h3>
      </div>
      <p className="line-clamp-2 text-[12.5px] text-muted">{role?.mission ?? "Its role is not in the library any more."}</p>
      {starts !== undefined && (
        <p className="flex items-center gap-1.5 text-[12px] text-body">
          <CalendarClock className="size-3.5 shrink-0 text-muted" strokeWidth={1.8} aria-hidden="true" />
          {starts}
        </p>
      )}
      <div className="mt-auto flex items-center gap-2 pt-1">
        <span className="inline-flex items-center gap-1.5 text-[12px] text-body">
          <span aria-hidden="true" className={`size-2 rounded-full ${TONE[shown.tone]}`} />
          {shown.words}
        </span>
        <OnOffSwitch
          on={agent.enabled}
          label={`${agent.title} agent`}
          disabled={busy}
          onToggle={() => {
            onSwitch({ enabled: !agent.enabled, cap_minor: agent.cap_minor });
          }}
          className="relative z-10 ml-auto"
        />
      </div>
    </article>
  );
}

// A role not added yet: one press adds it, switched off with no cap (nothing runs or spends until you say).
function AddCard({ role, why, disabled, onAdd }: { role: RoleChoice; why: string | undefined; disabled: boolean; onAdd: () => void }) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onAdd}
      aria-label={`Add the ${role.title} agent`}
      className={[
        "flex w-full flex-col items-start gap-1.5 rounded-lg border border-dashed border-line-strong px-4 py-3.5 text-left",
        "hover:border-brand disabled:cursor-not-allowed disabled:opacity-45",
        "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand",
      ].join(" ")}
    >
      <span className="flex w-full items-center gap-2.5">
        <span aria-hidden="true" className="grid size-[30px] shrink-0 place-items-center rounded-[7px] border border-dashed border-line-strong text-muted">
          <Plus className="size-4" strokeWidth={1.8} />
        </span>
        <span className="min-w-0 flex-1 text-[14px] font-medium text-body">{role.title}</span>
      </span>
      <span className="line-clamp-2 text-[12.5px] text-muted">{why ?? role.mission}</span>
      {why !== undefined && <span className="text-[11.5px] font-medium text-brand">Suggested by the scout</span>}
    </button>
  );
}

interface PageProps {
  slug: string;
  agent: AgentOut;
  role: RoleChoice | undefined;
  choices: ToolChoice[];
  schedules: AgentSchedulesOut | "failed" | null;
  onSchedules: (schedules: AgentSchedulesOut) => void;
  busy: boolean;
  onBack: () => void;
  onSwitch: (change: SwitchChange) => void;
  onUpdateRole: (version: string) => void;
  onGive: (giving: Giving) => void;
  onTake: (tool: { server_id: string; tool: string }) => void;
}

// The agent's own page, in place of the grid: who it is and its switch, its schedule, the task box, its tasks, and its
// settings folded away (model, tools, email permission, monthly cap).
function AgentPage({ slug, agent, role, choices, schedules, onSchedules, busy, onBack, onSwitch, onUpdateRole, onGive, onTake }: PageProps) {
  const update = agent.role_update ?? null;
  // What this agent has now: until it takes the newer copy, that is its old job card's list.
  const adds = new Set(update?.adds);
  const tools = role === undefined ? [] : [...role.tools.filter((t) => !adds.has(t)), ...(update?.drops ?? [])];
  const may = update?.permission_before ?? role?.permission;
  const heading = useId();
  const back = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    back.current?.focus();
  }, [agent.id]);
  return (
    <article aria-labelledby={heading} className="flex flex-col gap-3">
      <div>
        <button ref={back} type="button" className={BTN} onClick={onBack}>
          <ArrowLeft className="size-4" strokeWidth={1.8} aria-hidden="true" />
          All agents
        </button>
      </div>
      <header className="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel">
        <AgentIcon roleId={agent.role_id} large />
        <div className="min-w-0 flex-[1_1_16rem]">
          <h2 id={heading} className="text-[17px] font-semibold tracking-[-0.015em] text-ink">
            {agent.title}
          </h2>
          {role !== undefined && <p className="text-[13px] text-muted">{role.mission}</p>}
          {agent.model_warning && <p className="text-[12.5px] text-warn">{agent.model_warning}</p>}
        </div>
        <OnOffSwitch
          on={agent.enabled}
          label={`${agent.title} agent`}
          disabled={busy}
          onToggle={() => {
            onSwitch({ enabled: !agent.enabled, cap_minor: agent.cap_minor });
          }}
          className="ml-auto"
        />
      </header>

      {update !== null && <RoleUpdateCard title={agent.title} update={update} busy={busy} onUpdate={onUpdateRole} />}

      {schedules !== null && <AgentScheduleSection slug={slug} agent={agent} schedules={schedules} onSaved={onSchedules} />}

      <AgentTaskBox slug={slug} agent={agent} />

      <details className="group rounded-lg border border-line bg-panel shadow-panel">
        <summary className="flex min-h-11 cursor-pointer items-center gap-2 px-4 text-[13.5px] font-medium text-ink focus-visible:outline-2 focus-visible:outline-brand">
          <ChevronRight className="size-4 shrink-0 text-muted transition-transform group-open:rotate-90" aria-hidden="true" />
          Settings
          <span className="ml-1 text-[12.5px] font-normal text-muted">
            {modelWords(agent.model)} · cap {capWords(agent.cap_minor)} · spent {money(agent.spent_minor)} this month
          </span>
        </summary>
        <div className="border-t border-line">
          <Sect>
            <span className={`${LABEL} mb-1`}>Model</span>
            <p className="text-[13px] text-ink">{modelWords(agent.model)}</p>
          </Sect>
          {may !== undefined && (
            <Sect>
              <span className={`${LABEL} mb-1.5`}>Tools it may use ({PERMISSION[may]})</span>
              {tools.length === 0 ? (
                <p className="text-[13px] text-muted">None: its job card names no tools.</p>
              ) : (
                <ul aria-label={`Tools ${agent.title} may use`} className="flex flex-wrap gap-1.5">
                  {tools.map((tool) => (
                    <li key={tool} className={CHIP}>
                      {tool}
                    </li>
                  ))}
                </ul>
              )}
              {tools.includes("email.draft") && <EmailDraftGrant slug={slug} agentId={agent.id} title={agent.title} />}
            </Sect>
          )}
          <AgentTools agent={agent} choices={choices} disabled={busy} onGive={onGive} onTake={onTake} />
          <Sect>
            <CapField
              label={`Monthly cap for ${agent.title} (USD)`}
              cap={agent.cap_minor}
              disabled={busy}
              onSave={(cap) => {
                onSwitch({ enabled: agent.enabled, cap_minor: cap });
              }}
            />
          </Sect>
        </div>
      </details>
    </article>
  );
}

// A newer copy of its role: what changes, said before the person signs. It keeps its switch, cap and tasks.
function RoleUpdateCard({ title, update, busy, onUpdate }: { title: string; update: RoleUpdate; busy: boolean; onUpdate: (version: string) => void }) {
  const changes = [
    update.adds.length > 0 ? `Adds: ${update.adds.join(", ")}.` : "",
    update.drops.length > 0 ? `Removes: ${update.drops.join(", ")}.` : "",
    update.permission === update.permission_before
      ? ""
      : `Permission changes from ${PERMISSION[update.permission_before]} to ${PERMISSION[update.permission]}.`,
  ].filter(Boolean);
  return (
    <section
      aria-label="Role update"
      className="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-panel px-4 py-3 shadow-panel"
    >
      <div className="min-w-0 flex-[1_1_16rem] text-[13px]">
        <p className="font-medium text-ink">A newer version of this role is ready</p>
        <p className="text-muted [overflow-wrap:anywhere]">
          {changes.length > 0 ? changes.join(" ") : "Its instructions changed; its tools stay the same."} Until then,{" "}
          {title} works with the version it has.
        </p>
      </div>
      <button
        type="button"
        className={BTN}
        disabled={busy}
        onClick={() => {
          onUpdate(update.version);
        }}
      >
        Update role
      </button>
    </section>
  );
}

interface CapProps {
  label: string;
  cap: number | null;
  disabled: boolean;
  onSave: (cap: number | null) => void;
  className?: string;
}

function CapField({ label, cap, disabled, onSave, className = "" }: CapProps) {
  const id = useId();
  const [text, setText] = useState(cap === null ? "" : (cap / 100).toFixed(2));
  const parsed = centsFrom(text);
  return (
    <form
      className={className}
      onSubmit={(event) => {
        event.preventDefault();
        if (parsed !== "bad") onSave(parsed);
      }}
    >
      <label htmlFor={id} className={`${LABEL} mb-1.5`}>
        {label}
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <input
          id={id}
          inputMode="decimal"
          value={text}
          placeholder="not set"
          aria-invalid={parsed === "bad"}
          onChange={(event) => {
            setText(event.target.value);
          }}
          className={`${FIELD} figure block min-h-9 w-28`}
        />
        <button type="submit" className={BTN} disabled={disabled || parsed === "bad" || parsed === cap}>
          Save cap
        </button>
      </div>
    </form>
  );
}

const MAX_TOOLS = 6;

interface ToolsProps {
  agent: AgentOut;
  choices: ToolChoice[];
  disabled: boolean;
  onGive: (giving: Giving) => void;
  onTake: (tool: { server_id: string; tool: string }) => void;
}

const key = (serverId: string, tool: string) => `${serverId}\n${tool}`;

// Custom MCP tools (F20 slice 3b-1b): the ones given to this agent, and giving one more with Windows Hello.
// Names and descriptions are the server's own words, shown as plain text.
function AgentTools({ agent, choices, disabled, onGive, onTake }: ToolsProps) {
  const id = useId();
  const [chosen, setChosen] = useState("");
  const live = new Set(agent.tools.filter((t) => t.live).map((t) => key(t.server_id, t.tool)));
  const open = choices.filter((c) => !live.has(key(c.server_id, c.tool)));
  const picked = open.find((c) => key(c.server_id, c.tool) === chosen);
  if (agent.tools.length === 0 && choices.length === 0) return null;
  return (
    <Sect className="flex flex-col gap-2.5">
      <p className={LABEL}>
        Custom tools ({String(agent.tools.length)} of {String(MAX_TOOLS)})
      </p>
      {agent.tools.length > 0 && (
        <ul className="flex flex-col gap-2">
          {agent.tools.map((tool) => (
            <li key={key(tool.server_id, tool.tool)} className="flex flex-wrap items-center gap-2 text-[13px]">
              <span className={CHIP}>
                {tool.server ?? "a removed server"} · {tool.tool}
              </span>
              <span className="text-muted">
                {tool.level === "read" ? "only reads" : "acts: only ever a proposal for you"}
              </span>
              {!tool.live && (
                <span className="inline-flex items-center gap-1 text-alert">
                  <TriangleAlert className="size-3.5 shrink-0" strokeWidth={1.8} aria-hidden="true" />
                  No longer counts: its server changed. Give it again to use it.
                </span>
              )}
              <button
                type="button"
                className={`${BTN} ml-auto`}
                disabled={disabled}
                aria-label={`Take ${tool.tool} away from ${agent.title}`}
                onClick={() => {
                  onTake({ server_id: tool.server_id, tool: tool.tool });
                }}
              >
                <X className="size-4" aria-hidden="true" />
                Take away
              </button>
            </li>
          ))}
        </ul>
      )}
      {open.length > 0 && (
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (picked !== undefined) {
              onGive({ server_id: picked.server_id, tool: picked.tool, fingerprint: picked.fingerprint });
            }
          }}
        >
          <label htmlFor={id} className={`${LABEL} min-w-0 flex-1`}>
            Give {agent.title} a tool from an approved MCP server
            <select
              id={id}
              value={chosen}
              onChange={(event) => {
                setChosen(event.target.value);
              }}
              className={`${FIELD} mt-1.5 block w-full`}
            >
              <option value="">Choose a tool…</option>
              {open.map((choice) => (
                <option key={key(choice.server_id, choice.tool)} value={key(choice.server_id, choice.tool)}>
                  {choice.server}: {choice.tool} ({choice.level === "read" ? "only reads" : "acts"})
                </option>
              ))}
            </select>
          </label>
          <button type="submit" className={BTN} disabled={disabled || picked === undefined}>
            <Fingerprint className="size-4" aria-hidden="true" />
            Give with Windows Hello
          </button>
          {picked !== undefined && (
            <p className="basis-full text-[12.5px] text-muted">
              The server says (not checked): {picked.description || "nothing"}
            </p>
          )}
        </form>
      )}
    </Sect>
  );
}

// The tools a role's job card names (F15): an agent given this role can use these and no others.
export function RoleTools({ role }: { role: RoleChoice | undefined }) {
  if (role === undefined) return null;
  return (
    <p className="text-[13px] text-muted">
      {role.tools.length === 0
        ? "Tools: none (its job card names no tools)."
        : `Tools it may use: ${role.tools.join(", ")}. Only these, and only those built so far.`}
    </p>
  );
}
