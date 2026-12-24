import { CircleCheck, Fingerprint, Plug, SquareX } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { ApiError, api, type ConnectionStatus, type ProjectSetupIn, type RoleChoice, type SetupOut, type Weekday } from "../api";
import { centsFrom } from "../format";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { DAYS, WhenFields, inOrder, whenProblem } from "./ChainScheduleControl";
import { BTN, BTN_PRIMARY, FIELD, LABEL } from "./ui/AgentsKit";

// The rest of setting a project up (migration 0078): check the scout's draft, say when each agent works, and approve
// it all with one Windows Hello touch. Nothing in the draft is used before that. The words here came from a
// repository or a model until the person approves them, so everything is plain text only.

const REASON: Record<string, string> = {
  "setup.not_allowed": "Only the owner can approve a setup with the Board on; an admin can approve one without it.",
  "setup.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "setup.bad_brief": "The brief must be 1 to 4,000 characters.",
  "setup.brief_holds_secret": "The brief holds something that looks like a key or password. Take it out first.",
  "setup.bad_documents": "One of the documents cannot be read. Untick it and try again.",
  "setup.bad_agents": "One of the agents is not in the library any more. Untick it and try again.",
  "setup.bad_schedule": "One of the schedules is not complete: it needs a time, a day and a task.",
  "setup.bad_cap": "The monthly cap must be between 0.01 and 100,000 dollars.",
  "setup.no_claude_key": "The Board needs a Claude key. Save one on Customize, or untick the Board.",
  "setup.part_done": "Only part of the setup was saved, and a new project stays off until all of it is. Press Approve again to finish.",
  "setup.store_unavailable": "The database did not answer. Is it running?",
  "setup.not_connected": "Setting a project up needs the database. Start the dashboard with --switches.",
  "registry.no_passkey": "Set up your passkey first (start the dashboard with --enrol-passkey).",
};

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code);
}

const MAX_BRIEF = 4000;
const MAX_TASK = 2000;
const DEFAULT_CAP = "10";

export interface PickedAgent {
  id: string;
  title: string;
  mission: string;
  starts?: RoleChoice["starts"];
}

interface Plan {
  byItself: boolean;
  time: string;
  days: Weekday[];
  task: string;
}

// What an agent does each time unless the person says otherwise: its own job, from the role library.
export function usualTask(mission: string): string {
  return `Do today's work for this project. Your job: ${mission.trim()} Give the finished result, ready to use.`;
}

const FIRST_START = 20 * 60; // 20:00, in minutes
const APART = 20;
const LAST_START = 23 * 60 + 40;

// What each agent does unless the person says otherwise. They share one model, so they start one after another; one
// that reads the others' work starts last, and one that waits for a task to be handed to it does not start by itself.
export function firstPlans(agents: readonly PickedAgent[]): Record<string, Plan> {
  const daily = agents.filter((a) => a.starts !== "asked");
  const order = [...daily.filter((a) => a.starts !== "last"), ...daily.filter((a) => a.starts === "last")];
  return Object.fromEntries(
    agents.map((agent) => {
      const at = Math.min(FIRST_START + Math.max(0, order.indexOf(agent)) * APART, LAST_START);
      const time = `${String(Math.floor(at / 60)).padStart(2, "0")}:${String(at % 60).padStart(2, "0")}`;
      return [
        agent.id,
        { byItself: agent.starts !== "asked", time, days: [...DAYS], task: usualTask(agent.mission).slice(0, MAX_TASK) },
      ];
    }),
  );
}

interface Props {
  slug: string;
  name: string;
  // The scout's draft: used until a person approved one.
  brief: string;
  documents: readonly string[];
  // The agents ticked above that the project does not have yet.
  agents: readonly PickedAgent[];
  // The project's monthly cap now, in cents.
  capMinor: number | null;
  busy: boolean;
  onApproved: (setup: SetupOut) => void;
}

