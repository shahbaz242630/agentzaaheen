import { Bot, FileText, Mic, SendHorizontal, Square, SquarePen } from "lucide-react";
import { Fragment, useEffect, useId, useRef, useState, useSyncExternalStore } from "react";

import { ApiError, api, type ChatAnswer, type ChatOpen, type ModelChoice } from "../api";
import { type ChatThreads, DOCUMENT_SAMPLE_NOTE, type Message, type Reply, SAMPLE_NOTE } from "../chatThreads";
import { type FoundKey, PROVIDER_NAME, findKey } from "../keyShapes";
import { OUTER_SIGN_IN_ENDED, OUTER_SIGN_IN_WORDS } from "../outerSignIn";
import { ChatAskCard, ChatOpenCard } from "./ChatAskCard";
import { ChatCloudSetup } from "./ChatCloudSetup";
import { ChatMarkdown } from "./ChatMarkdown";
import { BUTTON, BUTTON_GHOST, BUTTON_PRIMARY, FIELD, FOCUS_RING, LABEL, NOTE_WARN } from "./ui/controlStyles";

export { DOCUMENT_SAMPLE_NOTE, SAMPLE_NOTE };

export const SUGGESTIONS = [
  "Summarise yesterday's actions",
  "What is escalated to me?",
  "How is revenue this week?",
] as const;

// A model that is not connected answers honestly instead of pretending.
export function notConnectedReply(model: ModelChoice | undefined, projectName: string | null): string {
  const who = model ? model.label : "The model";
  const where = projectName === null ? "all your workspaces" : projectName;
  return (
    `${who} is not connected yet, so I can't answer for real. ` +
    `Once it is, I'll answer from the audit log and the cards for ${where}, and anything I would do ` +
    "becomes a proposal for you to approve."
  );
}

const USED_MARK = "\n\nUsed: ";

// The answer as shown: the model's words, then the sample note and what it used (skills, reads).
// When product documents were used, the note says those are real and only the cards are samples.
export function answerText(answer: Omit<ChatAnswer, "asks" | "done" | "opens">): string {
  const documents = answer.used.some((label) => label.startsWith("Document: "));
  const sample = documents ? DOCUMENT_SAMPLE_NOTE : SAMPLE_NOTE;
  const notes = [answer.from_sample ? sample : null, answer.used.length > 0 ? `Used: ${answer.used.join(" · ")}` : null];
  return [answer.answer, ...notes.filter((note) => note !== null)].join("\n\n");
}

// The answer with its questions before acting and what ran under a standing "Always allow" (ADR-SEC-019).
export function answerReply(answer: Omit<ChatAnswer, "opens"> & Partial<Pick<ChatAnswer, "opens">>): Reply {
  return { text: answerText(answer), asks: answer.asks, done: answer.done, opens: answer.opens ?? [] };
}

// An answer's last paragraph "Used: a · b" (what it read: skills, documents, folder files), split off so each
// label shows as a small tag. The labels stay plain text and are never links.
export function splitUsed(text: string): { body: string; used: string[] } {
  const at = text.lastIndexOf(USED_MARK);
  if (at === -1) return { body: text, used: [] };
  const tail = text.slice(at + USED_MARK.length);
  if (tail.includes("\n") || tail.trim() === "") return { body: text, used: [] };
  return { body: text.slice(0, at), used: tail.split(" · ") };
}

