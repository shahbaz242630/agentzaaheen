import { SquareX } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { ApiError, api, type BoardApprovals, type BoardSwitch, type ProjectSummary } from "../api";
import { notDone } from "../outerSignIn";
import { PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { OnOffSwitch } from "./ui/AgentsKit";
import { BUTTON, FIELD } from "./ui/controlStyles";
import { Panel } from "./ui/Panel";

// Board approvals (ADR-051 slices 1 and 2), in Customize → Settings: one card per project with its switch. When on, the
// Board (Claude, on the owner's own key) accepts a chain result by itself or sends it back for fixes, but only when code says it may; all
// else still waits for a person. Switching on, a higher daily limit or a kind of work put back is the owner's and
// asks Windows Hello; switching off, a lower limit or a kind taken off is one click (slice 3).

const MAX_DAILY_LIMIT = 200;
const KIND_NAME: Record<string, string> = {
  chain_result: "Chain results",
  agent_result: "Agents' scheduled results",
};

export const BOARD_REASON: Record<string, string> = {
  "board.not_allowed": "Only the owner can let the Board do more; an owner or admin can let it do less.",
  "board.needs_passkey": "Confirm with your passkey to make this change.",
  "board.passkey_failed": "The passkey check did not pass. Try again.",
  "board.no_claude_key": "Save a Claude key first: the Board uses your own key.",
  "board.bad_cap": "The daily limit must be between 0 and 200.",
  "board.unknown_kind": "The Board cannot decide that kind of work.",
  "board.changed_meanwhile": "Someone changed this a moment ago. Look again.",
  "board.store_unavailable": "The database did not answer. Is it running?",
  "board.read_only": "Board approvals need the database. Start the dashboard with --switches.",
};
const PROBLEM: Record<PasskeyProblem["reason"], string> = {
  unsupported: "This browser can't use Windows Hello here. Use Edge or Chrome.",
  wrong_address: "Open the dashboard at http://localhost to use Windows Hello.",
  cancelled: "Windows Hello was closed, so nothing changed.",
};

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && BOARD_REASON[code]) ?? notDone(code);
}

// "This week: 3 closed by the Board, 1 by people, 2 waiting · 75% closed without a person".
export function weekWords(week: BoardApprovals["week"]): string {
  const counts = `This week: ${String(week.by_board)} closed by the Board, ${String(week.by_people)} by people, ${String(week.waiting)} waiting`;
  if (week.share_without_person === null) return counts;
  return `${counts} · ${String(Math.round(week.share_without_person * 100))}% closed without a person`;
}

// Why the switch cannot be turned on, or null when it can.
export function whyNotOn(state: BoardApprovals): string | null {
  if (!state.claude_key) return "Save a Claude key first (Customize → Keys).";
  if (!state.may_switch_on) return "Only the owner can switch the Board on.";
  return null;
}

// Why this daily limit cannot be saved, "" when there is nothing to save, or null when it can.
export function whyNotLimit(state: BoardApprovals, text: string): string | null {
  const limit = Number(text);
  if (!/^\d+$/.test(text.trim()) || limit > MAX_DAILY_LIMIT) return `Enter a whole number from 0 to ${String(MAX_DAILY_LIMIT)}.`;
  if (limit === state.daily_cap) return "";
  if (limit > state.daily_cap) return state.may_raise_cap ? null : "Only the owner can raise the limit.";
  return state.may_lower_cap ? null : "Only an owner or admin can lower the limit.";
}

export function BoardApprovalsPanel() {
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let live = true;
    api.projects().then(
      (found) => {
        if (live) setProjects(found);
      },
      () => {
        if (live) setFailed(true);
      },
    );
    return () => {
      live = false;
    };
  }, []);

  return (
    <div className="flex flex-col gap-4">
      {failed && <p className="text-[13px] text-muted">The projects could not be loaded. Reload the page to try again.</p>}
      {!failed && projects === null && <p className="text-[13px] text-muted">Loading projects…</p>}
      {projects?.length === 0 && <p className="text-[13px] text-muted">No projects yet.</p>}
      {projects?.map((project) => <BoardApprovalsCard key={project.id} slug={project.id} name={project.name} />)}
    </div>
  );
}

interface CardProps {
  slug: string;
  name: string;
}

