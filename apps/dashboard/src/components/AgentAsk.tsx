import { LoaderCircle, Send, SquareX } from "lucide-react";
import { useCallback, useEffect, useId, useState } from "react";

import { ApiError, api, type AgentAnswers, type AgentOut } from "../api";
import { BTN_PRIMARY, FIELD, LABEL, Sect, UntrustedNote } from "./ui/AgentsKit";

// Ask one agent to work a task (F20 3b-2b/3c), and read what it answered. The run goes through the
// runner like any other: its switches, caps and tools decide what it may do, and anything it would *do*
// is a proposal for the Chairman. Answers were written by a model from outside text: shown as plain text,
// and their sources as plain text too (never links that open or load anything, SECURITY §6.6).
// Sources are numbered in evidence order, so a marker like [2] in the answer points at the second one.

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
  const hint = useId();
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
  const runs = answers?.runs.slice(0, 3) ?? [];
  return (
    <>
      <Sect>
        <label htmlFor={field} className={`${LABEL} mb-1.5`}>
          Ask {agent.title} to…
        </label>
        <textarea
          id={field}
          value={task}
          maxLength={2000}
          rows={2}
          placeholder="Describe the task in plain words"
          aria-describedby={hint}
          onChange={(e) => {
            setTask(e.target.value);
          }}
          className={`${FIELD} block w-full resize-y`}
        />
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2.5">
          <span id={hint} className="text-xs text-muted">
            It reads and reports. It cannot act without your approval.
          </span>
          <button
            type="button"
            className={BTN_PRIMARY}
            disabled={busy || working || task.trim() === ""}
            onClick={() => void ask()}
          >
            <Send className="size-4" strokeWidth={1.8} aria-hidden="true" />
            Send task
          </button>
        </div>
        {working && (
          <p role="status" className="mt-2 flex items-center gap-2 text-[13px] text-muted">
            <LoaderCircle className="size-4 shrink-0 motion-safe:animate-spin" strokeWidth={1.8} aria-hidden="true" />
            Working on it… (the local model can take a minute or two)
          </p>
        )}
        {problem !== null && (
          <p role="alert" className="mt-2 flex items-center gap-2 text-[13px] text-alert">
            <SquareX className="size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
            {problem}
          </p>
        )}
      </Sect>
      {runs.length > 0 && (
        <ul aria-label={`${agent.title}'s answers`}>
          {runs.map((run, n) => (
            <li key={run.run_id} className="border-b border-line px-4 py-3.5 last:border-b-0">
              <p className={`${LABEL} mb-2`}>
                {n === 0 ? "Latest answer" : "Earlier answer"} ·{" "}
                <time dateTime={run.started_at}>{new Date(run.started_at).toLocaleString()}</time>
              </p>
              {run.answers.length === 0 ? (
                <p className="text-[13px] text-muted">
                  {run.outcome === "ok" || run.outcome === "nothing_found"
                    ? "No answer."
                    : `No answer. ${(run.code && ENDED[run.code]) ?? ""}`.trim()}
                </p>
              ) : (
                run.answers.map((a, i) => (
                  <div key={`${run.run_id}-${String(i)}`} className={i > 0 ? "mt-4" : undefined}>
                    <h4 className="mb-2 text-[15px] font-semibold text-ink">{a.title}</h4>
                    <p className="mb-3 text-[13.5px] whitespace-pre-wrap text-body">{a.body}</p>
                    {a.sources.length > 0 && (
                      <>
                        <p className={`${LABEL} mb-1.5`}>Sources (plain text for safety, not clickable)</p>
                        <ul className="rounded-md border border-line bg-well px-3 py-2.5 font-mono text-xs text-body select-all">
                          {a.sources.map((source, k) => (
                            <li key={`${String(k)}-${source}`} className="py-0.5 break-all">
                              {`[${String(k + 1)}] ${source}`}
                            </li>
                          ))}
                        </ul>
                      </>
                    )}
                    {a.untrusted && <UntrustedNote />}
                  </div>
                ))
              )}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