// What went wrong, in words: the server sends a code, never the question or answer.
export function failureReply(error: unknown, model: ModelChoice | undefined, projectName: string | null): string {
  const reason = error instanceof ApiError ? error.code : null;
  const who = model?.label ?? "The model";
  switch (reason) {
    case "chat.not_connected":
      return notConnectedReply(model, projectName);
    case "chat.key_in_question":
      return "That looked like a secret key, so it was not sent to any model and not kept in this chat.";
    case "chat.needs_key":
    case "chat.needs_notice":
      return `${who} is not set up yet. Finish the box above the chat, then ask again.`;
    case "model.customer_data":
      return (
        `Not sent to ${who}: the question, this conversation or the project facts hold a customer's details, ` +
        "or the customer-name check is not set up yet (Customize, Settings, Customer names). Start a New chat " +
        "without them, or ask the local model."
      );
    case "model.secret":
      return `Not sent to ${who}: something in this conversation looks like a secret key. Start a New chat.`;
    case "model.use_cap_reached":
    case "model.total_stop_reached":
      return "This month's limit for cloud models is reached, so nothing was sent. The local model still answers.";
    case "model.declined":
      return `${who} declined to answer this one. Try asking another way.`;
    case "net.auth":
      return model?.where === "cloud"
        ? `${who} refused the saved key. Paste a new key in the box above.`
        : "The model server refused our key. Check the model key under Customize, Keys.";
    case "net.rate_limited":
      return `${who} is busy right now. Ask again in a minute.`;
    case OUTER_SIGN_IN_ENDED:
      return `Your question was not sent. ${OUTER_SIGN_IN_WORDS}`;
    case "chat.stopped":
      return "Stopped. Nothing from this question was kept.";
    case "chat.busy":
      return "Several questions are already waiting for the model. Ask again in a moment.";
    case "net.timeout":
      return "The model took too long to answer. Try a shorter question, or ask again.";
    case "net.unavailable":
      return "The model server isn't running. Start it with the local model tool, then ask again.";
    default:
      return `Something went wrong asking the model${reason === null ? "" : ` (${reason})`}. Nothing was changed.`;
  }
}

interface Props {
  models: readonly ModelChoice[];
  projectId: string | null;
  projectName: string | null;
  threads: ChatThreads; // every chat's conversation, kept while signed in (F19 slice 3)
  onModels?: (models: ModelChoice[]) => void; // the menu after a cloud model's key or notice (V1-REVIEW 7)
  onOpen?: (open: ChatOpen) => void; // a setup card's "Open the Connect screen" (ADR-SEC-021)
}

// Whether a cloud model still needs its key or its notice before it can answer.
function needsSetup(model: ModelChoice | undefined): boolean {
  return model?.provider != null && (model.needs_key || model.needs_notice);
}

const ICON_BUTTON = "size-[42px] shrink-0 px-0 py-0";