export function BoardApprovalsCard({ slug, name }: CardProps) {
  const [state, setState] = useState<BoardApprovals | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api.boardApprovals(slug).then(
      (found) => {
        if (live) setState(found);
      },
      (failure: unknown) => {
        if (live) setProblem(said(failure));
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  async function save(change: BoardSwitch) {
    setBusy(true);
    setProblem(null);
    try {
      setState(
        await withPasskeyIfNeeded(
          () => api.setBoardApprovals(slug, change),
          () => api.boardApprovalsOptions(slug, change),
          (credential) => api.setBoardApprovals(slug, change, credential),
        ),
      );
      return true;
    } catch (failure) {
      setProblem(said(failure));
      if (failure instanceof ApiError && failure.code === "board.changed_meanwhile") {
        api.boardApprovals(slug).then(setState, () => {
          // Keep what is shown; the next look tries again.
        });
      }
      return false;
    } finally {
      setBusy(false);
    }
  }

  const blocked = state === null ? null : state.on ? null : whyNotOn(state);
  const locked = state === null || busy || (state.on ? !state.may_switch_off : blocked !== null);

  return (
    <Panel title="Board approvals" meta={name} headingLevel={3} bodyClassName="">
      <div className="flex flex-col gap-2.5 px-4 py-3">
        <p className="text-[13px] text-body">
          When on, the Board (Claude, on your own key) accepts a chain result by itself only when its reviewer said
          Ready with no points, it holds no customer data, and every check passed. When the reviewer said Needs changes,
          the Board sends the result back to its agent to fix, twice at most. A scheduled agent's result that still is
          not right the Board then finishes itself, once. Everything else still waits for you.
        </p>
        {problem !== null && (
          <p role="alert" className="flex gap-2 rounded-md border border-alert-line bg-alert-soft px-3 py-2 text-[13px] text-ink">
            <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
            {problem}
          </p>
        )}
        {state === null && problem === null && <p className="text-[13px] text-muted">Loading…</p>}
        {state !== null && (
          <>
            <div className="flex flex-wrap items-center gap-3">
              <OnOffSwitch
                on={state.on}
                label={`Board approvals for ${name}`}
                text="Board approvals"
                disabled={locked}
                onToggle={() => void save({ on: !state.on })}
              />
              <span className="text-xs text-muted">
                Up to {state.daily_cap} a day; {state.accepted_today} today.
              </span>
            </div>
            {blocked !== null && <p className="text-xs text-muted">{blocked}</p>}
            {state.on && !state.may_switch_off && (
              <p className="text-xs text-muted">Only an owner or admin can switch it off.</p>
            )}
            <DailyLimit state={state} name={name} busy={busy} onSave={(limit) => save({ daily_cap: limit })} />
            <div className="flex flex-col gap-1">
              <p className="text-xs text-muted">What the Board may decide</p>
              {state.kinds.map(({ kind, on }) => (
                <OnOffSwitch
                  key={kind}
                  on={on}
                  label={`The Board may decide ${kindName(kind).toLowerCase()} for ${name}`}
                  text={kindName(kind)}
                  disabled={busy || !(on ? state.may_take_kind_off : state.may_put_kind_back)}
                  onToggle={() => void save({ kinds: { [kind]: !on } })}
                />
              ))}
              {state.kinds.some(({ on }) => !on) && !state.may_put_kind_back && (
                <p className="text-xs text-muted">Only the owner can put a kind of work back.</p>
              )}
            </div>
            <p className="text-[13px] text-body">{weekWords(state.week)}</p>
            <p className="text-[13px] text-body">
              Email replies decided by people this week: {state.week.email_replies_by_people}
            </p>
            {state.changed_at !== null && (
              <p className="text-xs text-muted">Last changed {new Date(state.changed_at).toLocaleString()}.</p>
            )}
          </>
        )}
      </div>
    </Panel>
  );
}

function kindName(kind: string): string {
  return KIND_NAME[kind] ?? kind.replaceAll("_", " ");
}

interface LimitProps {
  state: BoardApprovals;
  name: string;
  busy: boolean;
  onSave: (limit: number) => Promise<boolean>;
}

// The daily limit as a small form: what is typed stays until it is saved.
function DailyLimit({ state, name, busy, onSave }: LimitProps) {
  const id = useId();
  const [typed, setTyped] = useState<string | null>(null);
  const text = typed ?? String(state.daily_cap);
  const why = whyNotLimit(state, text);
  const mayChange = state.may_raise_cap || state.may_lower_cap;

  async function submit() {
    if (why === null && !busy && (await onSave(Number(text)))) setTyped(null);
  }

  return (
    <form
      noValidate
      className="flex flex-col gap-1"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <label htmlFor={id} className="text-xs text-muted">
        Daily limit
      </label>
      <div className="flex items-center gap-2">
        <span className="w-24">
          <input
            id={id}
            type="number"
            inputMode="numeric"
            min={0}
            max={MAX_DAILY_LIMIT}
            step={1}
            className={FIELD}
            value={text}
            disabled={busy || !mayChange}
            aria-label={`Daily limit for ${name}`}
            aria-describedby={`${id}-hint`}
            onChange={(event) => {
              setTyped(event.target.value);
            }}
          />
        </span>
        <button type="submit" className={BUTTON} disabled={busy || why !== null} aria-label={`Save the daily limit for ${name}`}>
          Save
        </button>
      </div>
      <p id={`${id}-hint`} className="text-xs text-muted">
        {mayChange
          ? why || "Raising it asks for the owner's passkey; lowering it is saved at once."
          : "Only an owner or admin can change the limit."}
      </p>
    </form>
  );
}
