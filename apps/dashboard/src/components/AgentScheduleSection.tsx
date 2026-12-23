import { CalendarClock, Fingerprint, SquareX, TriangleAlert } from "lucide-react";
import { useId, useState } from "react";

import { ApiError, api, type AgentOut, type AgentSchedule, type AgentScheduleIn, type AgentSchedulesOut, type Weekday } from "../api";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { DAYS, WhenFields, dayWords, inOrder, whenProblem } from "./ChainScheduleControl";
import { BTN, BTN_PRIMARY, FIELD, LABEL } from "./ui/AgentsKit";

// When one agent starts by itself (migration 0077): "Every day at 20:00", its standing task, and an editor. At that
// time the agent gets the task as if it was given by hand, so its switches, caps and tools still decide what it may
// do. Saving, turning off and turning on each ask Windows Hello to sign exactly that. The task is the person's own
// words: plain text only. The time is in the tenant's time zone, the settings' one.

const REASON: Record<string, string> = {
  "agent_schedule.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "agent_schedule.not_allowed": "Only an owner or admin can change when an agent starts.",
  "agent_schedule.bad_time": "Pick a time of day and tick at least one day.",
  "agent_schedule.bad_task": "The task must be 1 to 2,000 characters.",
  "agent_schedule.unknown_agent": "That agent is not in this project.",
  "agent_schedule.not_connected": "Schedules need the database. Start the dashboard with --switches.",
  "agent_schedule.store_unavailable": "The database did not answer. Is it running?",
  "registry.no_passkey": "Set up your passkey first (start the dashboard with --enrol-passkey).",
};

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code);
}

const MAX_TASK = 2000;

// "Every day at 20:00" or "Mon-Fri at 06:00".
export function agentScheduleWords({ time, days }: { time: string; days: readonly Weekday[] }): string {
  return `${days.length === DAYS.length ? "Every day" : dayWords(days)} at ${time}`;
}

// Why a schedule that is on would not start the agent now, or null.
function heldBack(agent: AgentOut): string | null {
  if (!agent.enabled) return "This agent is switched off, so it will not start. Switch it on first.";
  if (agent.cap_minor === null) return "This agent has no monthly cap, so it will not start. Set one in Settings, below.";
  return null;
}

interface Props {
  slug: string;
  agent: AgentOut;
  // The workspace's schedules, or "failed" when they could not be read.
  schedules: AgentSchedulesOut | "failed";
  onSaved: (schedules: AgentSchedulesOut) => void;
}

export function AgentScheduleSection({ slug, agent, schedules, onSaved }: Props) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  if (schedules !== "failed" && !schedules.connected) return null;
  const kept = schedules === "failed" ? undefined : schedules.schedules.find((s) => s.agent_id === agent.id);
  const zone = schedules === "failed" ? null : schedules.zone;

  async function save(wanted: AgentScheduleIn) {
    setBusy(true);
    setProblem(null);
    try {
      onSaved(
        await withPasskeyIfNeeded(
          () => api.setAgentSchedule(slug, agent.id, wanted),
          () => api.agentScheduleOptions(slug, agent.id, wanted),
          (credential) => api.setAgentSchedule(slug, agent.id, wanted, credential),
        ),
      );
      setEditing(false);
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  const held = kept?.on === true ? heldBack(agent) : null;
  return (
    <section aria-label={`${agent.title} schedule`} className="flex flex-col gap-2.5 rounded-lg border border-line bg-panel p-4 shadow-panel">
      <div className="flex flex-wrap items-center gap-2">
        <CalendarClock className="size-4 shrink-0 text-muted" strokeWidth={1.8} aria-hidden="true" />
        <h3 className="text-[13.5px] font-medium text-ink">Schedule</h3>
        <p className="text-[13px] text-body">{schedules === "failed" ? "Could not load the schedule." : stateWords(kept, zone)}</p>
        {schedules !== "failed" && schedules.may_change && !editing && (
          <span className="ml-auto flex flex-wrap gap-2">
            {kept !== undefined && (
              <button
                type="button"
                className={BTN}
                disabled={busy}
                onClick={() => void save({ time: kept.time, days: kept.days, task: kept.task, on: !kept.on })}
              >
                <Fingerprint className="size-4" aria-hidden="true" />
                {kept.on ? "Turn off" : "Turn on"}
              </button>
            )}
            <button
              type="button"
              className={BTN}
              disabled={busy}
              onClick={() => {
                setProblem(null);
                setEditing(true);
              }}
            >
              {kept === undefined ? "Set a schedule" : "Edit"}
            </button>
          </span>
        )}
      </div>
      {held !== null && (
        <p className="flex items-center gap-1.5 text-[12.5px] text-warn">
          <TriangleAlert className="size-3.5 shrink-0" strokeWidth={1.8} aria-hidden="true" />
          {held}
        </p>
      )}
      {problem !== null && (
        <p role="alert" className="flex items-center gap-1.5 text-[13px] text-alert">
          <SquareX className="size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
          {problem}
        </p>
      )}
      {editing ? (
        <ScheduleForm
          title={agent.title}
          kept={kept}
          zone={zone}
          busy={busy}
          onSave={(wanted) => void save(wanted)}
          onCancel={() => {
            setProblem(null);
            setEditing(false);
          }}
        />
      ) : (
        kept !== undefined && <p className="text-[13px] whitespace-pre-wrap text-muted [overflow-wrap:anywhere]">{kept.task}</p>
      )}
    </section>
  );
}

function stateWords(kept: AgentSchedule | undefined, zone: string | null): string {
  if (kept === undefined) return "Not set: this agent works only when asked.";
  const when = `${agentScheduleWords(kept)}${zone === null ? "" : ` (${zone})`}`;
  return kept.on ? when : `Off. It was: ${when}`;
}

interface FormProps {
  title: string;
  kept: AgentSchedule | undefined;
  zone: string | null;
  busy: boolean;
  onSave: (wanted: AgentScheduleIn) => void;
  onCancel: () => void;
}

// Saving always turns the schedule on: the button says so by asking when the agent should work.
function ScheduleForm({ title, kept, zone, busy, onSave, onCancel }: FormProps) {
  const id = useId();
  const [time, setTime] = useState(kept?.time ?? "20:00");
  const [days, setDays] = useState<Weekday[]>(kept?.days ?? [...DAYS]);
  const [task, setTask] = useState(kept?.task ?? "");
  const why = task.trim() === "" ? "Write what it should do each time." : whenProblem(time, days);
  return (
    <form
      aria-label={`When ${title} starts by itself`}
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (why === null) onSave({ time, days: inOrder(days), task: task.trim(), on: true });
      }}
    >
      <div>
        <label htmlFor={id} className={`${LABEL} mb-1.5`}>
          What should {title} do each time?
        </label>
        <textarea
          id={id}
          value={task}
          maxLength={MAX_TASK}
          rows={3}
          placeholder="Describe the task in plain words"
          onChange={(event) => {
            setTask(event.target.value);
          }}
          className={`${FIELD} block w-full`}
        />
      </div>
      <WhenFields zone={zone} time={time} days={days} onTime={setTime} onDays={setDays} />
      {why !== null && <p className="text-[12.5px] text-muted">{why}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={BTN_PRIMARY} disabled={busy || why !== null}>
          <Fingerprint className="size-4" aria-hidden="true" />
          {kept?.on === false ? "Save and turn on with Windows Hello" : "Save schedule with Windows Hello"}
        </button>
        <button type="button" className={BTN} disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
