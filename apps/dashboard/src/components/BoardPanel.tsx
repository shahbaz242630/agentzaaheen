import { CircleHelp, Lock, MessageSquare, Reply, SquareX } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { ApiError, api, type BoardChannel, type BoardMessage } from "../api";
import { notDone } from "../outerSignIn";
import { ChatMarkdown } from "./ChatMarkdown";
import { BTN_PRIMARY, FIELD } from "./ui/AgentsKit";
import { Panel } from "./ui/Panel";

// The Messages tab: a read-first team feed (ADR-038, F14; V1 review, agreed 12 Dec).
// Top: "Agents asking you", the conversations whose last word is an agent's request where the Chairman reads
// (Project, Help, Board), each with Reply. Below: every conversation, newest first, named in plain words
// ("Writer agent → Research agent"), with a filter button only for channels that have messages.
// There is no write box: you Reply on a conversation (new work goes through an agent's page or the main chat).
// A reply is the same POST as before (the member's POST_MESSAGE operation, the same leak check), answering
// the conversation in its own channel; a closed one reopens for agents.
// Every message passed the leak check before it was kept. The words were written by an agent or the Chairman:
// an agent's go through the chat's safe formatter (React text only, never HTML or a link), yours stay as typed.
// You see every channel; each agent sees only its own.
// The morning email report (written by code) is kept on this board but shown on the Email tab (12 Dec);
// this page leaves it out and says where it went. The weekly minutes stay here.
// Every task given to an agent posts here too (ADR-049): "<agent> started: …", then "finished: …" or "is
// blocked: …" answering it, in Project. Such a note names its task: "Open the task" opens the agent's page,
// where the task's full answer is. A note is information only: no agent starts work because of it.

const MAX_CHARS = 1000;

// Where an agent's request is meant for you: the channels you read with the agents, not a team's own room.
const ASKS_YOU_IN: readonly BoardChannel[] = ["project", "help", "board"];

// Why your reply was not kept, in plain words.
function notKept(failure: unknown): string {
  if (failure instanceof ApiError) {
    if (failure.code === "board.held_back")
      return "Not kept: it held a key, a password, customer details or a customer's name. Write it again without them.";
    if (failure.code === "board.no_such_message") return "That conversation is no longer on this board.";
    if (failure.status === 503) return "The database did not answer. Is it running?";
  }
  return notDone(failure instanceof ApiError ? failure.code : null, "Your reply could not be kept. Please try again.");
}

// A read that fails says so quietly (it is background information, not something to act on now).
function said(failure: unknown): string {
  if (failure instanceof ApiError && failure.status === 503) return "The database did not answer. Is it running?";
  return notDone(failure instanceof ApiError ? failure.code : null, "The messages could not be read. Please try again.");
}

// Each role's own display name in this project, as the Agents page shows it (role id -> title).
type Titles = ReadonlyMap<string, string>;