export function ChatPanel({ models, projectId, projectName, threads, onModels, onOpen }: Props) {
  // Never fall back to an arbitrary (possibly cloud) model: only the local default.
  const fallback = models.find((m) => m.default && m.where === "local");
  const [modelId, setModelId] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  // A key caught in the chat box (V1-REVIEW item 7): never sent, never kept; offered to the key box instead.
  const [caught, setCaught] = useState<FoundKey | null>(null);
  const thread = useSyncExternalStore(threads.subscribe, () => threads.get(projectId));
  const { messages, waiting, loading, note } = thread;
  const endRef = useRef<HTMLDivElement>(null);
  const selectId = useId();
  const inputId = useId();

  const model = models.find((m) => m.id === modelId) ?? fallback;

  useEffect(() => {
    threads.open(projectId);
  }, [threads, projectId]);

  useEffect(() => {
    const end = endRef.current;
    // jsdom (tests) has no scrollIntoView.
    if (end !== null && "scrollIntoView" in end) end.scrollIntoView({ block: "end" });
  }, [messages]);

  // A key in the chat box goes nowhere: the box is emptied and, for a Claude or OpenAI key, that model's key
  // box opens with it, so it can be saved in the vault instead.
  function caughtKey(found: FoundKey) {
    setDraft("");
    setCaught(found);
    const target = found.provider === null ? undefined : models.find((m) => m.provider === found.provider);
    if (target !== undefined) setModelId(target.id);
  }

  function send(text: string) {
    const question = text.trim();
    if (question === "" || waiting) return;
    const found = findKey(question);
    if (found !== null) {
      caughtKey(found);
      return;
    }
    if (needsSetup(model)) return; // the box above the chat says what is missing
    setDraft("");
    if (model?.available !== true) {
      threads.say(projectId, question, notConnectedReply(model, projectName));
      return;
    }
    const chosen = model;
    // The answer lands in this chat even if another project is open by then. Its words show as they are
    // written; the checked answer the server ends with replaces them.
    threads.send(projectId, question, (grow) =>
      api
        .askStream(projectId, chosen.id, question, grow)
        .then(answerReply, (error: unknown) => failureReply(error, chosen, projectName)),
    );
  }

  return (
    <section aria-label="Ask Agent Zaaheen" className="flex h-full min-h-0 flex-col">
      <header className="flex flex-col gap-3 border-b border-line px-4 py-3">
        <div className="flex items-center gap-2.5">
          <Bot className="size-[18px] text-brand" strokeWidth={1.8} aria-hidden="true" />
          <h2 className="text-[15px] font-semibold tracking-[-0.015em] text-ink">Ask Agent Zaaheen</h2>
          <button
            type="button"
            disabled={loading || (messages.length === 0 && !waiting)}
            title="End this conversation and start a new one (it stays on record)"
            onClick={() => {
              void threads.newChat(projectId);
            }}
            className={`ml-auto ${BUTTON_GHOST}`}
          >
            <SquarePen className="size-3.5" aria-hidden="true" />
            New chat
          </button>
        </div>
        <div>
          <label htmlFor={selectId} className={LABEL}>
            Model
          </label>
          <select
            id={selectId}
            value={model?.id ?? ""}
            onChange={(event) => {
              setModelId(event.target.value);
              setCaught(null);
            }}
            className={`${FIELD} py-[7px]`}
          >
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
                {m.default ? " · default" : ""}
                {m.available ? "" : m.provider != null && (m.needs_key || m.needs_notice) ? " · set up" : " · not connected"}
              </option>
            ))}
          </select>
          {model ? (
            <p className="mt-1.5 text-xs text-muted">{model.note}</p>
          ) : (
            <p className="mt-1.5 text-xs text-muted">
              No model list yet. The chat still answers that it is not connected.
            </p>
          )}
        </div>
      </header>

      {caught !== null && (
        <div role="alert" className={`${NOTE_WARN} mx-4 mt-3 flex flex-col gap-2`}>
          <p>
            {caught.provider === null
              ? "That looks like a secret key, so it was not sent to any model and not kept in this chat. If it is a real key, it is safest to replace it where it came from."
              : `That looks like your ${PROVIDER_NAME[caught.provider]} key, so it was not sent to any model and not kept in this chat. Save it in the box below instead.`}
          </p>
          <button
            type="button"
            onClick={() => {
              setCaught(null);
            }}
            className={`${BUTTON_GHOST} self-start`}
          >
            Dismiss
          </button>
        </div>
      )}
      {model?.provider != null && (needsSetup(model) || caught?.provider === model.provider) && (
        <ChatCloudSetup
          key={`${model.id}-${caught?.key ?? ""}`}
          model={caught?.provider === model.provider ? { ...model, needs_key: true } : model}
          provider={model.provider}
          localLabel={fallback?.label ?? "the local model"}
          caughtKey={caught?.provider === model.provider ? caught.key : null}
          onModels={(next) => {
            setCaught(null);
            onModels?.(next);
          }}
          onLocal={() => {
            setCaught(null);
            setModelId(fallback?.id ?? null);
          }}
        />
      )}

      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-4 py-[18px]" aria-live="polite">
        {note !== null && <p className="text-xs text-muted">{note}</p>}
        {messages.length === 0 && loading ? (
          <p className="text-[13px] text-muted">Loading the conversation…</p>
        ) : messages.length === 0 ? (
          <div className="flex flex-col gap-3">
            <p className="text-[13px] text-muted">
              Ask about {projectName ?? "all your workspaces (the Board)"} by typing. Voice comes after typing works.
            </p>
            <div className="flex flex-col items-start gap-2">
              {SUGGESTIONS.map((suggestion) => (
                <button
                  key={suggestion}
                  type="button"
                  disabled={waiting}
                  onClick={() => {
                    send(suggestion);
                  }}
                  className={`rounded-md border border-dashed border-line-strong px-3 py-2 text-left text-[13px] text-body transition-colors hover:border-brand hover:text-ink disabled:cursor-not-allowed disabled:opacity-45 ${FOCUS_RING}`}
                >
                  {suggestion}
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((message) => <Bubble key={message.id} message={message} onOpen={onOpen} />)
        )}
        <div ref={endRef} />
      </div>

      <form
        className="flex items-end gap-2 border-t border-line p-3"
        onSubmit={(event) => {
          event.preventDefault();
          send(draft);
        }}
      >
        <label htmlFor={inputId} className="sr-only">
          Message
        </label>
        <textarea
          id={inputId}
          rows={2}
          value={draft}
          maxLength={2000}
          placeholder="Type a question…"
          onChange={(event) => {
            setDraft(event.target.value);
          }}
          onPaste={(event) => {
            // Caught as it is pasted, so a key never even sits in the chat box.
            const found = findKey(event.clipboardData.getData("text"));
            if (found === null) return;
            event.preventDefault();
            caughtKey(found);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              send(draft);
            }
          }}
          className={`${FIELD} min-h-[42px] flex-1 resize-none`}
        />
        <button
          type="button"
          disabled
          title="Voice comes after typing works"
          aria-label="Voice (coming later)"
          className={`${BUTTON} ${ICON_BUTTON}`}
        >
          <Mic className="size-4" aria-hidden="true" />
        </button>
        {waiting ? (
          <button
            type="button"
            aria-label="Stop"
            title="Stop this answer (the model stops working on it; nothing is kept)"
            onClick={() => {
              void threads.stop(projectId);
            }}
            className={`${BUTTON} ${ICON_BUTTON}`}
          >
            <Square className="size-3.5 fill-current" aria-hidden="true" />
          </button>
        ) : (
          <button
            type="submit"
            aria-label="Send"
            disabled={draft.trim() === "" || needsSetup(model)}
            className={`${BUTTON_PRIMARY} ${ICON_BUTTON}`}
          >
            <SendHorizontal className="size-4" aria-hidden="true" />
          </button>
        )}
      </form>
    </section>
  );
}

