// The Project connections tab (F21): one section per project, each a grid of what that project uses — its
// connected services and mailboxes, the connectors its cards and agents read, and the MCP tools its agents were
// given. Each card opens its own page in place of the grid: how it stands, its sender (for a mailbox), and one
// Manage menu (Connect, New key, Disconnect, Remove). Everything comes from the data, for any workspace.
import {
  Boxes,
  KeyRound,
  Mail,
  Plug,
  PlugZap,
  Plus,
  ShieldCheck,
  ShieldQuestion,
  Trash2,
  Unplug,
  Wrench,
} from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import {
  api,
  type AgentOut,
  type ConnectService,
  type ConnectionsPage,
  type ConnectorItem,
  type ProjectConnections as Project,
  type SenderClientInput,
} from "../api";
import { WRITE_UNVERIFIED_NOTE } from "../format";
import { RemoveConfirm, SenderLine, ServiceLine } from "./ConnectionDetail";
import {
  LEVEL_WORDS,
  OPEN,
  STATUS,
  type Start,
  USE_WORDS,
  WORKING,
  canReconnect,
  cardStatus,
  howItConnects,
  inUse,
  keyEnding,
  needsKey,
} from "./connectHelpers";
import { PublishingCard, PublishingView } from "./PublishingSetup";
import { BUTTON, BUTTON_GHOST } from "./ui/controlStyles";
import { ManageMenu, type ManageItem } from "./ui/ManageMenu";
import { CardGrid, DetailPage, SlickCard, TechDetails } from "./ui/SlickCard";
import { StateTag } from "./ui/StateTag";

type ProjectConnections = Project;

interface AddProps {
  project: ProjectConnections;
  // The catalogue services this workspace does not have yet.
  unused: ConnectService[];
  disabled: boolean;
  onPick: (connector: string) => void;
  onClose: () => void;
}

