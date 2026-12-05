import { CircleCheck, KeyRound, ShieldCheck, SquareX, TriangleAlert, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import type { ConnectorItem, ItemState, Level, PluginItem, SkillItem, Use } from "../api";
import { StatePill } from "./RegistrySwitch";
import { CHIP_BASE, CHIP_TONE } from "./ui/controlStyles";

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

// "triage-failing-build" → "Triage failing build"
export function skillTitle(id: string): string {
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

export function SkillCard({
  item,
  control,
  connectorName,
}: CardProps<SkillItem> & { connectorName: (id: string) => string }) {
  return (
    <Shell
      id={item.id}
      title={skillTitle(item.id)}
      tag="Skill"
      description={item.description}
      fingerprint={item.fingerprint}
      state={item.state}
      control={control}
    >
      <div className="flex flex-wrap gap-1.5">
        <Pill>{item.invocation === "auto" ? "Used when a task needs it" : "Only when you ask for it"}</Pill>
        {item.requires.map((id) =>
          item.missing.includes(id) ? (
            <Pill key={id} tone="warn">
              <TriangleAlert className="size-3.5" aria-hidden="true" />
              Needs {id} (not added yet)
            </Pill>
          ) : (
            <Pill key={id}>Needs {connectorName(id)}</Pill>
          ),
        )}
      </div>
    </Shell>
  );
}

export function PluginCard({ item }: CardProps<PluginItem>) {
  const parts = [
    plural(item.skills, "skill"),
    plural(item.connectors, "connector"),
    plural(item.commands, "command"),
    plural(item.agents, "agent"),
  ];
  if (item.hooks) parts.push("hooks");
  return (
    <Shell
      id={item.id}
      title={item.id}
      tag={LAYOUT[item.layout]}
      description={item.description || "No description."}
      fingerprint={item.fingerprint}
      version={item.version}
      state={item.state}
    >
      <p className="text-[13px] text-ink">{parts.join(" · ")}</p>
      <p className="text-xs text-faint">Shown only. Nothing in a plugin runs until you approve it.</p>
    </Shell>
  );
}
