import { Bot, Mic, SendHorizontal, Square, SquarePen } from "lucide-react";
import { useEffect, useId, useRef, useState, useSyncExternalStore } from "react";

import { ApiError, api, type ChatAnswer, type ModelChoice } from "../api";
import { type ChatThreads, DOCUMENT_SAMPLE_NOTE, SAMPLE_NOTE } from "../chatThreads";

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

// The answer as shown: the model's words, then the sample note and what it used (skills, reads).
// When product documents were used, the note says those are real and only the cards are samples.
export function answerText(answer: ChatAnswer): string {
  const documents = answer.used.some((label) => label.startsWith("Document: "));
  const sample = documents ? DOCUMENT_SAMPLE_NOTE : SAMPLE_NOTE;
  const notes = [answer.from_sample ? sample : null, answer.used.length > 0 ? `Used: ${answer.used.join(" · ")}` : null];
  return [answer.answer, ...notes.filter((note) => note !== null)].join("\n\n");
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
      <header className="flex flex-col gap-3 border-b border-line px-5 py-4">
        <div className="flex items-center gap-2">
          <Bot className="size-5 text-brand" aria-hidden="true" />
          <h2 className="font-semibold text-ink">Ask Agent Zaaheen</h2>
          <button
            type="button"
            disabled={loading || (messages.length === 0 && !waiting)}
            title="End this conversation and start a new one (it stays on record)"
            onClick={() => {
              void threads.newChat(projectId);
            }}
            className="ml-auto flex items-center gap-1.5 rounded-lg border border-line px-2.5 py-1 text-xs text-ink transition-colors hover:border-brand hover:bg-brand-soft disabled:cursor-not-allowed disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-brand"
          >
            <SquarePen className="size-3.5" aria-hidden="true" />
            New chat
          </button>
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor={selectId} className="text-xs text-muted">
            Model
          </label>
          <select
            id={selectId}
            value={model?.id ?? ""}
            onChange={(event) => {
              setModelId(event.target.value);
            }}
            className="rounded-lg border border-line bg-panel px-3 py-2 text-sm text-ink focus-visible:outline-2 focus-visible:outline-brand"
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
            <p className="text-xs text-faint">{model.note}</p>
          ) : (
            <p className="text-xs text-faint">No model list yet. The chat still answers that it is not connected.</p>
          )}
        </div>
      </header>

      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-5 py-4" aria-live="polite">
        {note !== null && <p className="text-xs text-muted">{note}</p>}
        {messages.length === 0 && loading ? (
          <p className="text-sm text-muted">Loading the conversation…</p>
        ) : messages.length === 0 ? (
          <div className="flex flex-col gap-3">
            <p className="text-sm text-muted">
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
                  className="rounded-full border border-line px-3 py-1.5 text-left text-sm text-ink transition-colors hover:border-brand hover:bg-brand-soft focus-visible:outline-2 focus-visible:outline-brand"
                >
                  {suggestion}
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((message) => (
            <p
              key={message.id}
              aria-busy={message.pending === true ? true : undefined}
              className={[
                "max-w-[90%] rounded-2xl px-3.5 py-2.5 text-sm whitespace-pre-wrap",
                message.from === "you" ? "self-end bg-brand text-on-brand" : "self-start bg-raised text-ink",
                message.pending === true ? "animate-pulse text-muted" : "",
              ].join(" ")}
            >
              <span className="sr-only">{message.from === "you" ? "You: " : "Agent Zaaheen: "}</span>
              {message.text}
            </p>
          ))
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
          className="min-h-11 flex-1 resize-none rounded-xl border border-line bg-panel px-3 py-2 text-sm text-ink placeholder:text-faint focus-visible:outline-2 focus-visible:outline-brand"
        />
        <button
          type="button"
          disabled
          title="Voice comes after typing works"
          aria-label="Voice (coming later)"
          className="grid size-11 place-items-center rounded-xl border border-line text-faint disabled:cursor-not-allowed"
        >
          <Mic className="size-5" aria-hidden="true" />
        </button>
        {waiting ? (
          <button
            type="button"
            aria-label="Stop"
            title="Stop this answer (the model stops working on it; nothing is kept)"
            onClick={() => {
              void threads.stop(projectId);
            }}
            className="grid size-11 place-items-center rounded-xl border border-line bg-panel text-ink transition-colors hover:border-brand hover:bg-brand-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
          >
            <Square className="size-4 fill-current" aria-hidden="true" />
          </button>
        ) : (
          <button
            type="submit"
            aria-label="Send"
            disabled={draft.trim() === ""}
            className="grid size-11 place-items-center rounded-xl bg-brand text-on-brand transition-opacity disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
          >
            <SendHorizontal className="size-5" aria-hidden="true" />
          </button>
        )}
      </form>
    </section>
  );
}
