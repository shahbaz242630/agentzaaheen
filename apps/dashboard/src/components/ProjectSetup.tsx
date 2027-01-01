import { CircleCheck, Fingerprint, Plug, SquareX } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { ApiError, api, type BriefClaim, type ConnectionStatus, type ProjectSetupIn, type RoleChoice, type SetupOut, type Weekday } from "../api";
import { centsFrom, formatWhen } from "../format";
import { OUTER_SIGN_IN_ENDED, notDone } from "../outerSignIn";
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
  "setup.bad_lists": "Each list of things that may not work can hold 12 at most.",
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

// Whether a failed approval changed nothing, kept a part (the brief is kept first), or cannot be told from here.
// The server keeps nothing without a signed answer, so only once that was `sent` can something be kept.
function keptBy(failure: unknown, sent: boolean): "nothing" | "part" | "unknown" {
  if (failure instanceof ApiError && failure.code === "setup.part_done") return "part";
  if (!sent) return "nothing";
  if (!(failure instanceof ApiError)) return "unknown";
  const refused = failure.status !== null && failure.status >= 400 && failure.status < 500;
  return refused || failure.code === OUTER_SIGN_IN_ENDED ? "nothing" : "unknown";
}

const MAX_BRIEF = 4000;
const MAX_TASK = 2000;
const DEFAULT_CAP = "10";
const capWritten = (cents: number | null): string => (cents === null ? DEFAULT_CAP : String(cents / 100));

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

const EVENING = "20:00"; // the server suggests times from here on first
const APART = 20; // minutes between two starts, as the server's suggestions keep them (start_times.py)

// What each agent does unless the person says otherwise. All projects share one local model, so the server names the
// times nothing else starts at. One that reads the others' work starts last; one that waits for a task to be handed to
// it, or has nothing connected here to work on, does not start by itself.
export function firstPlans(agents: readonly PickedAgent[], setup: Pick<SetupOut, "free" | "unserved" | "latest_here">): Record<string, Plan> {
  const unserved = new Set(setup.unserved.map((u) => u.role_id));
  const alone = agents.filter((a) => a.starts !== "asked" && !unserved.has(a.id));
  const order = [...alone.filter((a) => a.starts !== "last"), ...alone.filter((a) => a.starts === "last")];
  const readers = alone.filter((a) => a.starts === "last").length;
  // The best free times, in the order of the day; the others get the next ones, for when the person ticks them.
  const best = setup.free.slice(0, order.length).sort();
  const early = best.slice(0, order.length - readers);
  let last = best.slice(order.length - readers);
  // This project's own agents may start later than that: then a free time after them, if that day has one.
  const after = [...early, setup.latest_here ?? ""].sort().at(-1) ?? "";
  if (last[0] !== undefined && last[0] <= after) {
    const later = setup.free.filter((time) => time > after).sort();
    if (later.length >= readers) last = later.slice(0, readers);
  }
  const used = [...early, ...last];
  const times = [...used, ...setup.free.filter((time) => !used.includes(time))];
  order.push(...agents.filter((a) => !alone.includes(a)));
  return Object.fromEntries(
    order.map((agent, n) => [
      agent.id,
      {
        byItself: alone.includes(agent),
        time: times[n % times.length] ?? EVENING,
        days: [...DAYS],
        task: usualTask(agent.mission).slice(0, MAX_TASK),
      },
    ]),
  );
}

interface Start {
  time: string;
  days: readonly Weekday[];
}

const DAY = 24 * 60;

function minutesOfWeek({ time, days }: Start): number[] {
  const [hours = 0, minutes = 0] = time.split(":").map(Number);
  return days.map((day) => DAYS.indexOf(day) * DAY + hours * 60 + minutes);
}

// Whether two starts come close together on any day, also over midnight.
export function tooClose(one: Start, other: Start): boolean {
  const others = minutesOfWeek(other);
  return minutesOfWeek(one).some((a) =>
    others.some((b) => {
      const apart = Math.abs(a - b);
      return Math.min(apart, 7 * DAY - apart) < APART;
    }),
  );
}

