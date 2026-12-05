import { Bot, FileText, Mic, SendHorizontal, Square, SquarePen } from "lucide-react";
import { Fragment, useEffect, useId, useRef, useState, useSyncExternalStore } from "react";

import { ApiError, api, type ChatAnswer, type ModelChoice } from "../api";
import { type ChatThreads, DOCUMENT_SAMPLE_NOTE, type Message, SAMPLE_NOTE } from "../chatThreads";
import { BUTTON, BUTTON_GHOST, BUTTON_PRIMARY, FIELD, FOCUS_RING, LABEL } from "./ui/controlStyles";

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
export function answerText(answer: ChatAnswer): string {
  const documents = answer.used.some((label) => label.startsWith("Document: "));
  const sample = documents ? DOCUMENT_SAMPLE_NOTE : SAMPLE_NOTE;
  const notes = [answer.from_sample ? sample : null, answer.used.length > 0 ? `Used: ${answer.used.join(" · ")}` : null];
  return [answer.answer, ...notes.filter((note) => note !== null)].join("\n\n");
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
  switch (reason) {
    case "chat.not_connected":
      return notConnectedReply(model, projectName);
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
}

const ICON_BUTTON = "size-[42px] shrink-0 px-0 py-0";

export function ChatPanel({ models, projectId, projectName, threads }: Props) {
  // Never fall back to an arbitrary (possibly cloud) model: only the local default.
  const fallback = models.find((m) => m.default && m.where === "local");
  const [modelId, setModelId] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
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

  function send(text: string) {
    const question = text.trim();
    if (question === "" || waiting) return;
    setDraft("");
    if (model?.available !== true) {
      threads.say(projectId, question, notConnectedReply(model, projectName));
      return;
    }
    const chosen = model;
    // The answer lands in this chat even if another project is open by then.
    threads.send(projectId, question, () =>
      api
        .ask(projectId, chosen.id, question)
        .then(answerText, (error: unknown) => failureReply(error, chosen, projectName)),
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
            }}
            className={`${FIELD} py-[7px]`}
          >
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
                {m.default ? " · default" : ""}
                {m.available ? "" : " · not connected"}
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
          messages.map((message) => <Bubble key={message.id} message={message} />)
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
            disabled={draft.trim() === ""}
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
// what it read as small tags under it ("Folder file: README.md"). Every text is plain text, never markup.
function Bubble({ message }: { message: Message }) {
  const mine = message.from === "you";
  const { body, used } = mine ? { body: message.text, used: [] } : splitUsed(message.text);
  return (
    <div className={`flex max-w-[92%] flex-col ${mine ? "items-end self-end" : "items-start self-start"}`}>
      <span aria-hidden="true" className="mb-1 text-xs text-muted">
        {mine ? "You" : "Agent Zaaheen"}
      </span>
      <div
        aria-busy={message.pending === true ? true : undefined}
        className={[
          "max-w-full text-[13.5px] break-words whitespace-pre-wrap",
          mine ? "rounded-lg border border-line-strong bg-raised px-[13px] py-2.5" : "",
          message.pending === true ? "animate-pulse text-muted" : "text-ink",
        ].join(" ")}
      >
        <span className="sr-only">{mine ? "You: " : "Agent Zaaheen: "}</span>
        {body}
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
      </div>
    </div>
  );
}