// An agent's role by its display name; while unknown (or the agent is gone), its id in words:
// "research-competitors" -> "Research competitors".
function roleName(role: string | null, titles: Titles): string {
  if (role === null) return "An agent";
  const title = titles.get(role);
  if (title !== undefined) return title;
  const words = role.replaceAll("-", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function who(message: BoardMessage, titles: Titles): string {
  if (message.author === "chairman") return "You";
  if (message.author === "secretary") return "Board Secretary";
  return `${roleName(message.role, titles)} agent`;
}

const CHANNEL_NAMES: Record<BoardChannel, string> = {
  project: "Project",
  help: "Help",
  board: "Board",
  "team-engineering": "Engineering team",
  "team-product": "Product team",
  "team-growth": "Growth team",
  "team-customers": "Customers team",
  "team-finance": "Finance team",
  "team-audit": "Audit team",
  "team-office": "Office team",
};

// Who reads a conversation nobody has answered yet: the channel's people, in plain words.
const AUDIENCE: Record<BoardChannel, string> = {
  project: "everyone on the project",
  help: "anyone who can help",
  board: "the Board",
  "team-engineering": "the Engineering team",
  "team-product": "the Product team",
  "team-growth": "the Growth team",
  "team-customers": "the Customers team",
  "team-finance": "the Finance team",
  "team-audit": "the Audit team",
  "team-office": "the Office team",
};

interface Conversation {
  thread: string;
  channel: BoardChannel;
  closed: boolean;
  customerSide: boolean;
  startShown: boolean; // its first message is among those read
  messages: BoardMessage[]; // oldest first
}

// Messages (newest first) as conversations, the most recently active first.
function conversations(items: BoardMessage[]): Conversation[] {
  const found = new Map<string, Conversation>();
  for (const message of items) {
    let talk = found.get(message.thread_id);
    if (talk === undefined) {
      talk = {
        thread: message.thread_id,
        channel: message.channel,
        closed: message.thread_closed,
        customerSide: false,
        startShown: false,
        messages: [],
      };
      found.set(message.thread_id, talk);
    }
    talk.messages.unshift(message);
    talk.customerSide ||= message.customer_side;
    talk.startShown ||= !message.answers;
  }
  return [...found.values()];
}

// The conversation's last word is an agent asking, where you read with the agents: it waits for your answer.
function asksYou(talk: Conversation): boolean {
  const last = talk.messages[talk.messages.length - 1];
  return (
    last !== undefined && last.author === "agent" && last.kind === "request" && ASKS_YOU_IN.includes(talk.channel)
  );
}

// How many conversations wait for your answer (the Messages tab's count).
export function askingCount(items: BoardMessage[]): number {
  return conversations(items.filter((m) => m.author !== "email-report")).filter(asksYou).length;
}

// "Writer agent → Research agent": who started it, then who answered (each once); unanswered, its channel's people.
function names(talk: Conversation, titles: Titles): string {
  const [first, ...rest] = talk.messages;
  if (first === undefined) return "";
  const starter = who(first, titles);
  const others = [...new Set(rest.map((message) => who(message, titles)))].filter((name) => name !== starter);
  return `${starter} → ${others.length > 0 ? others.join(", ") : AUDIENCE[talk.channel]}`;
}

// How many conversations wait for your answer in a workspace, for the Messages tab's count: ``null`` while
// unknown or unreadable. The tab tells it again after a reply, so the count follows without reading again.
export function useAsking(slug: string): { asking: number | null; setAsking: (n: number) => void } {
  const [seen, setSeen] = useState<{ slug: string; n: number | null }>({ slug, n: null });
  useEffect(() => {
    let live = true;
    api.board(slug).then(
      (data) => {
        if (live) setSeen({ slug, n: askingCount(data) });
      },
      () => {
        if (live) setSeen({ slug, n: null });
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  const setAsking = useCallback(
    (n: number) => {
      setSeen({ slug, n });
    },
    [slug],
  );
  return { asking: seen.slug === slug ? seen.n : null, setAsking };
}

// Opens an agent's own page (its tasks and their full answers) on the Agents tab.
type OpenTask = (agentId: string) => void;

const SMALL_LINK =
  "inline-flex items-center gap-1 rounded text-xs font-medium text-brand-ink hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand";

interface LineProps {
  message: BoardMessage;
  titles: Titles;
  onOpenTask?: OpenTask | undefined;
}

function Line({ message, titles, onOpenTask }: LineProps) {
  const task = message.task;
  return (
    <>
      <p className="text-xs text-muted">
        <span className="font-medium text-ink">{who(message, titles)}</span>
        {message.kind === "request" && " · asks"}
        {" · "}
        <time dateTime={message.posted_at}>{new Date(message.posted_at).toLocaleString()}</time>
      </p>
      {message.author === "agent" ? (
        <div className="mt-1 text-[13px] break-words text-ink">
          <ChatMarkdown text={message.body} />
        </div>
      ) : (
        <p className="mt-1 text-[13px] break-words whitespace-pre-wrap text-ink">{message.body}</p>
      )}
      {task && onOpenTask && (
        <button
          type="button"
          onClick={() => {
            onOpenTask(task.agent_id);
          }}
          className={`mt-1 ${SMALL_LINK}`}
        >
          Open the task
        </button>
      )}
    </>
  );
}

interface ReplyProps {
  talk: Conversation;
  sending: boolean;
  refusal: string | null;
  onSend: (words: string) => Promise<boolean>;
  onCancel: () => void;
}

// The reply box under one conversation: your answer goes in its own channel.
function ReplyBox({ talk, sending, refusal, onSend, onCancel }: ReplyProps) {
  const [body, setBody] = useState("");
  return (
    <form
      aria-label="Your reply"
      onSubmit={(event) => {
        event.preventDefault();
        const words = body.trim();
        if (words === "" || sending) return;
        void onSend(words).then((kept) => {
          if (kept) setBody("");
        });
      }}
      className="mt-2 flex flex-col gap-2 rounded-md border border-line bg-raised p-3"
    >
      <textarea
        aria-label="Your message"
        value={body}
        maxLength={MAX_CHARS}
        rows={2}
        autoFocus
        onChange={(event) => {
          setBody(event.target.value);
        }}
        className={`${FIELD} block w-full resize-y`}
      />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-muted">
          In {CHANNEL_NAMES[talk.channel]}.{talk.closed && " Your reply reopens it for agents."}
        </span>
        <span className="flex items-center gap-3">
          <button type="button" onClick={onCancel} className={SMALL_LINK}>
            Cancel
          </button>
          <button type="submit" disabled={sending || body.trim() === ""} className={BTN_PRIMARY}>
            {sending ? "Sending…" : "Send reply"}
          </button>
        </span>
      </div>
      {refusal && (
        <p role="alert" className="flex items-center gap-2 text-xs text-alert">
          <SquareX aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={1.8} />
          {refusal}
        </p>
      )}
    </form>
  );
}

// Where a reply box opens: under the waiting request at the top, or under the conversation below.
type Place = "asking" | "all";

interface Props {
  slug: string;
  name: string;
  // Told how many conversations wait for your answer, after reading and after each reply (the tab's count).
  onAsking?: ((n: number) => void) | undefined;
  // Opens the agent's page from a task's note (ADR-049); without it the note has no link.
  onOpenTask?: OpenTask | undefined;
}

export function BoardPanel({ slug, name, onAsking, onOpenTask }: Props) {
  const [items, setItems] = useState<BoardMessage[] | null>(null);
  const [titles, setTitles] = useState<Titles>(new Map());
  const [problem, setProblem] = useState<string | null>(null);
  const [shown, setShown] = useState<BoardChannel | "all">("all");
  const [replying, setReplying] = useState<string | null>(null); // where a reply box is open: "asking:<thread>" or "all:<thread>"
  const [sending, setSending] = useState(false);
  const [refusal, setRefusal] = useState<string | null>(null);
  const [reports, setReports] = useState(false); // the board holds email reports: say they are on the Email tab
  const [explained, setExplained] = useState(false);

  useEffect(() => {
    let live = true;
    api.board(slug).then(
      (data) => {
        if (!live) return;
        setItems(data.filter((m) => m.author !== "email-report"));
        setReports(data.some((m) => m.author === "email-report"));
      },
      (failure: unknown) => {
        if (live) {
          setItems([]);
          setProblem(said(failure));
        }
      },
    );
    // The agents' display names; without them each is named from its role id.
    api.agents(slug).then(
      (data) => {
        if (live) setTitles(new Map(data.agents.map((a) => [a.role_id, a.title])));
      },
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [slug]);

  const talks = useMemo(() => conversations(items ?? []), [items]);
  const asking = useMemo(() => talks.filter(asksYou), [talks]);
  const channels = useMemo(() => [...new Set(talks.map((t) => t.channel))], [talks]);
  const visible = shown === "all" ? talks : talks.filter((t) => t.channel === shown);

  useEffect(() => {
    if (items !== null && problem === null) onAsking?.(asking.length);
  }, [items, problem, asking.length, onAsking]);

  async function send(talk: Conversation, words: string): Promise<boolean> {
    setSending(true);
    setRefusal(null);
    try {
      const kept = await api.postToBoard(slug, {
        channel: talk.channel,
        kind: "discussion",
        body: words,
        reply_to: talk.thread,
      });
      setItems((before) => [kept, ...(before ?? [])]);
      setReplying(null);
      return true;
    } catch (failure: unknown) {
      setRefusal(notKept(failure));
      return false;
    } finally {
      setSending(false);
    }
  }

  function replyControls(talk: Conversation, place: Place) {
    const at = `${place}:${talk.thread}`;
    if (replying === at) {
      return (
        <ReplyBox
          talk={talk}
          sending={sending}
          refusal={refusal}
          onSend={(words) => send(talk, words)}
          onCancel={() => {
            setReplying(null);
            setRefusal(null);
          }}
        />
      );
    }
    return (
      <button
        type="button"
        onClick={() => {
          setReplying(at);
          setRefusal(null);
        }}
        className={`mt-2 ${SMALL_LINK}`}
      >
        <Reply aria-hidden="true" className="size-3" />
        Reply
      </button>
    );
  }

  const title = (
    <span className="flex items-center gap-2">
      <MessageSquare aria-hidden="true" className="size-4 text-brand" strokeWidth={1.8} />
      Agents asking you
    </span>
  );

  if (items === null) {
    return (
      <Panel title={title}>
        <p className="text-[13px] text-muted">Loading the messages…</p>
      </Panel>
    );
  }

  const help = (
    <button
      type="button"
      aria-label="What is this?"
      aria-expanded={explained}
      onClick={() => {
        setExplained((was) => !was);
      }}
      className="rounded text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
    >
      <CircleHelp aria-hidden="true" className="size-4" strokeWidth={1.8} />
    </button>
  );

  return (
    <div className="flex flex-col gap-3">
      <p className="flex items-center gap-2 text-[13px] text-body">
        What {name}'s agents say to each other and to you.
        {help}
      </p>
      {explained && (
        <p className="text-[13px] text-muted">
          Agents leave notes here: requests and discussion, and a note when a task starts, finishes or is blocked
          (open the task for its full answer). Each one was checked for keys, passwords and customer
          details before it was kept. You see every channel; each agent sees only its own. A conversation closes to
          agents after 10 messages or 24 hours; your reply reopens it. To give an agent new work, use its page on the
          Agents tab or the main chat.
        </p>
      )}
      {problem && (
        <p role="status" className="flex items-center gap-2 text-[13px] text-alert">
          <SquareX aria-hidden="true" className="size-4 shrink-0" strokeWidth={1.8} />
          {problem}
        </p>
      )}

      <Panel title={title} meta={asking.length > 0 ? String(asking.length) : undefined} bodyClassName="p-4">
        {asking.length === 0 ? (
          <p className="text-[13px] text-muted">Nothing needs your answer.</p>
        ) : (
          <ul aria-label="Waiting for your answer" className="flex flex-col gap-2">
            {asking.map((talk) => {
              const last = talk.messages[talk.messages.length - 1];
              return (
                <li key={talk.thread} className="rounded-md border border-line bg-panel p-3">
                  <p className="mb-1 text-xs text-muted">
                    <span className="rounded border border-line-strong bg-well px-2 py-px font-medium text-ink">
                      {CHANNEL_NAMES[talk.channel]}
                    </span>
                  </p>
                  {last && <Line message={last} titles={titles} onOpenTask={onOpenTask} />}
                  {replyControls(talk, "asking")}
                </li>
              );
            })}
          </ul>
        )}
      </Panel>

      <Panel title="Conversations" bodyClassName="flex flex-col gap-3 p-4">
        {reports && <p className="text-[13px] text-muted">The daily email report is on the Email tab.</p>}
        {items.length === 0 && !problem && <p className="text-[13px] text-muted">No messages yet.</p>}
        {channels.length > 1 && (
          <div role="group" aria-label="Channels" className="flex flex-wrap gap-1.5">
            {(["all", ...channels] as const).map((channel) => (
              <button
                key={channel}
                type="button"
                aria-pressed={shown === channel}
                onClick={() => {
                  setShown(channel);
                }}
                className={[
                  "rounded-md border px-2.5 py-1 text-xs font-medium",
                  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand",
                  shown === channel
                    ? "border-brand bg-brand-soft text-ink"
                    : "border-line-strong text-body hover:border-faint hover:text-ink",
                ].join(" ")}
              >
                {channel === "all" ? "All channels" : CHANNEL_NAMES[channel]}
              </button>
            ))}
          </div>
        )}
        {visible.length > 0 && (
          <ul aria-label="Conversations" className="flex flex-col gap-2">
            {visible.map((talk) => (
              <li key={talk.thread} className="rounded-md border border-line bg-panel p-3">
                <p className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted">
                  <span className="font-medium text-ink">{names(talk, titles)}</span>
                  <span className="rounded border border-line-strong bg-well px-2 py-px font-medium text-ink">
                    {CHANNEL_NAMES[talk.channel]}
                  </span>
                  {talk.closed && (
                    <span className="inline-flex items-center gap-1">
                      <Lock aria-hidden="true" className="size-3" />
                      Closed to agents
                    </span>
                  )}
                  {talk.customerSide && <span>Customer side: kept from cloud-model heads</span>}
                </p>
                {!talk.startShown && <p className="mb-2 text-xs text-muted">Earlier messages are not shown.</p>}
                <ol className="flex flex-col gap-2">
                  {talk.messages.map((message) => (
                    <li key={message.id} className={message.answers ? "border-l-2 border-line pl-3" : undefined}>
                      <Line message={message} titles={titles} onOpenTask={onOpenTask} />
                    </li>
                  ))}
                </ol>
                {replyControls(talk, "all")}
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </div>
  );
}