// The small "Add a service" picker under a column: one button per service the workspace does not have yet. Each
// starts the same Connect wizard for this workspace and service. Focus starts on the first service; the arrow keys
// move between them; Escape (or Cancel) closes it and focus goes back to "Add a service".
function AddServicePicker({ project, unused, disabled, onPick, onClose }: AddProps) {
  const ids = useId();
  const list = useRef<HTMLUListElement>(null);
  useEffect(() => {
    list.current?.querySelector("button")?.focus();
  }, []);
  function move(by: number) {
    const buttons = Array.from(list.current?.querySelectorAll("button") ?? []);
    const at = buttons.findIndex((button) => button === document.activeElement);
    if (buttons.length === 0) return;
    buttons[(at + by + buttons.length) % buttons.length]?.focus();
  }
  return (
    <div
      id={pickerId(project)}
      role="group"
      aria-labelledby={`${ids}-title`}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.stopPropagation();
          onClose();
        } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          move(event.key === "ArrowDown" ? 1 : -1);
        }
      }}
      className="flex flex-col gap-2.5 rounded-md border border-line-strong bg-panel p-3"
    >
      <p id={`${ids}-title`} className="text-[13px] font-semibold text-ink">
        Add a service to {project.name}
      </p>
      <ul ref={list} aria-label={`Services to add to ${project.name}`} className="flex flex-col gap-1.5">
        {unused.map((service) => (
          <li key={service.connector}>
            <button
              type="button"
              disabled={disabled}
              aria-label={`Connect ${service.display_name} on ${project.name}`}
              aria-describedby={`${ids}-${service.connector}`}
              onClick={() => {
                onPick(service.connector);
              }}
              className="flex w-full flex-col items-start gap-1 rounded-md border border-line px-3 py-2 text-left hover:border-brand hover:bg-brand-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-60"
            >
              <span className="flex flex-wrap items-center gap-2">
                <span className="text-[13.5px] font-medium text-ink">{service.display_name}</span>
                {service.category != null && <span className="text-xs text-muted">{service.category}</span>}
                <StateTag tone="ok" icon={ShieldCheck}>
                  read-only
                </StateTag>
              </span>
              <span id={`${ids}-${service.connector}`} className="flex flex-col gap-0.5 text-xs text-muted">
                {service.description != null && <span className="text-body">{service.description}</span>}{" "}
                <span>{howItConnects(service)}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
      <div>
        <button type="button" onClick={onClose} className={BUTTON}>
          Cancel
        </button>
      </div>
    </div>
  );
}

function addId(project: ProjectConnections): string {
  return `add-service-${project.slug}`;
}

function pickerId(project: ProjectConnections): string {
  return `add-service-picker-${project.slug}`;
}

// An MCP server's tools as one project's agents were given them (chosen on the project's Agents tab).
export interface ToolUse {
  serverId: string;
  server: string;
  // Every tool given from it still counts (its server is approved as when it was given).
  live: boolean;
  tools: { tool: string; level: "read" | "act"; agent: string; live: boolean }[];
}

export function toolUses(agents: readonly AgentOut[]): ToolUse[] {
  const byServer = new Map<string, ToolUse>();
  for (const agent of agents) {
    for (const given of agent.tools) {
      const found = byServer.get(given.server_id) ?? {
        serverId: given.server_id,
        server: given.server ?? "A removed MCP server",
        live: true,
        tools: [],
      };
      found.tools.push({ tool: given.tool, level: given.level, agent: agent.title, live: given.live });
      found.live = found.live && given.live;
      byServer.set(given.server_id, found);
    }
  }
  return [...byServer.values()];
}

// Every project the page knows: those with connections, then any project a registry use names, by its id.
export function allProjects(
  page: ConnectionsPage | null,
  registry: readonly ConnectorItem[],
  projectName: (id: string) => string,
): ProjectConnections[] {
  const out = [...(page?.projects ?? [])];
  const known = new Set(out.map((project) => project.slug));
  for (const item of registry) {
    for (const use of item.uses) {
      if (known.has(use.project_id)) continue;
      known.add(use.project_id);
      out.push({ slug: use.project_id, name: projectName(use.project_id), services: [] });
    }
  }
  return out;
}

function settingWords(value: unknown): string {
  return Array.isArray(value) ? value.map(String).join(", ") : String(value);
}

// A connection's one short line on its card: a mailbox's address, else its kind.
function cardLine(service: ConnectService): string | undefined {
  if (service.mailbox?.address != null) return service.mailbox.address;
  return service.category ?? undefined;
}

function ServiceIcon({ service }: { service: ConnectService }) {
  return service.write_proof === "scopes" ? (
    <Mail className="size-4" strokeWidth={1.8} />
  ) : (
    <Plug className="size-4" strokeWidth={1.8} />
  );
}

function KeyChip({ iso }: { iso: string }) {
  const ending = keyEnding(iso);
  return ending.tone === "ok" ? (
    <StateTag tone="plain" icon={KeyRound}>
      {ending.words}
    </StateTag>
  ) : (
    <StateTag tone={ending.tone} icon={KeyRound}>
      {ending.words}
    </StateTag>
  );
}

interface ConnectionProps {
  project: ProjectConnections;
  service: ConnectService;
  busy: boolean;
  canSign: boolean;
  onBack: () => void;
  onStart: (start: Start) => void;
  onDisconnect: () => void;
  onRemove: () => void;
  onAddSender: (input: SenderClientInput) => void;
  onStopSender: () => void;
}

// One connection's page: how it stands, in words; its mailbox and sender; one Manage menu for what can be done.
function ConnectionView({
  project,
  service,
  busy,
  canSign,
  onBack,
  onStart,
  onDisconnect,
  onRemove,
  onAddSender,
  onStopSender,
}: ConnectionProps) {
  const ids = useId();
  const manageId = `${ids}-manage`;
  const [asking, setAsking] = useState(false);
  const refocus = useRef(false);
  useEffect(() => {
    if (!asking && refocus.current) {
      document.getElementById(manageId)?.focus();
      refocus.current = false;
    }
  }, [asking, manageId]);
  const where = `${service.display_name} on ${project.name}`;
  const look = STATUS[service.status];
  const working = WORKING.has(service.status);
  const items: ManageItem[] = [];
  if (OPEN.has(service.status) || canReconnect(service)) {
    items.push({
      label: "Connect",
      name: `Connect ${where}`,
      icon: PlugZap,
      disabled: busy || !canSign,
      onSelect: () => {
        onStart({ intent: "connect", slug: project.slug, connector: service.connector });
      },
    });
  }
  if (working && needsKey(service)) {
    items.push({
      label: "New key",
      name: `New key for ${where}`,
      icon: KeyRound,
      disabled: busy || !canSign,
      onSelect: () => {
        onStart({ intent: "rotate", slug: project.slug, connector: service.connector });
      },
    });
  }
  if (working) {
    items.push({ label: "Disconnect", name: `Disconnect ${where}`, icon: Unplug, disabled: busy, onSelect: onDisconnect });
  }
  items.push({
    label: "Remove",
    name: `Remove ${where}`,
    icon: Trash2,
    danger: true,
    disabled: busy || asking,
    onSelect: () => {
      setAsking(true);
    },
  });
  return (
    <DetailPage
      back="All project connections"
      onBack={onBack}
      icon={<ServiceIcon service={service} />}
      title={service.display_name}
      subtitle={`On ${project.name}${service.category != null ? ` · ${service.category}` : ""}`}
      control={<ManageMenu id={manageId} name={`Manage ${where}`} items={items} disabled={busy} />}
    >
      {asking && (
        <RemoveConfirm
          service={service.display_name}
          project={project.name}
          keyless={!needsKey(service)}
          signedIn={service.write_proof === "scopes"}
          busy={busy}
          onRemove={() => {
            setAsking(false);
            onRemove();
          }}
          onCancel={() => {
            refocus.current = true;
            setAsking(false);
          }}
        />
      )}
      <section
        aria-label="How it stands"
        className="flex flex-col gap-2.5 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel"
      >
        <div className="flex flex-wrap items-center gap-2">
          <StateTag tone={look.tone} icon={look.icon}>
            {look.word}
          </StateTag>
          {working && service.key_expires_at !== null && <KeyChip iso={service.key_expires_at} />}
          {service.write_proof === "unavailable" && working && (
            <span
              className="inline-flex items-center gap-1 text-xs text-muted"
              title={`${service.display_name} gives no way to prove a key cannot change things.`}
            >
              <ShieldQuestion className="size-3.5 shrink-0 text-warn" aria-hidden="true" />
              {WRITE_UNVERIFIED_NOTE}
            </span>
          )}
        </div>
        {service.description != null && <p className="text-[13px] text-body">{service.description}</p>}
        <ServiceLine service={service} keyShown />
        <SenderLine
          service={service}
          where={where}
          busy={busy}
          canSign={canSign}
          onAdd={onAddSender}
          onStop={onStopSender}
        />
      </section>
      <TechDetails>
        <p>Connector: {service.connector}</p>
        <p>Read-only check: {service.write_proof}</p>
        {service.connected_at !== null && <p>Connected: {service.connected_at}</p>}
        {service.rotated_at !== null && <p>Key changed: {service.rotated_at}</p>}
        {service.last_read_code !== null && <p>Last read: {service.last_read_code}</p>}
        {service.last_probe_codes.length > 0 && <p>Last key test: {service.last_probe_codes.join(", ")}</p>}
        {Object.entries(service.settings).map(([name, value]) => (
          <p key={name}>
            Setting {name}: {settingWords(value)}
          </p>
        ))}
      </TechDetails>
    </DetailPage>
  );
}

interface RegistryUseProps {
  project: ProjectConnections;
  item: ConnectorItem;
  busy: boolean;
  canSign: boolean;
  onBack: () => void;
  onStart: (start: Start) => void;
}

// A connector one of the project's cards or agents reads, with no connection of its own on this page.
function RegistryUseView({ project, item, busy, canSign, onBack, onStart }: RegistryUseProps) {
  const use = item.uses.find((one) => one.project_id === project.slug);
  const look = use === undefined ? null : USE_WORDS[use.status];
  const connectable = project.services.find((service) => service.connector === item.id && OPEN.has(service.status));
  return (
    <DetailPage
      back="All project connections"
      onBack={onBack}
      icon={<Boxes className="size-4" strokeWidth={1.8} />}
      title={item.name}
      subtitle={`Read by ${project.name} · ${item.category}`}
    >
      <section
        aria-label="How it stands"
        className="flex flex-col gap-2.5 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel"
      >
        <div className="flex flex-wrap items-center gap-2">
          {look !== null && (
            <StateTag tone={look.tone} icon={look.tone === "ok" ? ShieldCheck : KeyRound}>
              {look.words}
            </StateTag>
          )}
          <span className="text-xs text-muted">{LEVEL_WORDS[item.level]}</span>
        </div>
        <p className="text-[13px] text-body">{item.description}</p>
        {item.hosts.length > 0 && <p className="text-xs text-muted">Reads from {item.hosts.join(", ")}</p>}
        {connectable !== undefined && (
          <div>
            <button
              type="button"
              disabled={busy || !canSign}
              onClick={() => {
                onStart({ intent: "connect", slug: project.slug, connector: item.id });
              }}
              className={BUTTON}
            >
              <PlugZap className="size-4" aria-hidden="true" />
              Connect {item.name} on {project.name}
            </button>
          </div>
        )}
      </section>
      <TechDetails>
        <p>Connector: {item.id}</p>
        <p>Version: {item.version}</p>
        {item.key_slots.length > 0 && <p>Key fields: {item.key_slots.join(", ")}</p>}
        <p>Fingerprint: {item.fingerprint}</p>
      </TechDetails>
    </DetailPage>
  );
}

// The MCP tools a project's agents were given from one server.
function ToolsView({ project, use, onBack }: { project: ProjectConnections; use: ToolUse; onBack: () => void }) {
  return (
    <DetailPage
      back="All project connections"
      onBack={onBack}
      icon={<Wrench className="size-4" strokeWidth={1.8} />}
      title={use.server}
      subtitle={`MCP tools given to ${project.name}'s agents`}
    >
      <section
        aria-label="Tools given"
        className="flex flex-col gap-2.5 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel"
      >
        <ul className="flex flex-col gap-1.5 text-[13px]">
          {use.tools.map((tool) => (
            <li key={`${tool.agent}:${tool.tool}`} className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-ink">{tool.tool}</span>
              <span className="text-muted">
                {tool.level === "read" ? "Only reads" : "Can act"} · given to {tool.agent}
              </span>
              {!tool.live && (
                <StateTag tone="warn" icon={Wrench}>
                  Needs giving again
                </StateTag>
              )}
            </li>
          ))}
        </ul>
        <p className="text-xs text-muted">Tools are given and taken away on the project&apos;s Agents tab.</p>
      </section>
      <TechDetails>
        <p>Server: {use.serverId}</p>
      </TechDetails>
    </DetailPage>
  );
}

type Opened = { slug: string; kind: "connection" | "registry" | "tools" | "publishing"; id: string };

interface SectionProps {
  project: ProjectConnections;
  read: readonly ConnectorItem[];
  tools: readonly ToolUse[];
  busy: boolean;
  canSign: boolean;
  adding: boolean;
  onAdding: (open: boolean, refocus: boolean) => void;
  onOpen: (opened: Opened) => void;
  onStart: (start: Start) => void;
}

// One project: its name, how many things it uses, Add a service, and its cards side by side.
function ProjectSection({ project, read, tools, busy, canSign, adding, onAdding, onOpen, onStart }: SectionProps) {
  const ids = useId();
  const used = project.services.filter(inUse);
  const unused = project.services.filter((service) => !inUse(service));
  const count = used.length + read.length + tools.length;
  return (
    <section aria-labelledby={`${ids}-name`} className="flex flex-col gap-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id={`${ids}-name`} className="text-[15px] font-semibold tracking-[-0.015em] text-ink">
          {project.name}
        </h3>
        <span className="font-mono text-xs text-muted tabular" aria-label={`${String(count)} in use`}>
          {count}
        </span>
        {unused.length > 0 && (
          <button
            id={addId(project)}
            type="button"
            disabled={busy || !canSign}
            aria-label={`Add a service to ${project.name}`}
            aria-expanded={adding}
            aria-controls={adding ? pickerId(project) : undefined}
            onClick={() => {
              onAdding(!adding, false);
            }}
            className={`${BUTTON_GHOST} ml-auto`}
          >
            <Plus className="size-3.5" aria-hidden="true" />
            Add a service
          </button>
        )}
      </div>
      {adding && (
        <AddServicePicker
          project={project}
          unused={unused}
          disabled={busy || !canSign}
          onPick={(connector) => {
            onAdding(false, false);
            onStart({ intent: "connect", slug: project.slug, connector });
          }}
          onClose={() => {
            onAdding(false, true);
          }}
        />
      )}
      {count === 0 ? (
        <p className="rounded-lg border border-line bg-panel px-4 py-3 text-[13px] text-muted shadow-panel">
          {project.services.length === 0
            ? "No services can be connected to this project yet."
            : "No services connected yet."}
        </p>
      ) : (
        <CardGrid label={`What ${project.name} uses`}>
          {used.map((service) => {
            const look = cardStatus(service);
            const line = cardLine(service);
            return (
              <SlickCard
                key={`c-${service.connector}`}
                icon={<ServiceIcon service={service} />}
                title={service.display_name}
                status={look.words}
                tone={look.tone}
                {...(line === undefined ? {} : { line })}
                onOpen={() => {
                  onOpen({ slug: project.slug, kind: "connection", id: service.connector });
                }}
              />
            );
          })}
          {read.map((item) => {
            const use = item.uses.find((one) => one.project_id === project.slug);
            const look = use === undefined ? null : USE_WORDS[use.status];
            return (
              <SlickCard
                key={`r-${item.id}`}
                icon={<Boxes className="size-4" strokeWidth={1.8} />}
                title={item.name}
                {...(look === null ? {} : { status: look.words, tone: look.tone })}
                line={item.category}
                onOpen={() => {
                  onOpen({ slug: project.slug, kind: "registry", id: item.id });
                }}
              />
            );
          })}
          {tools.map((use) => (
            <SlickCard
              key={`t-${use.serverId}`}
              icon={<Wrench className="size-4" strokeWidth={1.8} />}
              title={use.server}
              status={use.live ? "Live" : "Problem: needs giving again"}
              tone={use.live ? "ok" : "alert"}
              line={`MCP · ${String(use.tools.length)} tool${use.tools.length === 1 ? "" : "s"} for its agents`}
              onOpen={() => {
                onOpen({ slug: project.slug, kind: "tools", id: use.serverId });
              }}
            />
          ))}
        </CardGrid>
      )}
      {/* Not one of the services it reads: a second key that can open pull requests (ADR-SEC-024). */}
      <PublishingCard
        slug={project.slug}
        name={project.name}
        onOpen={() => {
          onOpen({ slug: project.slug, kind: "publishing", id: "github-publish" });
        }}
      />
    </section>
  );
}

interface Props {
  page: ConnectionsPage;
  registry: readonly ConnectorItem[];
  projectName: (id: string) => string;
  busy: boolean;
  canSign: boolean;
  onStart: (start: Start) => void;
  onDisconnect: (project: ProjectConnections, service: ConnectService) => void;
  onRemove: (project: ProjectConnections, service: ConnectService) => void;
  onAddSender: (project: ProjectConnections, service: ConnectService, input: SenderClientInput) => void;
  onStopSender: (project: ProjectConnections, service: ConnectService) => void;
}

export function ProjectConnectionsView({
  page,
  registry,
  projectName,
  busy,
  canSign,
  onStart,
  onDisconnect,
  onRemove,
  onAddSender,
  onStopSender,
}: Props) {
  const [opened, setOpened] = useState<Opened | null>(null);
  const [adding, setAdding] = useState<string | null>(null);
  const [agents, setAgents] = useState<Record<string, AgentOut[]>>({});
  const returnTo = useRef<string | null>(null);
  const projects = allProjects(page, registry, projectName);
  const slugs = projects.map((project) => project.slug).join(",");

  // Each project's agents, for the MCP tools they were given. A project whose agents can't be read shows none.
  useEffect(() => {
    let live = true;
    for (const slug of slugs.split(",").filter((one) => one !== "")) {
      api.agents(slug).then(
        (found) => {
          if (live) setAgents((now) => ({ ...now, [slug]: found.agents }));
        },
        () => {
          // Nothing to add for this project.
        },
      );
    }
    return () => {
      live = false;
    };
  }, [slugs]);

  useEffect(() => {
    if (adding === null && returnTo.current !== null) {
      document.getElementById(returnTo.current)?.focus();
      returnTo.current = null;
    }
  }, [adding]);

  const back = () => {
    setOpened(null);
  };
  const project = opened === null ? undefined : projects.find((one) => one.slug === opened.slug);
  if (opened !== null && project !== undefined) {
    if (opened.kind === "publishing") {
      return <PublishingView slug={project.slug} name={project.name} canSign={canSign} onBack={back} />;
    }
    if (opened.kind === "connection") {
      const service = project.services.find((one) => one.connector === opened.id);
      if (service !== undefined && inUse(service)) {
        return (
          <ConnectionView
            project={project}
            service={service}
            busy={busy}
            canSign={canSign}
            onBack={back}
            onStart={onStart}
            onDisconnect={() => {
              onDisconnect(project, service);
            }}
            onRemove={() => {
              onRemove(project, service);
            }}
            onAddSender={(input) => {
              onAddSender(project, service, input);
            }}
            onStopSender={() => {
              onStopSender(project, service);
            }}
          />
        );
      }
    } else if (opened.kind === "registry") {
      const item = registry.find((one) => one.id === opened.id);
      if (item !== undefined) {
        return (
          <RegistryUseView project={project} item={item} busy={busy} canSign={canSign} onBack={back} onStart={onStart} />
        );
      }
    } else {
      const use = toolUses(agents[project.slug] ?? []).find((one) => one.serverId === opened.id);
      if (use !== undefined) return <ToolsView project={project} use={use} onBack={back} />;
    }
  }

  if (projects.length === 0) {
    return <p className="text-[13px] text-muted">No projects yet. Add one on the Board, then connect its services here.</p>;
  }
  return (
    <div className="flex flex-col gap-6">
      {projects.map((one) => {
        const usedIds = new Set(one.services.filter(inUse).map((service) => service.connector));
        const read = registry.filter(
          (item) => !usedIds.has(item.id) && item.uses.some((use) => use.project_id === one.slug),
        );
        return (
          <ProjectSection
            key={one.slug}
            project={one}
            read={read}
            tools={toolUses(agents[one.slug] ?? [])}
            busy={busy}
            canSign={canSign}
            adding={adding === one.slug}
            onAdding={(open, refocus) => {
              if (refocus) returnTo.current = addId(one);
              setAdding(open ? one.slug : null);
            }}
            onOpen={setOpened}
            onStart={onStart}
          />
        );
      })}
    </div>
  );
}
