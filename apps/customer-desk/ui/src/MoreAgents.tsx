// "Connect more agents": the last box among the agent cards. It opens the list of agents: the team, those that can be
// added now, and those that do not work in this demo, each with its label (desk/portal/live/library.py). Adding one is
// the switch of its own card, with the same yes. What cannot be added has no button.
import { FileText, ListTodo, type LucideIcon, Megaphone, Plus, Tag, X } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { z } from "zod";

import type { AgentOut, RoleChoice } from "../../../dashboard/src/api";
import { agentIcon } from "../../../dashboard/src/components/agentIcons";
import { BUTTON_PRIMARY, FOCUS_RING } from "../../../dashboard/src/components/ui/controlStyles";
import { LIVE } from "./guideSteps";
import { Modal } from "./Modal";
import { Pic, Tick } from "./SetupParts";
import { useSetup } from "./setupState";

const Label = z.enum(["works_now", "being_built", "planned"]);
const Library = z.object({
  labels: z.array(z.object({ id: Label, name: z.string() })),
  agents: z.array(z.object({ role_id: z.string(), title: z.string(), what: z.string(), area: z.string(), label: Label })),
});
type Library = z.infer<typeof Library>;
type Entry = Library["agents"][number];

const SAYS: Record<z.infer<typeof Label>, string> = {
  works_now: `In this demo they work for ${LIVE}.`,
  being_built: "On our platform, but not connected in this demo.",
  planned: "Not built yet.",
};
// The dashboard has no picture for these roles.
const ICON: Record<string, LucideIcon> = {
  "social-media": Megaphone,
  tenders: FileText,
  "live-pricing": Tag,
  "product-planning": ListTodo,
};
const iconOf = (role: string) => ICON[role] ?? agentIcon(role);

interface Props {
  name: string; // the project's
  live: boolean; // its agents work here; else it is a sample
  on: boolean; // the project's own switch
  agents: readonly AgentOut[];
  roles: readonly RoleChoice[];
  busy: boolean;
  problem: string | null;
  onAdd: (agent: AgentOut) => void;
}

export function MoreAgents(props: Props) {
  const [open, setOpen] = useState(false);
  const free = props.agents.filter((one) => !one.enabled);
  const says = !props.live
    ? "See which agents there are. This is a sample business, so none can be added here."
    : free.length === 0
      ? "See your team, and which agents come next."
      : `${free.map((one) => one.title).join(", ")}: ready to add.`;
  return (
    <li className="flex">
      <button
        type="button"
        aria-haspopup="dialog"
        onClick={() => {
          setOpen(true);
        }}
        className={`flex min-h-[9.5rem] w-full flex-col items-start gap-2 rounded-lg border border-dashed border-line-strong px-4 py-3.5 text-left transition-colors hover:border-brand hover:bg-tile-hover ${FOCUS_RING}`}
      >
        <span className="flex w-full items-center gap-2.5">
          <span aria-hidden="true" className="grid size-[30px] shrink-0 place-items-center rounded-[7px] bg-brand-soft text-brand">
            <Plus className="size-4" strokeWidth={2} />
          </span>
          <span className="min-w-0 flex-1 text-[14.5px] font-semibold tracking-[-0.015em] text-ink">Connect more agents</span>
        </span>
        <span className="text-[12.5px] text-muted">{says}</span>
      </button>
      {open && (
        <List
          {...props}
          onClose={() => {
            setOpen(false);
          }}
        />
      )}
    </li>
  );
}

