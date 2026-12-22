import { SquareX } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type BoardApprovals, type ProjectSummary } from "../api";
import { notDone } from "../outerSignIn";
import { PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { OnOffSwitch } from "./ui/AgentsKit";
import { Panel } from "./ui/Panel";

// Board approvals (ADR-051 slices 1 and 2), in Customize → Settings: one card per project with its switch. When on, the
// Board (Claude, on the owner's own key) accepts a chain result by itself or sends it back for fixes, but only when code says it may; all
// else still waits for a person. Switching on is the owner's and asks Windows Hello; switching off is one click.

export const BOARD_REASON: Record<string, string> = {
  "board.not_allowed": "Only the owner can switch the Board on; an owner or admin can switch it off.",
  "board.needs_passkey": "Confirm with your passkey to switch the Board on.",
  "board.passkey_failed": "The passkey check did not pass. Try again.",
  "board.no_claude_key": "Save a Claude key first: the Board uses your own key.",
  "board.bad_cap": "The daily limit must be between 0 and 200.",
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

  async function flip(current: BoardApprovals) {
    const change = { on: !current.on };
    setBusy(true);
    setProblem(null);
    try {
      setState(
        change.on
          ? await withPasskeyIfNeeded(
              () => api.setBoardApprovals(slug, change),
              () => api.boardApprovalsOptions(slug, change),
              (credential) => api.setBoardApprovals(slug, change, credential),
            )
          : await api.setBoardApprovals(slug, change),
      );
    } catch (failure) {
      setProblem(said(failure));
      if (failure instanceof ApiError && failure.code === "board.changed_meanwhile") {
        api.boardApprovals(slug).then(setState, () => {
          // Keep what is shown; the next look tries again.
        });
      }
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
          the Board sends the result back to its agent to fix, twice at most. Everything else still waits for you.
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
                onToggle={() => void flip(state)}
              />
              <span className="text-xs text-muted">
                Up to {state.daily_cap} a day; {state.accepted_today} today.
              </span>
            </div>
            {blocked !== null && <p className="text-xs text-muted">{blocked}</p>}
            {state.on && !state.may_switch_off && (
              <p className="text-xs text-muted">Only an owner or admin can switch it off.</p>
            )}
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
