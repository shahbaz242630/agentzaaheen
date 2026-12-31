import { CircleCheck, CircleSlash, CircleX, Clock3, LoaderCircle, Send, SquareX } from "lucide-react";
import { useCallback, useEffect, useId, useState } from "react";

import { ApiError, api, type AgentAnswer, type AgentOut, type AgentTask, type AgentTasks } from "../api";
import { notDone } from "../outerSignIn";
import { ChatMarkdown } from "./ChatMarkdown";
import { BTN_PRIMARY, FIELD, LABEL, UntrustedNote } from "./ui/AgentsKit";

// Giving one agent a task, and its tasks (Agents tab revamp, 12 Dec). A task is kept and worked in the
// background, one at a time per agent: the page can be closed, another agent opened and given a task too;
// when one ends, the bell in the top bar says so. Each run goes through the runner like any other: its
// switches, caps and tools decide what it may do, and anything it would *do* is a proposal for the owner
// (Proposals tab). Answers were written by a model from outside text: shown by the chat's safe formatter
// (bold and lists, as React text only), and their sources as plain text (never links that open or load
// anything, SECURITY §6.6). Sources are numbered in
// evidence order, so a marker like [2] in the answer points at the second one.

const REASON: Record<string, string> = {
  "ask.busy": "This agent already has 5 tasks waiting. Give it more when one has finished.",
  "ask.no_model": "This agent's role does not use a model, or no model is reachable.",
  "ask.unknown_role": "This agent's role is not in the library any more.",
  "ask.empty": "Write the task first.",
  "ask.not_connected": "Tasks need the database. Start the dashboard with --switches.",
  "ask.store_unavailable": "The database did not answer. Is it running?",
  "run.agent_off": "Switch this agent on first.",
  "run.workspace_off": "Switch this project's agents on first.",
  "run.no_workspace_cap": "Set a monthly cap for this project first.",
  "run.no_agent_cap": "Set a monthly cap for this agent first (Settings, below).",
  "run.workspace_cap_used": "This project's monthly cap is used up.",
  "run.agent_cap_used": "This agent's monthly cap is used up.",
  "run.no_agent": "That agent is not in this project.",
};

// How a task ended, when it did not answer.
const ENDED: Record<string, string> = {
  "run.needs_a_look": "It kept answering in the wrong shape, so it stopped.",
  "loop.unseen_source": "It cited a link it never read, so its answer was refused.",
  "loop.unknown_tool": "It kept asking for a tool it does not have.",
  "loop.bad_marker": "Its source numbers did not match the links it listed, so its answer was refused.",
  "loop.wrong_source": "It gave a price the number of a source that does not show it.",
  "loop.no_page_opened": "It answered before opening any page it found.",
  "loop.declined_again": "Its result was sent back to be improved, and it refused to do the task again.",
  "loop.no_model": "No model was reachable.",
  "loop.model_timeout":
    "The model took too long to answer. Give the task again when less is running, or give this agent a faster model.",
  "loop.model_failed": "The model did not give a usable reply. Check the model server is running, then give the task again.",
  "run.nothing_new": "It found the same as in its last finding, so nothing was saved again.",
  "run.time_budget": "It ran out of time. Give the task again, smaller if you can.",
  "run.crashed": "It stopped on an error in its own code. If this repeats, tell the person who runs this app.",
  "task.interrupted": "The dashboard stopped while it worked. Give it the task again if you still need it.",
};

const NEEDS_A_LOOK = "run.needs_a_look";

// "run.needs_a_look.loop.bad_marker": the last refused answer's reason when we have words for it.
function endedWhy(code: string | null): string {
  if (code === null) return "";
  const last = code.startsWith(`${NEEDS_A_LOOK}.`) ? code.slice(NEEDS_A_LOOK.length + 1) : null;
  return ENDED[code] ?? (last === null ? "" : (ENDED[last] ?? ENDED[NEEDS_A_LOOK] ?? ""));
}

export const TASK_POLL_MS = 5000;
// Sent when ended tasks were marked seen here, so the bell in the top bar looks again at once.
export const SEEN_EVENT = "agentzaaheen:tasks-seen";

function said(failure: unknown): string {
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code);
}

// Why the list could not be read. "Tasks need the database" only when the server itself said so.
function unreadWhy(failure: unknown): string {
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code, "The tasks could not be loaded.");
}

const busy = (task: AgentTask) => task.state === "queued" || task.state === "running";

interface Props {
  slug: string;
  agent: AgentOut;
  pollMs?: number;
}