function List({ name, live, on, agents, roles, busy, problem, onAdd, onClose }: Props & { onClose: () => void }) {
  const [library, setLibrary] = useState<Library | "failed" | null>(null);
  const [asked, setAsked] = useState<string | null>(null); // the agent whose button was pressed last
  const round = useSetup()?.round;
  const told = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    let here = true;
    void fetch("/api/agent-list")
      .then(async (answer) => Library.parse(await answer.json()))
      .then(
        (found) => {
          if (here) setLibrary(found);
        },
        () => {
          if (here) setLibrary("failed");
        },
      );
    return () => {
      here = false;
    };
  }, []);
  // The pressed button is off or gone by now, so the focus goes to what came of it.
  useEffect(() => {
    if (!busy && asked !== null) told.current?.focus();
  }, [busy, asked]);

  const entries = library === null || library === "failed" ? [] : library.agents;
  const listed = new Map(entries.map((one) => [one.role_id, one]));
  const missions = new Map(roles.map((one) => [one.id, one.mission]));
  const team = agents.filter((one) => one.enabled);
  const off = agents.filter((one) => !one.enabled);
  const added = team.find((one) => one.id === asked);
  const given = new Set(agents.map((one) => one.role_id));
  const others = entries.filter((one) => !given.has(one.role_id));
  const row = (one: AgentOut) => ({
    role: one.role_id,
    title: one.title,
    area: listed.get(one.role_id)?.area,
    what: listed.get(one.role_id)?.what ?? missions.get(one.role_id) ?? "",
  });
  const joins =
    round?.chain_id === null
      ? "Give it a task on its own page."
      : round?.state === "working"
        ? "The round under way goes on without it. It works from the next one on."
        : "It works in the next round.";

  return (
    <Modal title="Connect more agents" shape="sheet" onClose={onClose}>
      <button
        type="button"
        aria-label="Close"
        onClick={onClose}
        className={`fixed top-3 right-4 grid size-10 place-items-center rounded-md bg-panel text-muted hover:bg-raised hover:text-ink ${FOCUS_RING}`}
      >
        <X className="size-5" aria-hidden="true" />
      </button>
      <p className="mt-1.5 max-w-[60ch] text-[13.5px] text-body">
        {!live
          ? `${name} is a sample business, so this list is only to look at. You can add agents to ${LIVE}.`
          : off.length === 0
            ? "All the agents that work in this demo are on your team. Switch one off on its card and you can add it here again."
            : "Add an agent and it really works in this demo. You can switch it off again on its card."}
      </p>
      {live && !on && (
        <p className="mt-2 text-[13px] text-body">
          The agents of this project are paused now. An agent you add starts to work once you switch them on.
        </p>
      )}
      {asked !== null && !busy && (added !== undefined || problem !== null) && (
        <p
          ref={told}
          tabIndex={-1}
          role={added === undefined ? "alert" : "status"}
          className={`mt-4 flex gap-2 rounded-md border px-3 py-2.5 text-[13px] text-ink outline-none ${added === undefined ? "border-alert-line bg-alert-soft" : "border-ok-line bg-ok-soft"}`}
        >
          {added === undefined ? problem : `${added.title} is on the team. ${joins}`}
        </p>
      )}
      {off.length > 0 && (
        <Group title={live ? "Ready to add" : "Switched off"} says={live ? "These really work in this demo." : undefined}>
          {off.map((one) => (
            <Row key={one.id} {...row(one)}>
              {live ? (
                <button
                  type="button"
                  disabled={busy}
                  aria-label={`Add ${one.title} to the team`}
                  className={`${BUTTON_PRIMARY} min-h-9 shrink-0 self-center`}
                  onClick={() => {
                    setAsked(one.id);
                    onAdd(one);
                  }}
                >
                  <Plus className="size-4" aria-hidden="true" />
                  Add
                </button>
              ) : null}
            </Row>
          ))}
        </Group>
      )}
      <Group title={live ? "On your team" : "Its team"} says={`${String(team.length)} ${team.length === 1 ? "agent" : "agents"}`}>
        {team.map((one) => (
          <Row key={one.id} {...row(one)} done={live}>
            {live && (
              <span className="flex shrink-0 items-center gap-1.5 text-[13px] text-ok">
                <Tick still className="size-3.5 text-ok" />
                On
              </span>
            )}
          </Row>
        ))}
      </Group>
      {library === null && <p className="mt-6 text-[13px] text-muted">Loading the other agents…</p>}
      {library === "failed" && (
        <p role="alert" className="mt-6 text-[13px] text-alert">
          The other agents could not be loaded. Please close this and try again.
        </p>
      )}
      {library !== null &&
        library !== "failed" &&
        library.labels.map((label) => {
          const some = others.filter((one: Entry) => one.label === label.id);
          return some.length === 0 ? null : (
            <Group key={label.id} title={label.name} says={SAYS[label.id]}>
              {some.map((one) => (
                <Row key={one.role_id} role={one.role_id} title={one.title} area={one.area} what={one.what} />
              ))}
            </Group>
          );
        })}
    </Modal>
  );
}

function Group({ title, says, children }: { title: string; says?: string | undefined; children: ReactNode }) {
  return (
    <section aria-label={title} className="mt-6">
      <div className="flex flex-wrap items-baseline gap-x-2.5">
        <h3 className="text-[14px] font-semibold text-ink">{title}</h3>
        {says !== undefined && <p className="text-[12.5px] text-muted">{says}</p>}
      </div>
      <ul className="mt-2 divide-y divide-line overflow-hidden rounded-[10px] border border-line">{children}</ul>
    </section>
  );
}

interface RowProps {
  role: string;
  title: string;
  area: string | undefined;
  what: string;
  done?: boolean;
  children?: ReactNode;
}

function Row({ role, title, area, what, done = false, children }: RowProps) {
  return (
    <li className="flex items-start gap-3 px-3.5 py-2.5">
      <Pic icon={iconOf(role)} done={done} />
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-baseline gap-x-2">
          <span className="text-[13.5px] font-medium text-ink">{title}</span>
          {area !== undefined && <span className="text-[12px] text-muted">{area}</span>}
        </span>
        <span className="block text-[13px] leading-snug text-body">{what}</span>
      </span>
      {children}
    </li>
  );
}
