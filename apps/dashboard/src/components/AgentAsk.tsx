import { MessageSquare } from "lucide-react";
import { useCallback, useEffect, useId, useState } from "react";

import { ApiError, api, type AgentAnswers, type AgentOut } from "../api";

// Ask one agent to work a task (F20 3b-2b/3c), and read what it answered. The run goes through the
// runner like any other: its switches, caps and tools decide what it may do, and anything it would *do*
// is a proposal for the Chairman. Answers were written by a model from outside text: shown as plain text,
// and their sources as plain text too (never links that open or load anything, SECURITY §6.6).

const BUTTON = [
  "inline-flex min-h-11 items-center gap-2 rounded-lg border border-line bg-panel px-4 text-sm font-medium text-ink",
  "hover:bg-raised focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:opacity-50",
].join(" ");

const REASON: Record<string, string> = {
  "ask.busy": "This agent is already working on a task. Wait for its answer.",
  "ask.no_model": "This agent's role does not use a model, or no model is reachable.",
  "ask.unknown_role": "This agent's role is not in the library any more.",
  "ask.empty": "Write the task first.",
  "ask.not_connected": "Asking needs the laptop database. Start the dashboard with --switches.",
  "ask.store_unavailable": "The laptop database did not answer. Is it running?",
  "run.agent_off": "Switch this agent on first.",
  "run.workspace_off": "Switch this project's agents on first.",
  "run.no_workspace_cap": "Set a monthly cap for this project first.",
  "run.no_agent_cap": "Set a monthly cap for this agent first.",
  "run.workspace_cap_used": "This project's monthly cap is used up.",
  "run.agent_cap_used": "This agent's monthly cap is used up.",
  "run.no_agent": "That agent is not in this project.",
};

// How a run ended, when it did not answer.
const ENDED: Record<string, string> = {
  "run.needs_a_look": "It kept answering in the wrong shape, so it stopped.",
  "loop.unseen_source": "It cited a link it never read, so its answer was refused.",
  "loop.unknown_tool": "It kept asking for a tool it does not have.",
  "loop.no_model": "No model was reachable.",
};

const POLL_MS = 5000;

function said(failure: unknown): string {
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? "That did not work. Please try again.";
}

interface Props {
  slug: string;
  agent: AgentOut;
}

export function AgentAsk({ slug, agent }: Props) {
  const field = useId();
  const [task, setTask] = useState("");
  const [answers, setAnswers] = useState<AgentAnswers | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setAnswers(await api.agentAnswers(slug, agent.id));
    } catch {
      setAnswers({ working: false, runs: [] });
    }
  }, [slug, agent.id]);

  useEffect(() => {
    let live = true;
    api.agentAnswers(slug, agent.id).then(
      (data) => {
        if (live) setAnswers(data);
      },
      () => {
        if (live) setAnswers({ working: false, runs: [] });
      },
    );
    return () => {
      live = false;
    };
  }, [slug, agent.id]);

  // While it works, look again every few seconds (a local model takes a while).
  useEffect(() => {
    if (!answers?.working) return;
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => {
      window.clearInterval(timer);
    };
  }, [answers?.working, load]);

  async function ask() {
    setBusy(true);
    setProblem(null);
    try {
      await api.askAgent(slug, agent.id, task.trim());
      setTask("");
      await load();
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  const working = answers?.working ?? false;
  return (
    <div className="flex flex-col gap-2">
      <label htmlFor={field} className="text-sm font-medium text-ink">
        Ask {agent.title} to…
      </label>
      <textarea
        id={field}
        value={task}
        maxLength={2000}
        rows={2}
        onChange={(e) => {
          setTask(e.target.value);
        }}
        className="rounded-lg border border-line bg-panel p-2 text-sm text-ink"
      />
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={BUTTON} disabled={busy || working || task.trim() === ""} onClick={() => void ask()}>
          <MessageSquare className="size-4" aria-hidden="true" />
          Ask
        </button>
        {working && (
          <span role="status" className="text-sm text-muted">
            Working on it… (the local model can take a minute or two)
          </span>
        )}
      </div>
      {problem !== null && (
        <p role="alert" className="text-sm text-alert">
          {problem}
        </p>
      )}
      {answers !== null && answers.runs.length > 0 && (
        <ul aria-label={`${agent.title}'s answers`} className="flex flex-col gap-2">
          {answers.runs.slice(0, 3).map((run) => (
            <li key={run.run_id} className="rounded-lg border border-line bg-raised p-3">
              <p className="text-xs text-muted">{new Date(run.started_at).toLocaleString()}</p>
              {run.answers.length === 0 ? (
                <p className="text-sm text-muted">
                  {run.outcome === "ok" || run.outcome === "nothing_found"
                    ? "No answer."
                    : `No answer. ${(run.code && ENDED[run.code]) ?? ""}`.trim()}
                </p>
              ) : (
                run.answers.map((a, i) => (
                  <div key={`${run.run_id}-${String(i)}`} className="mt-1 flex flex-col gap-1">
                    <p className="font-medium text-ink">{a.title}</p>
                    <p className="text-sm whitespace-pre-wrap text-ink">{a.body}</p>
                    {a.sources.length > 0 && (
                      <p className="text-xs break-all text-muted">Sources (plain text for safety, not clickable): {a.sources.join(" · ")}</p>
                    )}
                    {a.untrusted && (
                      <p className="text-xs text-muted">Written by the model from what it read: check before relying on it.</p>
                    )}
                  </div>
                ))
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
