import { ArrowDown, ArrowUp, Fingerprint, Pause, Play, Plus, SquareX, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import {
  ApiError,
  api,
  type AgentOut,
  type ChainIn,
  type ChainOut,
  type ChainRun,
  type ChainSchedule,
  type ChainsOut,
  type ReviewOut,
} from "../api";
import { ago } from "../format";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { DECISION, VERDICT } from "./ChainResultsPanel";
import { ChainScheduleControl, scheduleWords } from "./ChainScheduleControl";
import { BTN, BTN_PRIMARY, FIELD, LABEL } from "./ui/AgentsKit";

// What the server's chain codes mean, in plain words (ADR-049 slice b).
const REASON: Record<string, string> = {
  "chain.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "chain.not_allowed": "You can look at chains here, but only an owner or admin can change or run them.",
  "chain.bad_name": 'A chain\'s name must be 1 to 80 letters or signs, with no "/".',
  "chain.bad_task": "The task must be 1 to 2,000 characters.",
  "chain.bad_steps": "A chain needs 2 to 5 agents, each one only once.",
  "chain.unknown_agent": "One of those agents is not in this project any more.",
  "chain.busy": "This chain is running now. Wait for it to finish, then try again.",
  "chain.changed": "This chain was changed somewhere else. Look at it again, then try once more.",
  "chain.not_on": "This chain is paused. Resume it first.",
  "chain.paused": "This chain is paused. Resume it first.",
  "chain.not_paused": "This chain is not paused.",
  "chain.removed": "This chain was removed.",
  "chain.unknown": "That chain is not there any more.",
  "chain.bad_schedule": "A schedule needs a time of day and at least one day ticked.",
  "chain.not_connected": "Chains need the database. Start the dashboard with --switches.",
  "chain.store_unavailable": "The database did not answer. Is it running?",
  "run.agent_off": "An agent in this chain is switched off. Switch it on first.",
  "ask.busy": "The first agent is busy with another task. Try again when it is done.",
  "ask.no_model": "The first agent has no model to work with right now.",
  "registry.no_passkey": "Set up your passkey first (start the dashboard with --enrol-passkey).",
};

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  if (code === null) return "That did not work. Please try again.";
  return REASON[code] ?? notDone(code, `That did not work (${code}). Please try again.`);
}

const MIN_STEPS = 2;
const MAX_STEPS = 5;
const MAX_NAME = 80;
const MAX_TASK = 2000;
const TASK_SHORT = 160;
const POLL_MS = 10_000;

// Why the form can't be saved yet, in words, or null when it can (the server checks again).
function notReady(chain: ChainIn): string | null {
  const name = chain.name;
  if (name.length === 0) return "Give the chain a name.";
  // eslint-disable-next-line no-control-regex
  if (name.length > MAX_NAME || name.includes("/") || /[\u0000-\u001f\u007f]/.test(name)) {
    return REASON["chain.bad_name"] ?? null;
  }
  if (chain.task.length === 0) return "Write the task for step 1.";
  if (chain.task.length > MAX_TASK) return REASON["chain.bad_task"] ?? null;
  if (chain.steps.length < MIN_STEPS) return "Pick at least 2 agents.";
  return null;
}

function lastRunWords(run: ChainRun | null, now?: Date): string {
  if (run === null) return "Never run";
  const when = ago(run.at, now);
  if (run.state === "running") return `Last run: running at step ${String(run.step)} · ${when}`;
  if (run.state === "finished") return `Last run: finished · ${when}`;
  return `Last run: stopped at step ${String(run.step)} · ${when}`;
}

// The Board reviewer's note on the last finished run, in one line (ADR-049 slice d): "Last review: Ready ·
// Accepted — its summary", or our own words for why it was not reviewed. The decision comes before the summary
// so a long summary cut short never hides it. The summary is a model's words: plain text only. The whole note,
// and accepting or setting aside the result, are on the Proposals tab.
export function lastReviewWords(review: ReviewOut): string {
  const decided = review.decision === null ? "" : ` · ${DECISION[review.decision]}`;
  if (review.verdict === null) return `Last review: ${review.reason ?? "Not reviewed."}${decided}`;
  const summary = review.summary === null ? "" : ` — ${review.summary}`;
  return `Last review: ${VERDICT[review.verdict]}${decided}${summary}`;
}

