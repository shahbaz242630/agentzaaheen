import { Lock, Mail, MessageSquare, Reply, SquareX } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { ApiError, api, type BoardChannel, type BoardMessage } from "../api";
import { BTN_PRIMARY, FIELD } from "./ui/AgentsKit";
import { Panel } from "./ui/Panel";

// The project's message board (ADR-038, F14 slices 1, 2a and 2b): notes agents leave each other and the Board.
// Requests and discussion, never orders. Every message passed the leak check before it was kept.
// The words were written by an agent or the Chairman: shown as plain text, never as markup.
// You see every channel; each agent sees only its own channels and "help" (and Claude-based heads
// never see customer-side conversations). A conversation closes to agents after 10 messages or 24 hours.
// You can write too (slice 2b): start a conversation in any channel, or answer one, which reopens it.
// Your words pass the same check as the agents' before they are kept.
// Every morning the email report (written by code) gives the project's mailboxes in counts. Which emails wait
// for a person (their senders and subjects: a customer's words) is read on request, for owners and admins
// only, and shown as plain text like everything else here.

const MAX_CHARS = 1000;

// Why your message was not kept, in plain words.
function notKept(failure: unknown): string {
  if (failure instanceof ApiError) {
    if (failure.code === "board.held_back")
      return "Not kept: it held a key, a password, customer details or a customer's name. Write it again without them.";
    if (failure.code === "board.no_such_message") return "That conversation is no longer on this board.";
    if (failure.status === 503) return "The laptop database did not answer. Is it running?";
  }
  return "Your message could not be kept. Please try again.";
}

// A read that fails says so quietly (it is background information, not something to act on now).
function said(failure: unknown): string {
  if (failure instanceof ApiError && failure.status === 503) return "The laptop database did not answer. Is it running?";
  return "The message board could not be read. Please try again.";
}

