import {
  BookOpen,
  CircleCheck,
  KeyRound,
  Package,
  ShieldCheck,
  SquareX,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react";
import { type ReactNode, useState } from "react";

import type { ConnectorItem, ItemState, Level, PluginItem, SkillItem, Use } from "../api";
import { StatePill } from "./RegistrySwitch";
import { CHIP_BASE, CHIP_TONE } from "./ui/controlStyles";
import { DetailBox } from "./ui/KeyDetail";
import { type CardTone, CardGrid, DetailPage, SlickCard, TechDetails } from "./ui/SlickCard";

// Each use has its own icon and word, never colour alone.
const USE: Record<Use, { icon: LucideIcon; tone: string; label: string }> = {
  live: { icon: CircleCheck, tone: "text-ok", label: "Live" },
  failed: { icon: SquareX, tone: "text-alert", label: "Read failed" },
  needs_key: { icon: KeyRound, tone: "text-muted", label: "Needs key" },
};

const LEVEL: Record<Level, string> = {
  read: "Read-only",
  draft: "Drafts: needs approval",
  act: "Can act: needs approval",
  forbidden: "Blocked",
};

const LAYOUT = { claude: "Claude format", codex: "Codex format", cursor: "Cursor format" } as const;

// A skill's name for people: its own title from its SKILL.md, else made from its id
// ("triage-failing-build" → "Triage failing build").
export function skillTitle(id: string, title: string | null = null): string {
  if (title !== null && title.trim() !== "") return title;
  const words = id.replaceAll("-", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function plural(count: number, one: string): string {
  return `${count} ${one}${count === 1 ? "" : "s"}`;
}

function Pill({ tone = "plain", children }: { tone?: "plain" | "ok" | "warn"; children: ReactNode }) {
  return <span className={`${CHIP_BASE} ${CHIP_TONE[tone]} [&_svg]:size-3`}>{children}</span>;
}

interface ShellProps {
  id: string;
  title: string;
  tag: string;
  description: string;
  fingerprint: string;
  version?: string | null;
  state: ItemState;
  control?: ReactNode;
  children: ReactNode;
}

function Shell({ id, title, tag, description, fingerprint, version, state, control, children }: ShellProps) {
  return (
    <article
      aria-labelledby={`item-${id}`}
      className="flex flex-col rounded-lg border border-line bg-panel shadow-panel"
    >
      <header className="flex items-start gap-3 px-4 pt-3.5">
        <span
          aria-hidden="true"
          className="grid size-[34px] shrink-0 place-items-center rounded-[7px] bg-brand-soft text-[15px] font-semibold text-brand-ink"
        >
          {title.charAt(0).toUpperCase()}
        </span>
        <div className="min-w-0 flex-1">
          <h3 id={`item-${id}`} className="text-[15px] font-semibold tracking-[-0.015em] text-ink">
            {title}
          </h3>
          <p className="text-xs text-muted">{tag}</p>
        </div>
        <StatePill state={state} />
      </header>
      <div className="flex flex-1 flex-col gap-3 px-4 pt-3 pb-3.5">
        <p className="line-clamp-4 text-[13px] text-body" title={description}>
          {description}
        </p>
        {children}
        {control}
      </div>
      <p
        className="border-t border-line px-4 py-[9px] font-mono text-[11px] text-muted"
        title={`Fingerprint ${fingerprint}`}
      >
        {version ? `v${version} · ` : ""}
        {fingerprint.slice(0, 12)}
      </p>
    </article>
  );
}

interface CardProps<T> {
  item: T;
  control?: ReactNode;
}

export function ConnectorCard({
  item,
  control,
  projectName,
}: CardProps<ConnectorItem> & { projectName: (id: string) => string }) {
  return (
    <Shell
      id={item.id}
      title={item.name}
      tag={item.category}
      description={item.description}
      fingerprint={item.fingerprint}
      version={item.version}
      state={item.state}
      control={control}
    >
      <div className="flex flex-wrap gap-1.5">
        <Pill tone={item.level === "read" ? "ok" : "warn"}>
          {item.level === "read" ? <ShieldCheck className="size-3.5" aria-hidden="true" /> : <TriangleAlert className="size-3.5" aria-hidden="true" />}
          {LEVEL[item.level]}
        </Pill>
        {item.key_slots.length > 0 && (
          <Pill>
            <KeyRound className="size-3.5" aria-hidden="true" />
            Key: {item.key_slots.join(", ")}
          </Pill>
        )}
      </div>
      {item.uses.length > 0 ? (
        <ul aria-label={`Where ${item.name} is used`} className="flex flex-col gap-1.5 text-[13px]">
          {item.uses.map((use) => {
            const look = USE[use.status];
            const Icon = look.icon;
            return (
              <li key={use.project_id} className="flex items-center justify-between gap-3">
                <span className="truncate text-ink">{projectName(use.project_id)}</span>
                <span className={`flex shrink-0 items-center gap-1.5 text-xs font-medium ${look.tone}`}>
                  <Icon className="size-3.5" strokeWidth={1.8} aria-hidden="true" />
                  {look.label}
                </span>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-[13px] text-muted">Not used by any project yet.</p>
      )}
      <p className="text-xs text-faint">Reads from {item.hosts.join(", ")}</p>
    </Shell>
  );
}

// The words and tone of an item's state on its card (never colour alone).
const STATE_LOOK: Record<ItemState, { status: string; tone: CardTone }> = {
  on: { status: "On", tone: "ok" },
  off: { status: "Off", tone: "plain" },
  changed: { status: "Off: changed since approved", tone: "warn" },
  view_only: { status: "View only", tone: "plain" },
};

const INVOCATION = { auto: "Used when a task needs it", manual: "Only when you ask for it" } as const;

// A connector the skill needs, said as what to do: added ones by name, missing ones with where to add them.
function needsWords(id: string, missing: boolean, connectorName: (id: string) => string): string {
  const known = connectorName(id);
  const name = known === id ? skillTitle(id) : known; // one not added yet has only its id: "grafana" → "Grafana"
  return missing ? `Needs the ${name} connector. Add it on the Connectors tab.` : `Uses the ${name} connector.`;
}

interface SkillProps {
  item: SkillItem;
  // The skill's switch (SwitchControl), or none when switches are off.
  control?: ReactNode;
  onOpen: () => void;
}

// A skill's card: its plain name, its state in words, and its switch. A missing connector is said too.
export function SkillCard({ item, control, onOpen }: SkillProps) {
  const look =
    item.missing.length > 0 && item.state === "on"
      ? { status: "On · needs a connector", tone: "warn" as const }
      : STATE_LOOK[item.state];
  return (
    <SlickCard
      icon={<BookOpen className="size-4" strokeWidth={1.8} />}
      title={skillTitle(item.id, item.title)}
      status={look.status}
      tone={look.tone}
      control={control}
      onOpen={onOpen}
    />
  );
}

// The Skills tab's cards; a skill's own page opens in their place.
export function SkillGrid({
  items,
  connectorName,
  control,
}: {
  items: SkillItem[];
  connectorName: (id: string) => string;
  control: (item: SkillItem) => ReactNode;
}) {
  const [openId, setOpenId] = useState<string | null>(null);
  const open = items.find((item) => item.id === openId);
  if (open !== undefined) {
    return (
      <DetailPage
        back="All skills"
        onBack={() => {
          setOpenId(null);
        }}
        icon={<BookOpen className="size-5" strokeWidth={1.8} />}
        title={skillTitle(open.id, open.title)}
        subtitle={`${STATE_LOOK[open.state].status} · ${INVOCATION[open.invocation]}`}
        control={control(open)}
      >
        <DetailBox title="What it does">
          <p>{open.description}</p>
        </DetailBox>
        <DetailBox title="What it needs">
          {open.requires.length === 0 ? (
            <p>No connector: it works on its own.</p>
          ) : (
            <ul className="flex flex-col gap-1.5">
              {open.requires.map((id) => {
                const missing = open.missing.includes(id);
                return (
                  <li key={id} className="flex items-start gap-1.5">
                    {missing ? (
                      <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
                    ) : (
                      <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
                    )}
                    {needsWords(id, missing, connectorName)}
                  </li>
                );
              })}
            </ul>
          )}
        </DetailBox>
        <TechDetails>
          <p>Skill id: {open.id}</p>
          <p>Fingerprint: {open.fingerprint}</p>
        </TechDetails>
      </DetailPage>
    );
  }
  return (
    <CardGrid label="Skills">
      {items.map((item) => (
        <SkillCard
          key={item.id}
          item={item}
          control={control(item)}
          onOpen={() => {
            setOpenId(item.id);
          }}
        />
      ))}
    </CardGrid>
  );
}

function brings(item: PluginItem): string {
  const parts = [
    plural(item.skills, "skill"),
    plural(item.connectors, "connector"),
    plural(item.commands, "command"),
    plural(item.agents, "agent"),
  ];
  if (item.hooks) parts.push("hooks");
  return parts.join(" · ");
}

// A plugin bundle's card: its name and its state in words (bundles from outside are view only).
export function PluginCard({ item, onOpen }: { item: PluginItem; onOpen: () => void }) {
  const look = STATE_LOOK[item.state];
  return (
    <SlickCard
      icon={<Package className="size-4" strokeWidth={1.8} />}
      title={item.id}
      status={look.status}
      tone={look.tone}
      onOpen={onOpen}
    />
  );
}

// The Plugins tab's cards; a plugin's own page opens in their place.
export function PluginGrid({ items }: { items: PluginItem[] }) {
  const [openId, setOpenId] = useState<string | null>(null);
  const open = items.find((item) => item.id === openId);
  if (open !== undefined) {
    return (
      <DetailPage
        back="All plugins"
        onBack={() => {
          setOpenId(null);
        }}
        icon={<Package className="size-5" strokeWidth={1.8} />}
        title={open.id}
        subtitle={`${STATE_LOOK[open.state].status} · ${LAYOUT[open.layout]}`}
      >
        <DetailBox title="What it does">
          <p>{open.description || "No description."}</p>
        </DetailBox>
        <DetailBox title="What it brings">
          <p>{brings(open)}</p>
          <p className="text-muted">Shown only. Nothing in a plugin runs until you approve it.</p>
        </DetailBox>
        <TechDetails>
          {open.version !== null && <p>Version: {open.version}</p>}
          <p>Fingerprint: {open.fingerprint}</p>
        </TechDetails>
      </DetailPage>
    );
  }
  return (
    <CardGrid label="Plugins">
      {items.map((item) => (
        <PluginCard
          key={item.id}
          item={item}
          onOpen={() => {
            setOpenId(item.id);
          }}
        />
      ))}
    </CardGrid>
  );
}
