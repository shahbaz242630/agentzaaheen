import { Lock, MessageSquare, Reply } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { ApiError, api, type BoardChannel, type BoardMessage } from "../api";

// The project's message board (ADR-038, F14 slices 1, 2a and 2b): notes agents leave each other and the Board.
// Requests and discussion, never orders. Every message passed the leak check before it was kept.
// The words were written by an agent or the Chairman: shown as plain text, never as markup.
// You see every channel; each agent sees only its own channels and "help" (and Claude-based heads
// never see customer-side conversations). A conversation closes to agents after 10 messages or 24 hours.
// You can write too (slice 2b): start a conversation in any channel, or answer one, which reopens it.
// Your words pass the same check as the agents' before they are kept.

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
  return `${roleName(message.role)} agent`;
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
      <p className="mt-1 whitespace-pre-wrap break-words text-sm text-ink">{message.body}</p>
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

  if (items === null) return <p className="text-sm text-muted">Loading the message board…</p>;

  return (
    <section aria-labelledby="board" className="flex flex-col gap-3">
      <h2 id="board" className="flex items-center gap-2 font-semibold text-ink">
        <MessageSquare aria-hidden="true" className="size-4" />
        Message board
      </h2>
      <p className="text-sm text-muted">
        Notes {name}'s agents leave each other and you: requests and discussion, never orders. Each one was checked
        for keys, passwords and customer details before it was kept. You see every channel; each agent sees only its
        own. A conversation closes to agents after 10 messages or 24 hours.
      </p>
      {problem && (
        <p role="status" className="text-sm text-alert">
          {problem}
        </p>
      )}
      <form
        aria-label="Write to the board"
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
        className="flex flex-col gap-2 rounded-lg border border-line bg-panel p-3"
      >
        {answering === null ? (
          <label className="flex items-center gap-2 text-xs text-muted">
            Channel
            <select
              value={channel}
              onChange={(event) => { setChannel(event.target.value as BoardChannel); }}
              className="rounded border border-line bg-panel px-2 py-1 text-xs text-ink"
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
              onClick={() => { setAnswering(null); }}
              className="font-medium text-brand-ink hover:underline"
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
          onChange={(event) => { setBody(event.target.value); }}
          placeholder="A note for the agents: a request or discussion, never an order."
          className="w-full rounded border border-line bg-panel px-2 py-1 text-sm text-ink"
        />
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label className="flex items-center gap-2 text-xs text-muted">
            <input type="checkbox" checked={asks} onChange={(event) => { setAsks(event.target.checked); }} />
            It asks for something
          </label>
          <button
            type="submit"
            disabled={sending || body.trim() === ""}
            className="rounded-lg bg-brand px-3 py-1 text-xs font-medium text-on-brand disabled:opacity-50"
          >
            {sending ? "Posting…" : answering === null ? "Post" : "Post answer"}
          </button>
        </div>
        {refusal && (
          <p role="alert" className="text-xs text-alert">
            {refusal}
          </p>
        )}
      </form>
      {items.length === 0 && !problem && <p className="text-sm text-muted">No messages yet.</p>}
      {channels.length > 1 && (
        <div role="group" aria-label="Channels" className="flex flex-wrap gap-1 self-start rounded-xl bg-raised p-1">
          {(["all", ...channels] as const).map((channel) => (
            <button
              key={channel}
              type="button"
              aria-pressed={shown === channel}
              onClick={() => { setShown(channel); }}
              className={`rounded-lg px-3 py-1 text-xs font-medium ${
                shown === channel ? "bg-panel text-ink shadow-sm" : "text-muted hover:text-ink"
              }`}
            >
              {channel === "all" ? "All channels" : CHANNEL_NAMES[channel]}
            </button>
          ))}
        </div>
      )}
      {visible.length > 0 && (
        <ul aria-label="Conversations" className="flex flex-col gap-2">
          {visible.map((talk) => (
            <li key={talk.thread} className="rounded-lg border border-line bg-panel p-3">
              <p className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted">
                <span className="rounded bg-raised px-2 py-0.5 font-medium text-ink">{CHANNEL_NAMES[talk.channel]}</span>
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
                  </li>
                ))}
              </ol>
              <button
                type="button"
                onClick={() => {
                  setAnswering(talk);
                  setRefusal(null);
                }}
                className="mt-2 inline-flex items-center gap-1 text-xs font-medium text-brand-ink hover:underline"
              >
                <Reply aria-hidden="true" className="size-3" />
                Answer
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
