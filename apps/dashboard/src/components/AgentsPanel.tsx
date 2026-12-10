import { Bot, Fingerprint, Plus, SquareX, TriangleAlert, X } from "lucide-react";
import { useEffect, useId, useState } from "react";

import {
  ApiError,
  api,
  type AgentOut,
  type Giving,
  type RoleChoice,
  type SwitchChange,
  type ToolChoice,
  type WorkspaceAgents,
} from "../api";
import { capWords, centsFrom, money } from "../format";
import { PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { AgentAsk } from "./AgentAsk";
import { BoardPanel } from "./BoardPanel";
import { EmailDraftGrant, EmailDraftsPanel } from "./EmailDraftsPanel";
import { EmailRetriagePanel } from "./EmailRetriagePanel";
import { EmailSettingsPanel } from "./EmailSettingsPanel";
import { ProposalsPanel } from "./ProposalsPanel";
import { ScoutPanel } from "./ScoutPanel";
import { BTN, BTN_PRIMARY, CHIP, FIELD, LABEL, OnOffSwitch, Sect } from "./ui/AgentsKit";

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
  return (code && REASON[code]) ?? "That did not work. Please try again.";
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
  // Opens Customize -> Customer names (the drafts page links there while the name check is off, G24).
  onSetUpNames?: (() => void) | undefined;
}