export function AgentTaskBox({ slug, agent, pollMs = TASK_POLL_MS }: Props) {
  const field = useId();
  const hint = useId();
  const [task, setTask] = useState("");
  const [tasks, setTasks] = useState<AgentTasks | null>(null);
  // Why the tasks could not be read, until they are.
  const [unread, setUnread] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  const load = useCallback(async () => {
    try {
      setTasks(await api.agentTasks(slug, agent.id));
    } catch (failure) {
      setUnread(unreadWhy(failure)); // shown only while no tasks were ever read: the ones on screen stay
    }
  }, [slug, agent.id]);

  useEffect(() => {
    let live = true;
    api.agentTasks(slug, agent.id).then(
      (data) => {
        if (live) setTasks(data);
      },
      (failure: unknown) => {
        if (live) setUnread(unreadWhy(failure));
      },
    );
    return () => {
      live = false;
    };
  }, [slug, agent.id]);

  // While a task waits or runs, look again every few seconds (a local model takes a while).
  const working = tasks?.tasks.some(busy) ?? false;
  useEffect(() => {
    if (!working) return;
    const timer = window.setInterval(() => void load(), pollMs);
    return () => {
      window.clearInterval(timer);
    };
  }, [working, load, pollMs]);

  // Ended tasks shown here are read: they leave the bell.
  const unseen = tasks?.tasks.filter((t) => !busy(t) && !t.seen).map((t) => t.task_id) ?? [];
  const unseenKey = unseen.join(",");
  useEffect(() => {
    if (unseenKey === "") return;
    api.tasksSeen(slug, unseenKey.split(",")).then(
      () => {
        window.dispatchEvent(new Event(SEEN_EVENT));
      },
      () => undefined, // the bell keeps them; nothing on this page depends on it
    );
  }, [slug, unseenKey]);

  async function send() {
    setSending(true);
    setProblem(null);
    setNote(null);
    try {
      await api.askAgent(slug, agent.id, task.trim());
      setTask("");
      setNote(`${agent.title} has the task. You can close this page: the bell tells you when it is done.`);
      await load();
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setSending(false);
    }
  }

  const list = tasks?.tasks ?? [];
  return (
    <>
      <section aria-label={`Give ${agent.title} a task`} className="rounded-lg border border-line bg-panel p-4 shadow-panel">
        <label htmlFor={field} className={`${LABEL} mb-1.5`}>
          Give {agent.title} a task
        </label>
        <textarea
          id={field}
          value={task}
          maxLength={2000}
          rows={3}
          placeholder="Describe the task in plain words"
          aria-describedby={hint}
          onChange={(e) => {
            setTask(e.target.value);
          }}
          className={`${FIELD} block w-full resize-y`}
        />
        <div className="mt-2 flex flex-wrap items-center justify-between gap-2.5">
          <span id={hint} className="text-xs text-muted">
            It works in the background, reads and reports. Anything it would do waits on the Proposals tab for you.
          </span>
          <button
            type="button"
            className={BTN_PRIMARY}
            disabled={sending || task.trim() === ""}
            onClick={() => void send()}
          >
            <Send className="size-4" strokeWidth={1.8} aria-hidden="true" />
            Send task
          </button>
        </div>
        {note !== null && (
          <p role="status" className="mt-2 text-[13px] text-muted">
            {note}
          </p>
        )}
        {problem !== null && (
          <p role="alert" className="mt-2 flex items-center gap-2 text-[13px] text-alert">
            <SquareX className="size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
            {problem}
          </p>
        )}
      </section>

      <section aria-label={`${agent.title}'s tasks`} className="rounded-lg border border-line bg-panel shadow-panel">
        <h3 className="border-b border-line px-4 py-3 text-[14px] font-semibold text-ink">Tasks</h3>
        {tasks === null ? (
          <p role={unread === null ? undefined : "alert"} className="px-4 py-3.5 text-[13px] text-muted">
            {unread ?? "Loading…"}
          </p>
        ) : list.length === 0 ? (
          <p className="px-4 py-3.5 text-[13px] text-muted">
            {tasks.connected ? "No tasks yet. Give it one above." : REASON["ask.not_connected"]}
          </p>
        ) : (
          <ul>
            {list.map((t) => (
              <TaskRow key={t.task_id} task={t} />
            ))}
          </ul>
        )}
      </section>
    </>
  );
}

const STATE: Record<AgentTask["state"], string> = {
  queued: "Waiting its turn",
  running: "Working on it",
  finished: "Finished",
  failed: "Could not finish",
};

// A finished task whose agent said it is outside its job card: not a failure, and its answer says who should
// do it instead (agent quality, 21 Dec).
const DECLINED = "declined";
const declined = (task: AgentTask) => task.state === "finished" && task.outcome === DECLINED;
const DECLINED_WORDS = "Declined: not this agent's job";
const DECLINED_HINT = "It said this task is outside its job card. Its answer says who should do it instead.";