// One message (design A2): yours on the right in a raised bubble; Agent Zaaheen's on the left, open, with
// what it read as small tags under it ("Folder file: README.md"). Yours is plain text; the answer's simple
// markdown (bold, italic, code, lists) shows as formatting, built from React text, never HTML or links.
function Bubble({ message, onOpen }: { message: Message; onOpen?: ((open: ChatOpen) => void) | undefined }) {
  const mine = message.from === "you";
  const { body, used } = mine ? { body: message.text, used: [] } : splitUsed(message.text);
  // The placeholder ("Thinking…") is ours, not the model's, so it stays plain text.
  const plain = mine || (message.pending === true && message.growing !== true);
  return (
    <div className={`flex max-w-[92%] flex-col ${mine ? "items-end self-end" : "items-start self-start"}`}>
      <span aria-hidden="true" className="mb-1 text-xs text-muted">
        {mine ? "You" : "Agent Zaaheen"}
      </span>
      <div
        data-message={message.from}
        aria-busy={message.pending === true ? true : undefined}
        className={[
          "max-w-full text-[13.5px] break-words whitespace-pre-wrap",
          mine ? "rounded-lg border border-line-strong bg-raised px-[13px] py-2.5" : "",
          message.pending === true && message.growing !== true ? "animate-pulse text-muted" : "text-ink",
        ].join(" ")}
      >
        <span className="sr-only">{mine ? "You: " : "Agent Zaaheen: "}</span>
        {plain ? body : <ChatMarkdown text={body} />}
        {used.length > 0 && (
          <span className="mt-2 flex flex-wrap gap-1.5 whitespace-normal">
            <span className="sr-only">{USED_MARK}</span>
            {used.map((label, index) => (
              <Fragment key={`${label}-${String(index)}`}>
                {index > 0 && <span className="sr-only"> · </span>}
                <span className="inline-flex max-w-full items-center gap-1.5 rounded border border-line-strong px-2 py-0.5 font-mono text-xs break-all text-body">
                  <FileText className="size-[13px] shrink-0" aria-hidden="true" />
                  {label}
                </span>
              </Fragment>
            ))}
          </span>
        )}
        {message.done?.map((done, index) => (
          <span
            key={`done-${String(index)}`}
            role="status"
            className="mt-2 block rounded-lg border border-line px-3 py-2 text-[13px] whitespace-normal text-body"
          >
            Always allowed, so done without asking: {done.says} {done.result}
          </span>
        ))}
        {message.asks?.map((ask) => (
          <ChatAskCard key={ask.ask_id} ask={ask} />
        ))}
        {message.opens?.map((open, index) => (
          <ChatOpenCard key={`open-${String(index)}`} open={open} onOpen={onOpen} />
        ))}
      </div>
    </div>
  );
}