// The Agents tab (ADR-039): this workspace's agents, its switch and its monthly cap.
// Going riskier (on, a higher cap) asks Windows Hello to sign that exact change; going safer never does.
export function AgentsPanel({ slug, name, askScout = false, onSetUpNames }: Props) {
  const [loaded, setLoaded] = useState<Load<WorkspaceAgents>>({ state: "loading" });
  const [roles, setRoles] = useState<RoleChoice[]>([]);
  const [choices, setChoices] = useState<ToolChoice[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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
    return () => {
      live = false;
    };
  }, [slug]);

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
  const setAgent = (agent: AgentOut, change: SwitchChange) =>
    act(() =>
      withPasskeyIfNeeded(
        () => api.setAgent(slug, agent.id, change),
        () => api.agentOptions(slug, agent.id, change),
        (credential) => api.setAgent(slug, agent.id, change, credential),
      ),
    );

  const giveTool = (agent: AgentOut, giving: Giving) =>
    act(() =>
      withPasskeyIfNeeded(
        () => api.giveTool(slug, agent.id, giving),
        () => api.toolOptions(slug, agent.id, giving),
        (credential) => api.giveTool(slug, agent.id, giving, credential),
      ),
    );

  // The scout's Create: each ticked agent is made switched off with no spending (one at a time, so a
  // failure half way says how many were made), then the workspace cap if one was typed (Windows Hello).
  async function create(roleIds: string[], cap: number | null): Promise<number> {
    setBusy(true);
    setProblem(null);
    let made = 0;
    try {
      let data: WorkspaceAgents | null = null;
      for (const roleId of roleIds) {
        data = await api.giveAgent(slug, roleId);
        made += 1;
        setLoaded({ state: "ready", data });
      }
      if (data !== null && cap !== null && cap !== data.cap_minor) {
        const change = { enabled: data.enabled, cap_minor: cap };
        setLoaded({
          state: "ready",
          data: await withPasskeyIfNeeded(
            () => api.setWorkspace(slug, change),
            () => api.workspaceOptions(slug, change),
            (credential) => api.setWorkspace(slug, change, credential),
          ),
        });
      }
    } catch (failure) {
      const part =
        made === roleIds.length
          ? `All ${String(made)} agents were made, but the cap was not set. `
          : `${String(made)} of ${String(roleIds.length)} agents were made. `;
      setProblem(part + said(failure));
    } finally {
      setBusy(false);
    }
    return made;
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
  const free = roles.filter((r) => !given.has(r.id));
  const roleOf = new Map(roles.map((r) => [r.id, r]));

  return (
    <div className="@container flex flex-col gap-3">
      {problem !== null && (
        <p role="alert" className="flex gap-2 rounded-lg border border-alert-line bg-alert-soft px-4 py-2.5 text-[13px] text-ink">
          <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
          {problem}
        </p>
      )}

      <section
        aria-labelledby="workspace-switch"
        className="flex flex-wrap items-center gap-x-[18px] gap-y-3 rounded-lg border border-line bg-panel px-4 py-3 shadow-panel"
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
          onToggle={() => void setWorkspace({ enabled: !data.enabled, cap_minor: data.cap_minor })}
        />
        <div className="flex flex-wrap items-center gap-2.5 text-[13px] text-body">
          <span>
            Monthly cap <span className="figure text-ink">{capWords(data.cap_minor)}</span>
          </span>
          <span aria-hidden="true" className="h-1.5 w-[120px] overflow-hidden rounded-[3px] border border-line bg-well">
            <span
              className="block h-full rounded-[3px] bg-brand"
              style={{ width: `${String(share(data.spent_minor, data.cap_minor))}%` }}
            />
          </span>
          <span>
            spent <span className="figure text-ink">{money(data.spent_minor)}</span> this month
          </span>
        </div>
        <CapField
          label={`Monthly cap for ${name} (USD)`}
          cap={data.cap_minor}
          disabled={busy}
          onSave={(cap) => void setWorkspace({ enabled: data.enabled, cap_minor: cap })}
          className="sm:ml-auto"
        />
        {data.cap_minor === null && (
          <p className="basis-full text-[12.5px] text-muted">Nothing can spend until you set a cap.</p>
        )}
      </section>

      <ScoutPanel
        key={slug}
        slug={slug}
        name={name}
        roles={roles}
        given={given}
        busy={busy}
        onCreate={create}
        askNow={askScout}
      />

      <div className="grid items-start gap-3 @4xl:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
        <section aria-labelledby="agent-list" className="grid gap-3">
          <h2 id="agent-list" className="sr-only">
            Agents
          </h2>
          {data.agents.length === 0 ? (
            <p className="rounded-lg border border-dashed border-line-strong bg-panel px-4 py-3.5 text-[13px] text-muted">
              No agents yet. Nothing runs until you add one, switch it on and give it a cap.
            </p>
          ) : (
            <ul className="grid gap-3">
              {data.agents.map((agent) => (
                <li key={agent.id}>
                  <AgentCard
                    slug={slug}
                    agent={agent}
                    role={roleOf.get(agent.role_id)}
                    choices={choices}
                    busy={busy}
                    onSwitch={(change) => void setAgent(agent, change)}
                    onGive={(giving) => void giveTool(agent, giving)}
                    onTake={(tool) => void act(() => api.takeTool(slug, agent.id, tool))}
                  />
                </li>
              ))}
            </ul>
          )}
          <AddAgent roles={free} disabled={busy} onAdd={(id) => void act(() => api.giveAgent(slug, id))} />
        </section>

        <div className="grid gap-3">
          <ProposalsPanel key={`proposals-${slug}`} slug={slug} name={name} />
          <EmailDraftsPanel key={`email-drafts-${slug}`} slug={slug} name={name} onSetUpNames={onSetUpNames} />
          <EmailSettingsPanel key={`email-settings-${slug}`} slug={slug} name={name} />
          <EmailRetriagePanel key={`email-retriage-${slug}`} slug={slug} name={name} />
          <BoardPanel key={`board-${slug}`} slug={slug} name={name} />
        </div>
      </div>
    </div>
  );
}

interface CardProps {
  slug: string;
  agent: AgentOut;
  role: RoleChoice | undefined;
  choices: ToolChoice[];
  busy: boolean;
  onSwitch: (change: SwitchChange) => void;
  onGive: (giving: Giving) => void;
  onTake: (tool: { server_id: string; tool: string }) => void;
}