export function ProjectSetup(props: Props) {
  const [setup, setSetup] = useState<SetupOut | "failed" | null>(null);
  const { slug } = props;
  useEffect(() => {
    let live = true;
    api.projectSetup(slug).then(
      (data) => {
        if (live) setSetup(data);
      },
      () => {
        if (live) setSetup("failed");
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  if (setup === null) return <p className="text-[13px] text-muted">Loading the setup…</p>;
  if (setup === "failed") {
    return (
      <p role="alert" className="flex items-center gap-2 text-[13px] text-alert">
        <SquareX className="size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
        Could not load the setup.
      </p>
    );
  }
  if (!setup.connected) return <p className="text-[13px] text-muted">{REASON["setup.not_connected"]}</p>;
  return <SetupForm {...props} setup={setup} />;
}

function SetupForm({ slug, name, brief, documents, agents, capMinor, busy, onApproved, setup }: Props & { setup: SetupOut }) {
  const ids = useId();
  const approved = setup.approved;
  const found = [...new Set([...(approved?.documents ?? []), ...documents])];
  const [words, setWords] = useState(approved?.brief ?? brief);
  const [docs, setDocs] = useState<readonly string[]>(approved?.documents ?? documents);
  const [plans, setPlans] = useState<Record<string, Plan>>({});
  const [capText, setCapText] = useState(capMinor === null ? DEFAULT_CAP : String(capMinor / 100));
  const mayBoard = setup.may_board && setup.claude_key;
  const [board, setBoard] = useState(mayBoard);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const first = firstPlans(agents);
  const planOf = (agent: PickedAgent): Plan => plans[agent.id] ?? (first[agent.id] as Plan);
  const cap = centsFrom(capText);
  const badPlan = agents
    .map((agent) => ({ agent, plan: planOf(agent) }))
    .find(({ plan }) => plan.byItself && (plan.task.trim() === "" || whenProblem(plan.time, plan.days) !== null));
  const why =
    words.trim() === ""
      ? "Write what the project is, in a few sentences."
      : badPlan !== undefined
        ? `${badPlan.agent.title} needs a time, a day and a task.`
        : cap === "bad" || cap === null || cap === 0
          ? "Type a monthly cap in dollars, like 20 or 12.50."
          : null;

  async function approve() {
    if (why !== null || typeof cap !== "number") return;
    const wanted: ProjectSetupIn = {
      brief: words.trim(),
      documents: found.filter((path) => docs.includes(path)),
      agents: agents.map((agent) => {
        const plan = planOf(agent);
        return {
          role_id: agent.id,
          schedule: plan.byItself ? { time: plan.time, days: inOrder(plan.days), task: plan.task.trim(), on: true } : null,
        };
      }),
      cap_minor: cap,
      board,
    };
    setSaving(true);
    setProblem(null);
    try {
      onApproved(
        await withPasskeyIfNeeded(
          () => api.approveSetup(slug, wanted),
          () => api.setupOptions(slug, wanted),
          (credential) => api.approveSetup(slug, wanted, credential),
        ),
      );
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setSaving(false);
    }
  }

  return (
    <form
      aria-label={`Set up ${name}`}
      className="flex flex-col gap-5 border-t border-line pt-4"
      onSubmit={(event) => {
        event.preventDefault();
        void approve();
      }}
    >
      <div>
        <label htmlFor={`${ids}-brief`} className="text-sm font-semibold text-ink">
          Project brief
        </label>
        <p id={`${ids}-brief-help`} className="mb-2 text-xs text-muted">
          {approved === null
            ? "Drafted by the scout. Correct anything that is wrong: every agent reads this first, once you approve it."
            : "The brief you approved. Every agent reads it first."}
        </p>
        <textarea
          id={`${ids}-brief`}
          aria-describedby={`${ids}-brief-help`}
          value={words}
          maxLength={MAX_BRIEF}
          rows={8}
          onChange={(event) => {
            setWords(event.target.value);
          }}
          className={`${FIELD} block w-full`}
        />
        {approved !== null && brief !== "" && words !== brief && (
          <button
            type="button"
            className={`${BTN} mt-2`}
            onClick={() => {
              setWords(brief);
            }}
          >
            Use the scout's new draft
          </button>
        )}
      </div>

      {found.length > 0 && (
        <fieldset>
          <legend className="text-sm font-semibold text-ink">Product documents</legend>
          <p className="mb-2 text-xs text-muted">The chat and the agents learn the product from the ticked ones.</p>
          <ul className="flex flex-col gap-1">
            {found.map((path) => (
              <li key={path}>
                <label className="flex items-start gap-2 text-[13px] break-all text-ink">
                  <input
                    type="checkbox"
                    className="mt-0.5 size-4 shrink-0 accent-brand"
                    checked={docs.includes(path)}
                    onChange={(event) => {
                      setDocs(event.target.checked ? [...docs, path] : docs.filter((d) => d !== path));
                    }}
                  />
                  {path}
                </label>
              </li>
            ))}
          </ul>
        </fieldset>
      )}

      <section aria-labelledby={`${ids}-when`} className="flex flex-col gap-3">
        <h3 id={`${ids}-when`} className="text-sm font-semibold text-ink">
          When each agent works
        </h3>
        {agents.length === 0 && (
          <p className="text-[13px] text-muted">No new agent is ticked above. The agents {name} already has stay as they are.</p>
        )}
        {agents.map((agent) => (
          <AgentPlan
            key={agent.id}
            agent={agent}
            zone={setup.zone}
            plan={planOf(agent)}
            onPlan={(plan) => {
              setPlans((now) => ({ ...now, [agent.id]: plan }));
            }}
          />
        ))}
      </section>

      <div className="flex flex-wrap items-start gap-x-8 gap-y-4">
        <div>
          <label htmlFor={`${ids}-cap`} className={`${LABEL} mb-1.5`}>
            Most it may spend a month (USD)
          </label>
          <input
            id={`${ids}-cap`}
            inputMode="decimal"
            value={capText}
            aria-invalid={cap === "bad"}
            onChange={(event) => {
              setCapText(event.target.value);
            }}
            className={`${FIELD} figure block w-40`}
          />
        </div>
        <label className="flex min-w-60 flex-1 items-start gap-2 text-[13px] text-ink">
          <input
            type="checkbox"
            className="mt-0.5 size-4 shrink-0 accent-brand"
            checked={board}
            disabled={!mayBoard}
            onChange={(event) => {
              setBoard(event.target.checked);
            }}
          />
          <span>
            The Board checks the agents' work
            <span className="block text-xs text-muted">
              {!setup.claude_key
                ? "It needs a Claude key: save one on Customize first."
                : setup.may_board
                  ? "Claude reviews each result on your own key: it sends one back twice at most, then finishes it itself. Spending, code, client emails and serious matters still come to you."
                  : "Only the owner can switch the Board on."}
            </span>
          </span>
        </label>
      </div>

      {problem !== null && (
        <p role="alert" className="flex gap-2 rounded-md border border-alert-line bg-alert-soft px-3 py-2 text-[13px] text-ink">
          <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
          {problem}
        </p>
      )}
      {setup.may_approve ? (
        <div className="flex flex-wrap items-center gap-3">
          <button type="submit" className={BTN_PRIMARY} disabled={busy || saving || why !== null}>
            <Fingerprint className="size-4" aria-hidden="true" />
            {saving ? "Approving…" : "Approve with Windows Hello"}
          </button>
          <p className="min-w-60 flex-1 text-[13px] text-muted">
            {why ?? "One approval for everything above. The project is switched on, and its agents start at their times."}
          </p>
        </div>
      ) : (
        <p className="text-[13px] text-muted">Only an owner or admin can approve a project's setup.</p>
      )}
    </form>
  );
}

interface PlanProps {
  agent: PickedAgent;
  zone: string | null;
  plan: Plan;
  onPlan: (plan: Plan) => void;
}

function AgentPlan({ agent, zone, plan, onPlan }: PlanProps) {
  const id = useId();
  return (
    <fieldset className="flex flex-col gap-3 rounded-md border border-line p-3">
      <legend className="px-1 text-[13px] font-medium text-ink">{agent.title}</legend>
      <label className="flex items-center gap-2 text-[13px] text-ink">
        <input
          type="checkbox"
          className="size-4 accent-brand"
          checked={plan.byItself}
          onChange={(event) => {
            onPlan({ ...plan, byItself: event.target.checked });
          }}
        />
        Starts by itself
      </label>
      {plan.byItself ? (
        <>
          <WhenFields
            zone={zone}
            time={plan.time}
            days={plan.days}
            onTime={(time) => {
              onPlan({ ...plan, time });
            }}
            onDays={(days) => {
              onPlan({ ...plan, days });
            }}
          />
          <div>
            <label htmlFor={id} className={`${LABEL} mb-1.5`}>
              What should {agent.title} do each time?
            </label>
            <textarea
              id={id}
              value={plan.task}
              maxLength={MAX_TASK}
              rows={3}
              onChange={(event) => {
                onPlan({ ...plan, task: event.target.value });
              }}
              className={`${FIELD} block w-full`}
            />
          </div>
        </>
      ) : (
        <p className="text-[13px] text-muted">It works only when you or a chain asks it.</p>
      )}
    </fieldset>
  );
}

interface Service {
  id: string;
  name: string;
  status: ConnectionStatus;
}

// The services code found in the repository that can be connected here, each with its state for this project.
export function ServicesFound({ slug, onConnect }: { slug: string; onConnect: (connector: string) => void }) {
  const ids = useId();
  const [services, setServices] = useState<Service[]>([]);
  useEffect(() => {
    let live = true;
    Promise.all([api.profile(slug), api.connections()]).then(
      ([profile, page]) => {
        if (!live) return;
        const used = new Set(profile.providers.map((p) => p.id));
        const here = page.projects.find((p) => p.slug === slug)?.services ?? [];
        setServices(
          here.filter((s) => used.has(s.connector)).map((s) => ({ id: s.connector, name: s.display_name, status: s.status })),
        );
      },
      () => {
        if (live) setServices([]); // the Tech stack and Customize pages say what went wrong
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  if (services.length === 0) return null;
  return (
    <section aria-labelledby={ids}>
      <h3 id={ids} className="text-sm font-semibold text-ink">
        Services this project uses
      </h3>
      <p className="mb-2 text-xs text-muted">Connect them first, so its agents can read their numbers.</p>
      <ul className="flex flex-wrap gap-2">
        {services.map((service) => (
          <li key={service.id} className="flex items-center gap-2 rounded-md border border-line bg-raised px-3 py-1.5 text-[13px] text-ink">
            {service.name}
            {service.status === "live" ? (
              <span className="flex items-center gap-1 text-muted">
                <CircleCheck className="size-4 text-ok" strokeWidth={1.8} aria-hidden="true" />
                Connected
              </span>
            ) : (
              <button
                type="button"
                className={BTN}
                aria-label={`Connect ${service.name}`}
                onClick={() => {
                  onConnect(service.id);
                }}
              >
                <Plug className="size-4" aria-hidden="true" />
                Connect
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