const NEEDS: Record<SetupOut["unserved"][number]["needs"], string> = {
  mailbox: "No mailbox is connected to this project, so it has nothing to work on yet. Connect one first, or tick it anyway.",
  payments:
    "No payment service is connected to this project, so it has nothing to work on yet. Connect one first, or tick it anyway.",
};

interface Props {
  slug: string;
  name: string;
  // The scout's draft: used until a person approved one.
  brief: string;
  // What the draft's sentences were read from, and which of them need a person's eye.
  claims?: readonly BriefClaim[];
  // What the scout found planned, and what it could not tell is there yet: apart from the brief's own words.
  planned?: readonly string[];
  unclear?: readonly string[];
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

const PART: Record<BriefClaim["part"], string> = {
  what: "What it is",
  problem: "Why people need it",
  who: "Who it is for",
  does: "What it does",
  planned: "Coming",
  unclear: "Not clear if it works yet",
};

const MAX_THINGS = 12;
const listed = (text: string): string[] =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line !== "");
const same = (text: string, things: readonly string[]): boolean => listed(text).join("\n") === things.join("\n");

interface ThingListProps {
  id: string;
  label: string;
  help: string;
  value: string;
  onChange: (value: string) => void;
}

function ThingList({ id, label, help, value, onChange }: ThingListProps) {
  return (
    <div className="mt-3">
      <label htmlFor={id} className="text-[13px] font-semibold text-ink">
        {label}
      </label>
      <p id={`${id}-help`} className="mb-1 text-xs text-muted">
        {help}
      </p>
      <textarea
        id={id}
        aria-describedby={`${id}-help`}
        value={value}
        maxLength={2400}
        rows={Math.min(Math.max(value.split("\n").length, 2), 8)}
        onChange={(event) => {
          onChange(event.target.value);
        }}
        className={`${FIELD} block w-full`}
      />
    </div>
  );
}

// Where the draft's sentences come from: the ones to check are always in view, the rest one click away. A quote
// shows that the words are in the repository, not that the sentence follows from them: that is for the reader.
function ClaimSources({ claims, newDraft }: { claims: readonly BriefClaim[]; newDraft: boolean }) {
  const doubtful = claims.filter((claim) => claim.check !== "");
  const others = claims.filter((claim) => claim.check === "");
  return (
    <div className="mt-2 flex flex-col gap-2 text-xs text-muted">
      {newDraft && (
        <p className="font-medium text-ink">
          These notes belong to the scout's draft. What is shown above, the brief or its lists, is not exactly the same.
        </p>
      )}
      {doubtful.length > 0 && (
        <div>
          <p className="font-medium text-ink">Check these before you approve</p>
          <ClaimList claims={doubtful} label="Sentences to check" />
        </div>
      )}
      {others.length > 0 && (
        <details>
          <summary className="cursor-pointer">Where the other sentences come from ({others.length})</summary>
          <ClaimList claims={others} label="Sentences and their sources" />
        </details>
      )}
    </div>
  );
}

function ClaimList({ claims, label }: { claims: readonly BriefClaim[]; label: string }) {
  return (
    <ul aria-label={label} className="mt-1 flex flex-col gap-1.5">
      {claims.map((claim, at) => (
        <li key={`${claim.part}-${String(at)}`} className="break-words">
          <span className="text-ink">
            {PART[claim.part]}: {claim.text}
          </span>
          {claim.check !== "" && <span className="block text-warn">Check this: {claim.check}</span>}
          <span className="block">
            “{claim.quote}” <span className="break-all">({claim.file})</span>
          </span>
        </li>
      ))}
    </ul>
  );
}

