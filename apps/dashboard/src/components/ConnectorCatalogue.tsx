// The Connectors tab's catalogue (F06 + F21): one card per connector, with how many projects use it. A
// project uses a connector when its cards or agents read it, or when it has a connection to it, mailboxes
// included, so a live Outlook mailbox counts. Each card opens the connector's own page: what it reads, which
// projects use it, its switch, and Connect, which opens the wizard for that service.
import { Plug, PlugZap } from "lucide-react";
import { type ReactNode, useState } from "react";

import type { ConnectionsPage, ConnectorItem, ItemState } from "../api";
import { StatePill } from "./RegistrySwitch";
import { LEVEL_WORDS, OPEN, USE_WORDS, cardStatus, inUse, projectsUsing } from "./connectHelpers";
import { BUTTON_PRIMARY, CHIP_ICON_TONE } from "./ui/controlStyles";
import { CardGrid, DetailPage, SlickCard, TechDetails } from "./ui/SlickCard";

interface Props {
  items: readonly ConnectorItem[];
  // What to say when there are none (the shelf's own words).
  empty: string;
  connections: ConnectionsPage | null;
  projectName: (id: string) => string;
  control?: ((item: ConnectorItem) => ReactNode) | undefined;
  // Opens the Connect wizard on this service; absent where connecting is not offered.
  onConnect?: ((connector: string) => void) | undefined;
  canConnect?: boolean;
}

export function usedByWords(count: number): string {
  if (count === 0) return "Not used yet";
  return `Used by ${String(count)} project${count === 1 ? "" : "s"}`;
}

const ICON = <Plug className="size-4" strokeWidth={1.8} />;

// A connector that is not on says so on its card; on is the usual case (the Yours shelf).
const NOT_ON: Record<Exclude<ItemState, "on">, string> = {
  off: "Off",
  changed: "Changed since approved, so off",
  view_only: "View only",
};

function cardLine(item: ConnectorItem): string {
  return item.state === "on" ? item.category : `${item.category} · ${NOT_ON[item.state]}`;
}

interface Use {
  slug: string;
  name: string;
  words: string;
  tone: "ok" | "warn" | "alert" | "plain";
}

// Who uses one connector, each with how it stands there: its connection's state, else the registry's.
function usesOf(item: ConnectorItem, connections: ConnectionsPage | null, projectName: (id: string) => string): Use[] {
  const projects = connections?.projects ?? [];
  return projectsUsing(item.id, item.uses, projects).map((slug) => {
    const project = projects.find((one) => one.slug === slug);
    const service = project?.services.find((one) => one.connector === item.id && inUse(one));
    const registryUse = item.uses.find((one) => one.project_id === slug);
    const look =
      service !== undefined
        ? cardStatus(service)
        : registryUse !== undefined
          ? USE_WORDS[registryUse.status]
          : { words: "In use", tone: "plain" as const };
    return { slug, name: project?.name ?? projectName(slug), words: look.words, tone: look.tone };
  });
}

function ConnectorPage({
  item,
  connections,
  projectName,
  control,
  onConnect,
  canConnect,
  onBack,
}: Omit<Props, "items" | "empty"> & { item: ConnectorItem; onBack: () => void }) {
  const uses = usesOf(item, connections, projectName);
  const offered = (connections?.projects ?? []).some((project) =>
    project.services.some((service) => service.connector === item.id && OPEN.has(service.status)),
  );
  return (
    <DetailPage
      back="All connectors"
      onBack={onBack}
      icon={ICON}
      title={item.name}
      subtitle={item.category}
      control={control?.(item)}
    >
      <section
        aria-label="What it reads"
        className="flex flex-col gap-2 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel"
      >
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-[13.5px] font-semibold text-ink">What it reads</h3>
          <StatePill state={item.state} />
        </div>
        <p className="text-[13px] text-body">{item.description}</p>
        {item.hosts.length > 0 && (
          <p className="text-xs text-muted">
            {item.level === "act" ? "Talks only to" : "Reads from"} {item.hosts.join(", ")}
          </p>
        )}
        <p className="text-xs text-muted">{LEVEL_WORDS[item.level]}</p>
      </section>
      <section
        aria-label="Projects that use it"
        className="flex flex-col gap-2 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel"
      >
        <h3 className="text-[13.5px] font-semibold text-ink">Projects that use it</h3>
        {uses.length === 0 ? (
          <p className="text-[13px] text-muted">
            {item.level === "act"
              ? "Set it up for a project on the Project connections tab. It is never an agent's tool."
              : "No project uses it yet."}
          </p>
        ) : (
          <ul className="flex flex-col gap-1.5 text-[13px]">
            {uses.map((use) => (
              <li key={use.slug} className="flex items-center justify-between gap-3">
                <span className="truncate text-ink">{use.name}</span>
                <span className="inline-flex shrink-0 items-center gap-1.5 text-xs text-body">
                  <span aria-hidden="true" className={`size-2 rounded-full bg-current ${CHIP_ICON_TONE[use.tone]}`} />
                  {use.words}
                </span>
              </li>
            ))}
          </ul>
        )}
        {onConnect !== undefined && offered && (
          <div className="pt-1">
            <button
              type="button"
              disabled={canConnect !== true}
              onClick={() => {
                onConnect(item.id);
              }}
              className={BUTTON_PRIMARY}
            >
              <PlugZap className="size-4" aria-hidden="true" />
              Connect {item.name}
            </button>
          </div>
        )}
      </section>
      <TechDetails>
        <p>Connector: {item.id}</p>
        <p>Version: {item.version}</p>
        {item.key_slots.length > 0 && <p>Key fields: {item.key_slots.join(", ")}</p>}
        {item.endpoints.length > 0 && <p>Endpoints: {item.endpoints.join(", ")}</p>}
        <p>Fingerprint: {item.fingerprint}</p>
      </TechDetails>
    </DetailPage>
  );
}

export function ConnectorCatalogue({ items, empty, connections, projectName, control, onConnect, canConnect = false }: Props) {
  const [open, setOpen] = useState<string | null>(null);
  const opened = open === null ? undefined : items.find((item) => item.id === open);
  if (opened !== undefined) {
    return (
      <ConnectorPage
        item={opened}
        connections={connections}
        projectName={projectName}
        control={control}
        onConnect={onConnect}
        canConnect={canConnect}
        onBack={() => {
          setOpen(null);
        }}
      />
    );
  }
  if (items.length === 0) {
    return (
      <p className="rounded-lg border border-line bg-panel px-4 py-7 text-center text-[13px] text-muted shadow-panel">
        {empty}
      </p>
    );
  }
  return (
    <CardGrid label="Connectors">
      {items.map((item) => {
        const count = projectsUsing(item.id, item.uses, connections?.projects ?? []).length;
        return (
          <SlickCard
            key={item.id}
            icon={ICON}
            title={item.name}
            line={cardLine(item)}
            status={usedByWords(count)}
            tone={count > 0 ? "ok" : "plain"}
            onOpen={() => {
              setOpen(item.id);
            }}
          />
        );
      })}
    </CardGrid>
  );
}