type Load = { state: "loading" } | { state: "ready"; data: ChainsOut } | { state: "failed" };
type Editing = { kind: "new" } | { kind: "edit"; chain: ChainOut } | null;

interface Props {
  slug: string;
  agents: AgentOut[];
  // How often the list looks again while a chain runs (tests make it short).
  pollMs?: number;
  // Told each time the list was read again (on that same poll while a chain runs, and after Run now), so the
  // agent cards' small status (Working / Finished / Could not finish) is read again with it.
  onRefresh?: () => void;
}

// Agent chains (ADR-049 slice b, F22 decision 8): under the agents grid, each chain as "A → B → C" with its
// state and last run, and a form for a new one. Create, edit, resume and remove ask Windows Hello to sign that
// exact change; pause and run never do. A chain's name and task are the person's words: plain text only.
export function ChainsSection({ slug, agents, pollMs = POLL_MS, onRefresh }: Props) {
  const [loaded, setLoaded] = useState<Load>({ state: "loading" });
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [editing, setEditing] = useState<Editing>(null);
  const refreshed = useRef(onRefresh);
  useEffect(() => {
    refreshed.current = onRefresh;
  }, [onRefresh]);

  const reload = useCallback(async () => {
    try {
      setLoaded({ state: "ready", data: await api.chains(slug) });
    } catch {
      // Keep what is shown; the next look or change tries again.
    }
    refreshed.current?.();
  }, [slug]);

  useEffect(() => {
    let live = true;
    api.chains(slug).then(
      (data) => {
        if (live) setLoaded({ state: "ready", data });
      },
      () => {
        if (live) setLoaded({ state: "failed" });
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  const running = loaded.state === "ready" && loaded.data.chains.some((c) => c.last_run?.state === "running");
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => void reload(), pollMs);
    return () => {
      window.clearInterval(timer);
    };
  }, [running, reload, pollMs]);

  // One change: on success the server's list replaces ours; on failure it says why in words.
  async function act(change: () => Promise<ChainsOut>, done: string): Promise<boolean> {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      setLoaded({ state: "ready", data: await change() });
      setNote(done);
      return true;
    } catch (failure) {
      setProblem(said(failure));
      void reload();
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function run(chain: ChainOut) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      await api.runChain(slug, chain.id);
      setNote(`Started: step 1 is with ${chain.steps[0]?.title ?? "the first agent"}.`);
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
    await reload();
  }

  const save = async (chain: ChainIn) => {
    const now = editing;
    if (now === null) return;
    const saved =
      now.kind === "new"
        ? await act(
            () =>
              withPasskeyIfNeeded(
                () => api.createChain(slug, chain),
                () => api.chainOptions(slug, "create", undefined, chain),
                (credential) => api.createChain(slug, chain, credential),
              ),
            `Saved ${chain.name}.`,
          )
        : await act(
            () =>
              withPasskeyIfNeeded(
                () => api.editChain(slug, now.chain.id, chain),
                () => api.chainOptions(slug, "edit", now.chain.id, chain),
                (credential) => api.editChain(slug, now.chain.id, chain, credential),
              ),
            `Saved ${chain.name}.`,
          );
    if (saved) setEditing(null);
  };

  const resume = (chain: ChainOut) =>
    act(
      () =>
        withPasskeyIfNeeded(
          () => api.resumeChain(slug, chain.id),
          () => api.chainOptions(slug, "resume", chain.id),
          (credential) => api.resumeChain(slug, chain.id, credential),
        ),
      `${chain.name} is on again.`,
    );
  const remove = (chain: ChainOut) =>
    act(
      () =>
        withPasskeyIfNeeded(
          () => api.removeChain(slug, chain.id),
          () => api.chainOptions(slug, "remove", chain.id),
          (credential) => api.removeChain(slug, chain.id, credential),
        ),
      `Removed ${chain.name}.`,
    );
  // Set (or, with null, clear) when a chain starts on its own: signed for exactly that time and those days.
  const schedule = (chain: ChainOut, wanted: ChainSchedule | null) =>
    act(
      () =>
        withPasskeyIfNeeded(
          () => api.setChainSchedule(slug, chain.id, wanted),
          () => api.chainScheduleOptions(slug, chain.id, wanted),
          (credential) => api.setChainSchedule(slug, chain.id, wanted, credential),
        ),
      wanted === null
        ? `${chain.name} has no schedule now.`
        : `${chain.name}: ${scheduleWords(wanted, loaded.state === "ready" ? loaded.data.zone : null)}.`,
    );

  if (loaded.state !== "ready" || !loaded.data.connected) return null;
  const chains = loaded.data.chains;
  const enough = agents.length >= MIN_STEPS;
  // Only the buttons this person's role can use (a viewer sees none); the server checks each again.
  const may: May = { run: loaded.data.may_run, pause: loaded.data.may_pause, change: loaded.data.may_change };

  return (
    <section aria-labelledby="chain-list" className="rounded-lg border border-line bg-panel shadow-panel">
      <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
        <div className="min-w-0 flex-1">
          <h2 id="chain-list" className="text-[14.5px] font-semibold tracking-[-0.015em] text-ink">
            Chains
          </h2>
          <p className="text-[12.5px] text-muted">
            Agents that work one after another: when one finishes, the next one starts with its answer.
          </p>
        </div>
        {may.change && enough && editing === null && (
          <button
            type="button"
            className={BTN}
            disabled={busy}
            onClick={() => {
              setNote(null);
              setProblem(null);
              setEditing({ kind: "new" });
            }}
          >
            <Plus className="size-4" strokeWidth={1.8} aria-hidden="true" />
            New chain
          </button>
        )}
      </header>

      <div className="flex flex-col gap-3 px-4 py-3">
        {problem !== null && (
          <p role="alert" className="flex gap-2 rounded-lg border border-alert-line bg-alert-soft px-4 py-2.5 text-[13px] text-ink">
            <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
            {problem}
          </p>
        )}
        <p role="status" className={note === null ? "sr-only" : "text-[13px] text-ok"}>
          {note}
        </p>

        {may.change && !enough && (
          <p className="text-[13px] text-muted">A chain needs at least 2 agents in this project. Add another agent above first.</p>
        )}

        {editing !== null && (
          <ChainForm
            agents={agents}
            start={editing.kind === "edit" ? editing.chain : undefined}
            busy={busy}
            onSave={(chain) => void save(chain)}
            onCancel={() => {
              setEditing(null);
            }}
          />
        )}

        {chains.length === 0 ? (
          editing === null && <p className="text-[13px] text-muted">No chains yet.</p>
        ) : (
          <ul aria-label="Chains in this project" className="flex flex-col gap-2.5">
            {chains.map((chain) => (
              <li key={chain.id}>
                <ChainRow
                  chain={chain}
                  zone={loaded.data.zone}
                  may={may}
                  busy={busy}
                  onSchedule={(wanted) => schedule(chain, wanted)}
                  onRun={() => void run(chain)}
                  onPause={() => void act(() => api.pauseChain(slug, chain.id), `${chain.name} is paused.`)}
                  onResume={() => void resume(chain)}
                  onRemove={() => void remove(chain)}
                  onEdit={() => {
                    setNote(null);
                    setProblem(null);
                    setEditing({ kind: "edit", chain });
                  }}
                />
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

// What the person may press on the chains (from the list's may_* flags).
interface May {
  run: boolean;
  pause: boolean;
  change: boolean;
}

interface RowProps {
  chain: ChainOut;
  zone: string | null;
  may: May;
  busy: boolean;
  onSchedule: (schedule: ChainSchedule | null) => Promise<boolean>;
  onRun: () => void;
  onPause: () => void;
  onResume: () => void;
  onRemove: () => void;
  onEdit: () => void;
}

function ChainRow({ chain, zone, may, busy, onSchedule, onRun, onPause, onResume, onRemove, onEdit }: RowProps) {
  const heading = useId();
  const [whole, setWhole] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const on = chain.state === "on";
  const long = chain.task.length > TASK_SHORT;
  return (
    <article aria-labelledby={heading} className="flex flex-col gap-1.5 rounded-md border border-line bg-well px-3.5 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id={heading} className="min-w-0 text-[14px] font-semibold text-ink">
          {chain.name}
        </h3>
        <span className="inline-flex items-center gap-1.5 text-[12px] text-body">
          <span aria-hidden="true" className={`size-2 rounded-full ${on ? "bg-ok" : "bg-faint"}`} />
          {on ? "On" : "Paused"}
        </span>
        <span className="ml-auto text-[12px] text-muted">{lastRunWords(chain.last_run)}</span>
      </div>
      <p className="text-[13px] text-body">{chain.steps.map((s) => s.title).join(" → ")}</p>
      {chain.last_review !== null && (
        <p className="line-clamp-2 text-[12.5px] text-muted" title={lastReviewWords(chain.last_review)}>
          {lastReviewWords(chain.last_review)}
        </p>
      )}
      <p className={`text-[12.5px] whitespace-pre-wrap text-muted ${long && !whole ? "line-clamp-2" : ""}`}>
        <span className="font-medium text-body">Task: </span>
        <span>{chain.task}</span>
      </p>
      {long && (
        <button
          type="button"
          className="self-start text-[12px] font-medium text-brand underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-brand"
          aria-expanded={whole}
          onClick={() => {
            setWhole((was) => !was);
          }}
        >
          {whole ? "Show less" : "Show the whole task"}
        </button>
      )}
      <ChainScheduleControl
        name={chain.name}
        schedule={chain.schedule}
        zone={zone}
        mayChange={may.change}
        busy={busy}
        onSave={(wanted) => onSchedule(wanted)}
        onClear={() => onSchedule(null)}
      />
      {confirming ? (
        <div role="group" aria-label={`Remove ${chain.name}?`} className="mt-1 flex flex-col gap-2 rounded-md border border-line bg-panel p-3">
          <p className="text-[13px] text-ink">Remove {chain.name}? It stops for good. Removing asks Windows Hello.</p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={BTN_PRIMARY}
              disabled={busy}
              onClick={() => {
                setConfirming(false);
                onRemove();
              }}
            >
              <Fingerprint className="size-4" aria-hidden="true" />
              Remove with Windows Hello
            </button>
            <button
              type="button"
              className={BTN}
              onClick={() => {
                setConfirming(false);
              }}
            >
              Keep it
            </button>
          </div>
        </div>
      ) : (
        (may.run || may.pause || may.change) && (
          <div className="mt-1 flex flex-wrap gap-2">
            {on && may.run && (
              <button type="button" className={BTN_PRIMARY} disabled={busy} aria-label={`Run now: ${chain.name}`} onClick={onRun}>
                <Play className="size-4" aria-hidden="true" />
                Run now
              </button>
            )}
            {on && may.pause && (
              <button type="button" className={BTN} disabled={busy} aria-label={`Pause: ${chain.name}`} onClick={onPause}>
                <Pause className="size-4" aria-hidden="true" />
                Pause
              </button>
            )}
            {!on && may.change && (
              <button type="button" className={BTN} disabled={busy} aria-label={`Resume: ${chain.name}`} onClick={onResume}>
                <Fingerprint className="size-4" aria-hidden="true" />
                Resume
              </button>
            )}
            {may.change && (
              <>
                <button type="button" className={BTN} disabled={busy} aria-label={`Edit: ${chain.name}`} onClick={onEdit}>
                  Edit
                </button>
                <button
                  type="button"
                  className={BTN}
                  disabled={busy}
                  aria-label={`Remove: ${chain.name}`}
                  onClick={() => {
                    setConfirming(true);
                  }}
                >
                  <Trash2 className="size-4" aria-hidden="true" />
                  Remove
                </button>
              </>
            )}
          </div>
        )
      )}
    </article>
  );
}

interface FormProps {
  agents: AgentOut[];
  start: ChainOut | undefined;
  busy: boolean;
  onSave: (chain: ChainIn) => void;
  onCancel: () => void;
}

// A new chain, or one being changed: its name, the task for step 1, and 2-5 of this project's agents in order.
function ChainForm({ agents, start, busy, onSave, onCancel }: FormProps) {
  const ids = useId();
  const [name, setName] = useState(start?.name ?? "");
  const [task, setTask] = useState(start?.task ?? "");
  const [steps, setSteps] = useState<string[]>(start?.steps.map((s) => s.agent_id) ?? []);
  const [adding, setAdding] = useState("");
  const titles = new Map<string, string>([
    ...(start?.steps.map((s) => [s.agent_id, s.title] as [string, string]) ?? []),
    ...agents.map((a) => [a.id, a.title] as [string, string]),
  ]);
  const title = (id: string) => titles.get(id) ?? "an agent no longer here";
  const free = agents.filter((a) => !steps.includes(a.id));
  const chain: ChainIn = { name: name.trim(), task: task.trim(), steps };
  const why = notReady(chain);

  const move = (at: number, by: -1 | 1) => {
    setSteps((was) => {
      const next = [...was];
      const [one] = next.splice(at, 1);
      if (one !== undefined) next.splice(at + by, 0, one);
      return next;
    });
  };

  return (
    <form
      aria-label={start === undefined ? "New chain" : `Change ${start.name}`}
      className="flex flex-col gap-3 rounded-md border border-line bg-well p-3.5"
      onSubmit={(event) => {
        event.preventDefault();
        if (why === null) onSave(chain);
      }}
    >
      <h3 className="text-[13.5px] font-semibold text-ink">{start === undefined ? "New chain" : `Change ${start.name}`}</h3>
      <div>
        <label htmlFor={`${ids}-name`} className={`${LABEL} mb-1.5`}>
          Name
        </label>
        <input
          id={`${ids}-name`}
          value={name}
          maxLength={MAX_NAME}
          placeholder="Morning news"
          onChange={(event) => {
            setName(event.target.value);
          }}
          className={`${FIELD} block w-full`}
        />
      </div>
      <div>
        <label htmlFor={`${ids}-task`} className={`${LABEL} mb-1.5`}>
          Task for step 1
        </label>
        <textarea
          id={`${ids}-task`}
          value={task}
          maxLength={MAX_TASK}
          rows={3}
          onChange={(event) => {
            setTask(event.target.value);
          }}
          className={`${FIELD} block w-full`}
        />
      </div>
      <div className="flex flex-col gap-2">
        <span className={LABEL}>
          Agents, in order ({String(steps.length)} of {String(MIN_STEPS)} to {String(MAX_STEPS)})
        </span>
        {steps.length > 0 && (
          <ol aria-label="Steps" className="flex flex-col gap-1.5">
            {steps.map((id, at) => (
              <li key={id} className="flex flex-wrap items-center gap-2 rounded-md border border-line bg-panel px-3 py-1.5 text-[13px] text-ink">
                <span className="figure w-5 text-muted">{String(at + 1)}.</span>
                <span className="min-w-0 flex-1">{title(id)}</span>
                <button
                  type="button"
                  className={BTN}
                  disabled={at === 0}
                  aria-label={`Move ${title(id)} up`}
                  onClick={() => {
                    move(at, -1);
                  }}
                >
                  <ArrowUp className="size-4" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  className={BTN}
                  disabled={at === steps.length - 1}
                  aria-label={`Move ${title(id)} down`}
                  onClick={() => {
                    move(at, 1);
                  }}
                >
                  <ArrowDown className="size-4" aria-hidden="true" />
                </button>
                <button
                  type="button"
                  className={BTN}
                  aria-label={`Take ${title(id)} out`}
                  onClick={() => {
                    setSteps((was) => was.filter((s) => s !== id));
                  }}
                >
                  <X className="size-4" aria-hidden="true" />
                </button>
              </li>
            ))}
          </ol>
        )}
        {steps.length < MAX_STEPS && free.length > 0 && (
          <div className="flex flex-wrap items-end gap-2">
            <label htmlFor={`${ids}-add`} className={`${LABEL} min-w-0 flex-1`}>
              Add a step
              <select
                id={`${ids}-add`}
                value={adding}
                onChange={(event) => {
                  setAdding(event.target.value);
                }}
                className={`${FIELD} mt-1.5 block w-full`}
              >
                <option value="">Choose an agent…</option>
                {free.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.title}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className={BTN}
              disabled={!free.some((a) => a.id === adding)}
              onClick={() => {
                setSteps((was) => [...was, adding]);
                setAdding("");
              }}
            >
              <Plus className="size-4" aria-hidden="true" />
              Add step
            </button>
          </div>
        )}
      </div>
      {why !== null && <p className="text-[12.5px] text-muted">{why}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={BTN_PRIMARY} disabled={busy || why !== null}>
          <Fingerprint className="size-4" aria-hidden="true" />
          Save with Windows Hello
        </button>
        <button type="button" className={BTN} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