function SetupForm({ slug, name, brief, claims = [], planned = [], unclear = [], documents, agents, capMinor, busy, onApproved, setup }: Props & { setup: SetupOut }) {
  const ids = useId();
  const approved = setup.approved;
  const found = [...new Set([...(approved?.documents ?? []), ...documents])];
  const [words, setWords] = useState(approved?.brief ?? brief);
  const [coming, setComing] = useState((approved === null ? planned : (approved.planned ?? [])).join("\n"));
  const [doubtful, setDoubtful] = useState((approved === null ? unclear : (approved.unclear ?? [])).join("\n"));
  const [docs, setDocs] = useState<readonly string[]>(approved?.documents ?? documents);
  const [plans, setPlans] = useState<Record<string, Plan>>({});
  const [capText, setCapText] = useState(capWritten(capMinor));
  const mayBoard = setup.may_board && setup.claude_key;
  const [board, setBoard] = useState(mayBoard);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // What the last approval on this page saved, so the page can say so beside the button until something changes.
  const [saved, setSaved] = useState<{ form: string; agents: readonly string[]; cap: number } | null>(null);
  // A cap changed elsewhere on the page shows here too, unless the person typed another one here.
  const [capSeen, setCapSeen] = useState(capMinor);
  if (capMinor !== capSeen) {
    setCapSeen(capMinor);
    const typed = centsFrom(capText);
    if (typed === centsFrom(capWritten(capSeen)) && typed !== capMinor) setCapText(capWritten(capMinor));
    if (saved !== null && saved.cap !== capMinor) setSaved(null); // the approved cap is no longer the real one
  }
  // The brief the agents read now, and when its whole setup was approved ("unknown": an approval ended without an answer).
  const [inUse, setInUse] = useState<{ brief: string; at: string | null } | "unknown" | null>(
    approved === null ? null : { brief: approved.brief, at: approved.set_at },
  );
  const form = JSON.stringify([words.trim(), listed(coming), listed(doubtful), found.filter((path) => docs.includes(path)), plans, capText, board]);
  // The agents just set up leave the list, so only one that was not part of the approval makes it unsaved again.
  const isSaved = saved !== null && saved.form === form && agents.every((agent) => saved.agents.includes(agent.id));
  const lastAt = inUse !== null && inUse !== "unknown" ? inUse.at : null;

  const first = firstPlans(agents, setup);
  const planOf = (agent: PickedAgent): Plan => plans[agent.id] ?? (first[agent.id] as Plan);
  // What else starts close to this agent's time, in words, or null. It only advises: the person may keep the time.
  const clashOf = (agent: PickedAgent): string | null => {
    const plan = planOf(agent);
    if (!plan.byItself || whenProblem(plan.time, plan.days) !== null) return null;
    const here = agents
      .filter((other) => other.id !== agent.id)
      .map((other) => ({ title: other.title, plan: planOf(other) }))
      .filter((other) => other.plan.byItself && whenProblem(other.plan.time, other.plan.days) === null);
    const close = [
      ...here.filter((other) => tooClose(plan, other.plan)).map((other) => `${other.title} starts at ${other.plan.time}`),
      ...setup.taken.filter((start) => tooClose(plan, start)).map((start) => `other work already starts at ${start.time}`),
    ];
    if (close.length === 0) return null;
    const all = [...here.map((other) => other.plan), ...setup.taken];
    const free = setup.free.find((time) => !all.some((start) => tooClose({ time, days: plan.days }, start)));
    return `Close to something else: ${close.join(", ")}. You can keep this time; it then waits for its turn.${
      free === undefined ? "" : ` ${free} is free.`
    }`;
  };
  const early = agents.some((agent) => first[agent.id]?.byItself === true && (first[agent.id]?.time ?? EVENING) < EVENING);
  const cap = centsFrom(capText);
  const badPlan = agents
    .map((agent) => ({ agent, plan: planOf(agent) }))
    .find(({ plan }) => plan.byItself && (plan.task.trim() === "" || whenProblem(plan.time, plan.days) !== null));
  const newer = approved !== null && brief !== "" && (words !== brief || !same(coming, planned) || !same(doubtful, unclear));
  const why =
    words.trim() === ""
      ? "Write what the project is, in a few sentences."
      : Math.max(listed(coming).length, listed(doubtful).length) > MAX_THINGS
        ? `Keep each list to ${String(MAX_THINGS)} things.`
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
      ...(listed(coming).length > 0 && { planned: listed(coming) }),
      ...(listed(doubtful).length > 0 && { unclear: listed(doubtful) }),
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
    let sent = false;
    try {
      const result = await withPasskeyIfNeeded(
        () => api.approveSetup(slug, wanted),
        () => api.setupOptions(slug, wanted),
        (credential) => {
          sent = true;
          return api.approveSetup(slug, wanted, credential);
        },
      );
      setSaved({ form, agents: agents.map((agent) => agent.id), cap });
      setInUse({ brief: wanted.brief, at: result.approved?.set_at ?? null });
      onApproved(result);
    } catch (failure) {
      setProblem(said(failure));
      setSaved(null); // whatever was kept, the page can no longer say that this form is
      const kept = keptBy(failure, sent);
      if (kept !== "nothing") setInUse(kept === "part" ? { brief: wanted.brief, at: null } : "unknown");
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
          {inUse === null
            ? "Drafted by the scout. Correct anything that is wrong: every agent reads this first, once you approve it."
            : inUse === "unknown"
              ? "We could not check which brief is saved now. Approve again to be sure it is this one."
              : words.trim() === inUse.brief.trim()
                ? "The brief you approved. Every agent reads it first."
                : "Not approved yet: the agents keep reading the brief you approved before, until you approve this one."}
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
        <ThingList
          id={`${ids}-planned`}
          label="Coming, not available yet"
          help="One thing on each line. Agents never promise these."
          value={coming}
          onChange={setComing}
        />
        <ThingList
          id={`${ids}-unclear`}
          label="Not clear if it works yet"
          help="Settle each one: move it into the brief if it works, to the list above if it is only planned, or delete it. For what stays here, agents say neither that it works nor that it does not."
          value={doubtful}
          onChange={setDoubtful}
        />
        {newer && (
          <button
            type="button"
            className={`${BTN} mt-2`}
            onClick={() => {
              setWords(brief);
              setComing(planned.join("\n"));
              setDoubtful(unclear.join("\n"));
            }}
          >
            Use the scout's new draft
          </button>
        )}
        {claims.length > 0 && <ClaimSources claims={claims} newDraft={newer} />}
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
        {agents.length > 0 && (
          <p className="text-xs text-muted">
            All agents share one local model and take turns, so the suggested times are {APART} minutes apart
            and keep clear of what already starts by itself on this install.
            {early && " The evening is full, so some start earlier in the day."} You can change any of them.
          </p>
        )}
        {agents.map((agent) => (
          <AgentPlan
            key={agent.id}
            agent={agent}
            zone={setup.zone}
            plan={planOf(agent)}
            clash={clashOf(agent)}
            needs={setup.unserved.find((u) => u.role_id === agent.id)?.needs ?? null}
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
            {!board && (
              <span className="block text-xs text-muted">
                Unticked, this leaves the Board as it is. To switch it off, go to Customize, then Settings, then Board approvals.
              </span>
            )}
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
          <button type="submit" className={BTN_PRIMARY} disabled={busy || saving || isSaved || why !== null}>
            {isSaved ? <CircleCheck className="size-4" aria-hidden="true" /> : <Fingerprint className="size-4" aria-hidden="true" />}
            {saving ? "Approving…" : isSaved ? "Approved" : "Approve with Windows Hello"}
          </button>
          <p role="status" className={`min-w-60 flex-1 text-[13px] ${isSaved ? "font-medium text-ok" : "text-muted"}`}>
            {isSaved
              ? "Approved and saved. The agents read this from their next run. Change anything above to approve again."
              : (why ??
                `${lastAt === null ? "" : `Last approved ${formatWhen(lastAt, setup.zone ?? undefined)}. `}One approval for everything above. The project is switched on, and its agents start at their times.`)}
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
  clash: string | null;
  needs: keyof typeof NEEDS | null;
  onPlan: (plan: Plan) => void;
}

function AgentPlan({ agent, zone, plan, clash, needs, onPlan }: PlanProps) {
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
      {needs !== null && <p className="text-[13px] text-muted">{NEEDS[needs]}</p>}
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
          <p role="status" className="text-[13px] text-muted empty:hidden">
            {clash}
          </p>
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