// One agent as an A2 card: who it is and its switch, the tools it may use, its cap, asking it, its answers.
function AgentCard({ slug, agent, role, choices, busy, onSwitch, onGive, onTake }: CardProps) {
  const heading = useId();
  return (
    <article aria-labelledby={heading} className="rounded-lg border border-line bg-panel shadow-panel">
      <div className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-3.5">
        <span aria-hidden="true" className="grid size-[34px] shrink-0 place-items-center rounded-[7px] bg-brand-soft text-brand">
          <Bot className="size-[18px]" strokeWidth={1.8} />
        </span>
        <div className="min-w-0">
          <h3 id={heading} className="text-[15px] font-semibold tracking-[-0.015em] text-ink">
            {agent.title}
          </h3>
          <p className="flex flex-wrap gap-x-3.5 text-[12.5px] text-muted">
            <span>Model: {modelWords(agent.model)}</span>
            <span>
              Cap {capWords(agent.cap_minor)} · spent {money(agent.spent_minor)} this month
            </span>
          </p>
          {agent.newer_version && (
            <p className="text-[12.5px] text-muted">Its role pack changed; it keeps running the copy it was given.</p>
          )}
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
      </div>
      {role !== undefined && (
        <Sect>
          <span className={`${LABEL} mb-1.5`}>Tools it may use ({PERMISSION[role.permission]})</span>
          {role.tools.length === 0 ? (
            <p className="text-[13px] text-muted">None: its job card names no tools.</p>
          ) : (
            <ul aria-label={`Tools ${agent.title} may use`} className="flex flex-wrap gap-1.5">
              {role.tools.map((tool) => (
                <li key={tool} className={CHIP}>
                  {tool}
                </li>
              ))}
            </ul>
          )}
          {role.tools.includes("email.draft") && <EmailDraftGrant slug={slug} agentId={agent.id} title={agent.title} />}
        </Sect>
      )}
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
      <AgentTools agent={agent} choices={choices} disabled={busy} onGive={onGive} onTake={onTake} />
      <AgentAsk slug={slug} agent={agent} />
    </article>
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

interface AddProps {
  roles: RoleChoice[];
  disabled: boolean;
  onAdd: (id: string) => void;
}

// A2's role picker: pick one role (a radio group, so arrow keys move between them), read the tools its
// job card allows, then Add agent. The agent is made switched off, with no cap.
function AddAgent({ roles, disabled, onAdd }: AddProps) {
  const heading = useId();
  const group = useId();
  const [chosen, setChosen] = useState("");
  if (roles.length === 0) return null;
  return (
    <section aria-labelledby={heading} className="rounded-lg border border-line bg-panel p-4 shadow-panel">
      <h3 id={heading} className="text-[15px] font-semibold tracking-[-0.015em] text-ink">
        Add an agent from the role library
      </h3>
      <form
        className="mt-2 flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (chosen !== "") onAdd(chosen);
        }}
      >
        <div role="radiogroup" aria-labelledby={heading} className="flex flex-wrap gap-2">
          {roles.map((role) => (
            <label key={role.id} className="cursor-pointer">
              <input
                type="radio"
                name={group}
                value={role.id}
                checked={chosen === role.id}
                onChange={() => {
                  setChosen(role.id);
                }}
                className="peer sr-only"
              />
              <span
                className={[
                  "inline-flex min-h-9 items-center gap-2 rounded-md border border-dashed border-line-strong px-3 py-2 text-[13px] text-body",
                  "hover:border-brand hover:text-ink",
                  "peer-checked:border-solid peer-checked:border-brand peer-checked:bg-brand-soft peer-checked:text-ink",
                  "peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-brand",
                ].join(" ")}
              >
                <Plus className="size-4" strokeWidth={1.8} aria-hidden="true" />
                {role.title}
                <span className="text-muted">({role.permission})</span>
              </span>
            </label>
          ))}
        </div>
        {chosen !== "" && <RoleTools role={roles.find((r) => r.id === chosen)} />}
        <div>
          <button type="submit" disabled={disabled || chosen === ""} className={BTN_PRIMARY}>
            <Plus className="size-4" aria-hidden="true" />
            Add agent
          </button>
        </div>
      </form>
    </section>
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