// "research-competitors" -> "Research competitors"
function roleName(role: string | null): string {
  if (role === null) return "An agent";
  const words = role.replaceAll("-", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function who(message: BoardMessage): string {
  if (message.author === "chairman") return "You";
  if (message.author === "secretary") return "Board Secretary (weekly minutes)";
  if (message.author === "email-report") return "Email report (written by code)";
  return `${roleName(message.role)} agent`;
}

// Why the waiting emails could not be shown, in plain words.
function notShown(failure: unknown): string {
  if (failure instanceof ApiError && (failure.status === 403 || failure.status === 401))
    return "Only the project's owners and admins see which emails wait.";
  if (failure instanceof ApiError && failure.status === 503) return "The laptop database did not answer. Is it running?";
  return "The waiting emails could not be read. Please try again.";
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

function Line({ message }: { message: BoardMessage }) {
  return (
    <>
      <p className="text-xs text-muted">
        <span className="font-medium text-ink">{who(message)}</span>
        {" · "}
        {message.kind === "request" ? "Request" : "Discussion"}
        {" · "}
        <time dateTime={message.posted_at}>{new Date(message.posted_at).toLocaleString()}</time>
      </p>
      <p
        className={[
          "mt-1 text-[13px] break-words whitespace-pre-wrap text-ink",
          message.author === "email-report" ? "max-h-96 overflow-y-auto" : "",
        ].join(" ")}
      >
        {message.body}
      </p>
    </>
  );
}

interface Props {
  slug: string;
  name: string;
}

export function BoardPanel({ slug, name }: Props) {
  const [items, setItems] = useState<BoardMessage[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [shown, setShown] = useState<BoardChannel | "all">("all");
  const [channel, setChannel] = useState<BoardChannel>("project");
  const [asks, setAsks] = useState(false);
  const [body, setBody] = useState("");
  const [answering, setAnswering] = useState<Conversation | null>(null);
  const [sending, setSending] = useState(false);
  const [refusal, setRefusal] = useState<string | null>(null);
  const [revealing, setRevealing] = useState(false);
  const [unrevealed, setUnrevealed] = useState<string | null>(null);

  // The email reports in full (owners and admins): each replaces its counts-only copy, by id.
  async function reveal() {
    if (revealing) return;
    setRevealing(true);
    setUnrevealed(null);
    try {
      const full = new Map((await api.readEmailReports(slug)).map((m) => [m.id, m]));
      setItems((before) => (before ?? []).map((m) => full.get(m.id) ?? m));
    } catch (failure: unknown) {
      setUnrevealed(notShown(failure));
    } finally {
      setRevealing(false);
    }
  }

  async function send() {
    const words = body.trim();
    if (words === "" || sending) return;
    setSending(true);
    setRefusal(null);
    try {
      const kept = await api.postToBoard(slug, {
        channel: answering?.channel ?? channel,
        kind: asks ? "request" : "discussion",
        body: words,
        reply_to: answering?.thread ?? null,
      });
      setItems((before) => [kept, ...(before ?? [])]);
      setBody("");
      setAsks(false);
      setAnswering(null);
    } catch (failure: unknown) {
      setRefusal(notKept(failure));
    } finally {
      setSending(false);
    }
  }

  useEffect(() => {
    let live = true;
    api.board(slug).then(
      (data) => {
        if (live) setItems(data);
      },
      (failure: unknown) => {
        if (live) {
          setItems([]);
          setProblem(said(failure));
        }
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  const talks = useMemo(() => conversations(items ?? []), [items]);
  const channels = useMemo(() => [...new Set(talks.map((t) => t.channel))], [talks]);
  const visible = shown === "all" ? talks : talks.filter((t) => t.channel === shown);

  const title = (
    <span className="flex items-center gap-2">
      <MessageSquare aria-hidden="true" className="size-4 text-brand" strokeWidth={1.8} />
      Message board
    </span>
  );

  if (items === null) {
    return (
      <Panel title={title}>
        <p className="text-[13px] text-muted">Loading the message board…</p>
      </Panel>
    );
  }

  return (
    <Panel title={title} bodyClassName="flex flex-col gap-3 p-4">
      <p className="text-[13px] text-body">
        Notes {name}'s agents leave each other and you: requests and discussion, never orders. Each one was checked
        for keys, passwords and customer details before it was kept. You see every channel; each agent sees only its
        own. A conversation closes to agents after 10 messages or 24 hours.
      </p>
      {problem && (
        <p role="status" className="flex items-center gap-2 text-[13px] text-alert">
          <SquareX aria-hidden="true" className="size-4 shrink-0" strokeWidth={1.8} />
          {problem}
        </p>
      )}
      <form
        aria-label="Write to the board"
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
        className="flex flex-col gap-2 rounded-md border border-line bg-raised p-3"
      >
        {answering === null ? (
          <label className="flex items-center gap-2 text-xs text-muted">
            Channel
            <select
              value={channel}
              onChange={(event) => {
                setChannel(event.target.value as BoardChannel);
              }}
              className={`${FIELD} py-1 text-xs`}
            >
              {(Object.keys(CHANNEL_NAMES) as BoardChannel[]).map((value) => (
                <option key={value} value={value}>
                  {CHANNEL_NAMES[value]}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <p className="flex flex-wrap items-center gap-2 text-xs text-muted">
            <span>
              Answering in {CHANNEL_NAMES[answering.channel]}:{" "}
              <span className="text-ink">"{answering.messages[0]?.body.slice(0, 80)}"</span>
            </span>
            {answering.closed && <span>Your answer reopens it for agents.</span>}
            <button
              type="button"
              onClick={() => {
                setAnswering(null);
              }}
              className="rounded font-medium text-brand-ink hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
            >
              Cancel
            </button>
          </p>
        )}
        <textarea
          aria-label="Your message"
          value={body}
          maxLength={MAX_CHARS}
          rows={2}
          onChange={(event) => {
            setBody(event.target.value);
          }}
          placeholder="A note for the agents: a request or discussion, never an order."
          className={`${FIELD} block w-full resize-y`}
        />
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label className="flex items-center gap-2 text-xs text-muted">
            <input
              type="checkbox"
              checked={asks}
              onChange={(event) => {
                setAsks(event.target.checked);
              }}
              className="size-4 accent-brand"
            />
            It asks for something
          </label>
          <button type="submit" disabled={sending || body.trim() === ""} className={BTN_PRIMARY}>
            {sending ? "Posting…" : answering === null ? "Post" : "Post answer"}
          </button>
        </div>
        {refusal && (
          <p role="alert" className="flex items-center gap-2 text-xs text-alert">
            <SquareX aria-hidden="true" className="size-3.5 shrink-0" strokeWidth={1.8} />
            {refusal}
          </p>
        )}
      </form>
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
                    <Line message={message} />
                    {message.detail_hidden === true && (
                      <button
                        type="button"
                        disabled={revealing}
                        onClick={() => {
                          void reveal();
                        }}
                        className="mt-2 inline-flex items-center gap-1 rounded text-xs font-medium text-brand-ink hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:opacity-60"
                      >
                        <Mail aria-hidden="true" className="size-3" />
                        {revealing ? "Reading…" : "Show the waiting emails"}
                      </button>
                    )}
                    {message.detail_hidden === true && unrevealed && (
                      <p role="status" className="mt-1 text-xs text-muted">
                        {unrevealed}
                      </p>
                    )}
                  </li>
                ))}
              </ol>
              <button
                type="button"
                onClick={() => {
                  setAnswering(talk);
                  setRefusal(null);
                }}
                className="mt-2 inline-flex items-center gap-1 rounded text-xs font-medium text-brand-ink hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
              >
                <Reply aria-hidden="true" className="size-3" />
                Answer
              </button>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