// A scheduled task that had nothing to work on (31 Dec): the end of its code names what to connect.
const NOT_CONNECTED = "not_connected";
const NOT_CONNECTED_CODE = "task.not_connected";
const notConnected = (task: AgentTask) => task.state === "finished" && task.outcome === NOT_CONNECTED;
const NOT_CONNECTED_WORDS = "Waiting for a connection";
const TO_CONNECT: Record<string, string> = {
  folder: "a folder set to Our server",
  github: "GitHub",
  mailbox: "a mailbox",
  paddle: "Paddle",
  payments: "a payment service",
  supabase: "Supabase",
  web: "a web search service",
};

function whatToConnect(code: string | null): string {
  const named = (code ?? "").slice(NOT_CONNECTED_CODE.length + 1).split(".");
  const ways = named.map((one) => TO_CONNECT[one]).filter((one) => one !== undefined);
  if (ways.length === 0) return "Nothing this agent's job needs is available here, so there is nothing for it to read.";
  const last = ways.pop() ?? "";
  const all = ways.length === 0 ? last : `${ways.join(", ")} or ${last}`;
  return `Nothing this agent's job needs is connected in this project. Connect ${all}, and it starts by itself at its next scheduled time.`;
}

function StateMark({ state, turnedDown }: { state: AgentTask["state"]; turnedDown: boolean }) {
  const cls = "size-4 shrink-0";
  if (turnedDown) return <CircleSlash className={`${cls} text-muted`} strokeWidth={1.8} aria-hidden="true" />;
  if (state === "running") return <LoaderCircle className={`${cls} text-brand motion-safe:animate-spin`} strokeWidth={1.8} aria-hidden="true" />;
  if (state === "queued") return <Clock3 className={`${cls} text-muted`} strokeWidth={1.8} aria-hidden="true" />;
  if (state === "finished") return <CircleCheck className={`${cls} text-ok`} strokeWidth={1.8} aria-hidden="true" />;
  return <CircleX className={`${cls} text-alert`} strokeWidth={1.8} aria-hidden="true" />;
}

function TaskRow({ task }: { task: AgentTask }) {
  const when = task.finished_at ?? task.started_at ?? task.asked_at;
  return (
    <li id={`task-${task.task_id}`} className="border-b border-line px-4 py-3.5 last:border-b-0">
      <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12.5px] text-muted">
        <StateMark state={task.state} turnedDown={declined(task) || notConnected(task)} />
        <span className="font-medium text-ink">{declined(task) ? DECLINED_WORDS : notConnected(task) ? NOT_CONNECTED_WORDS : STATE[task.state]}</span>
        <span aria-hidden="true">·</span>
        <time dateTime={when}>{new Date(when).toLocaleString()}</time>
      </p>
      <p className="mt-1.5 text-[13.5px] whitespace-pre-wrap text-ink">{task.task}</p>
      {task.state === "running" && (
        <p className="mt-1.5 text-[12.5px] text-muted">A local model can take 10 to 20 minutes for a research task. You can leave this page.</p>
      )}
      {(task.state === "finished" || task.state === "failed") && <Result task={task} />}
    </li>
  );
}

function Result({ task }: { task: AgentTask }) {
  if (notConnected(task)) return <p className="mt-2 text-[13px] text-muted">{whatToConnect(task.code)}</p>;
  if (task.answers.length === 0) {
    const why = endedWhy(task.code);
    return <p className="mt-2 text-[13px] text-muted">{task.code === "run.nothing_new" ? why : `No answer. ${why}`.trim()}</p>;
  }
  return (
    <div className="mt-3 rounded-md border border-line bg-well px-3.5 py-3">
      {declined(task) && <p className="mb-2 text-[12.5px] text-muted">{DECLINED_HINT}</p>}
      {task.answers.map((a, i) => (
        <Answer key={`${task.task_id}-${String(i)}`} answer={a} first={i === 0} />
      ))}
    </div>
  );
}

function Answer({ answer, first }: { answer: AgentAnswer; first: boolean }) {
  return (
    <div className={first ? undefined : "mt-4"}>
      <h4 className="mb-2 text-[15px] font-semibold text-ink">{answer.title}</h4>
      <div className="mb-3 text-[13.5px] wrap-anywhere text-body">
        <ChatMarkdown text={answer.body} />
      </div>
      {answer.sources.length > 0 && (
        <>
          <p className={`${LABEL} mb-1.5`}>Sources (plain text for safety, not clickable)</p>
          <ul className="rounded-md border border-line bg-well px-3 py-2.5 font-mono text-xs text-body select-all">
            {answer.sources.map((source, k) => (
              <li key={`${String(k)}-${source}`} className="py-0.5 break-all">
                {`[${String(k + 1)}] ${source}`}
              </li>
            ))}
          </ul>
        </>
      )}
      {answer.untrusted && <UntrustedNote />}
    </div>
  );
}
