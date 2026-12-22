// The chat asks before it acts (ADR-SEC-019, ADR-048 step 2): one card per action the model wanted, showing what
// would happen in the server's own words, with three buttons. Nothing has happened until the person clicks: Allow
// once does it this one time; Always allow (where offered) also lets the same action on the same target run
// without asking in this chat, for 30 days, until revoked on Customize, Access, and needs Windows Hello. Every
// text here is plain text, never markup. The setup helper (ADR-SEC-021) adds a second card in the same frame,
// ChatOpenCard: it only opens one of our screens (Connect), so it asks nothing and changes nothing. The chat's email
// reply draft (ADR-SEC-002 amendment e) also sends `quote`: the reply's exact words, shown before Allow.
import { PlugZap, ShieldQuestion } from "lucide-react";
import { useState } from "react";

import { ApiError, api, type AskAnswer, type ChatAsk, type ChatOpen } from "../api";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { BUTTON, BUTTON_GHOST, BUTTON_PRIMARY } from "./ui/controlStyles";

// What each refusal means, in plain words.
const PROBLEM: Record<string, string> = {
  "chat_allow.unknown":
    "This question is no longer open (it was answered already, or the dashboard restarted). Ask the chat again.",
  "chat_allow.expired": "This question expired after 10 minutes, so nothing was done. Ask the chat again.",
  "chat_allow.not_yours": "Only the person who asked the chat can answer this.",
  "chat_allow.not_allowed": "Your role can't allow this, so nothing was done.",
  "chat_allow.never_always": "This kind of action asks every time, so it can't be always allowed.",
  "chat_allow.passkey_failed": "Windows Hello did not confirm it, so nothing was done. Please try again.",
  "chat_allow.needs_passkey": "This needs Windows Hello. Please try again.",
  "chat_allow.read_only": "Actions need the database. Start the dashboard with --switches.",
  "chat_allow.store_unavailable": "The database did not answer, so nothing was done. Is it running?",
};

// A refusal that leaves the question open, so the person may still choose another button.
const STILL_OPEN = new Set(["chat_allow.passkey_failed", "chat_allow.needs_passkey", "chat_allow.store_unavailable"]);

export function askProblem(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && PROBLEM[code]) ?? notDone(code, "That did not work, so nothing was done. Please try again.");
}

function stillOpen(failure: unknown): boolean {
  if (failure instanceof PasskeyProblem) return true;
  return failure instanceof ApiError && failure.code !== null && STILL_OPEN.has(failure.code);
}

const ENDED: Record<string, string> = {
  "chat_allow.denied": "Denied. Nothing was done.",
  "chat_allow.failed": "Allowed, but it failed. Nothing more was done.",
};

export function ChatAskCard({ ask }: { ask: ChatAsk }) {
  const [busy, setBusy] = useState(false);
  const [ended, setEnded] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  function answer(choice: AskAnswer) {
    setBusy(true);
    setError(null);
    const signed = choice !== "deny";
    const work =
      signed && (choice === "always" || ask.once_needs_passkey)
        ? withPasskeyIfNeeded(
            () => api.answerAsk(ask.ask_id, choice),
            () => api.askOptions(ask.ask_id, choice),
            (credential) => api.answerAsk(ask.ask_id, choice, credential),
          )
        : api.answerAsk(ask.ask_id, choice);
    work.then(
      (done) => {
        const always = choice === "always" ? " It will run without asking in this chat until revoked." : "";
        // A failure may say why in our own words (a project name already taken, say).
        const failed = done.verdict === "chat_allow.failed" && done.result ? `Allowed, but: ${done.result}` : null;
        setEnded(failed ?? ENDED[done.verdict] ?? `${done.result ?? "Done."}${always}`);
        setBusy(false);
      },
      (failure: unknown) => {
        if (!stillOpen(failure)) setEnded(askProblem(failure));
        else setError(askProblem(failure));
        setBusy(false);
      },
    );
  }

  return (
    <div
      role="group"
      aria-label="Agent Zaaheen asks before acting"
      className="mt-2 flex max-w-full flex-col gap-2 rounded-lg border border-line-strong bg-raised px-3 py-2.5 whitespace-normal"
    >
      <p className="flex items-start gap-2 text-[13px] text-ink">
        <ShieldQuestion className="mt-0.5 size-4 shrink-0 text-brand" aria-hidden="true" />
        <span>
          <span className="font-semibold">Allow this?</span> {ask.says}
        </span>
      </p>
      {ask.quote != null && (
        <section aria-label="The exact text" className="flex flex-col gap-1">
          <p className="text-xs text-muted">Exactly as it would be kept:</p>
          <pre className="max-h-64 overflow-auto rounded border border-line bg-well px-2.5 py-2 font-sans text-[13px] wrap-anywhere whitespace-pre-wrap text-ink">
            {ask.quote}
          </pre>
        </section>
      )}
      {ended !== null ? (
        <p role="status" className="text-[13px] text-body">
          {ended}
        </p>
      ) : (
        <>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                answer("deny");
              }}
              className={BUTTON_GHOST}
            >
              Deny
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                answer("once");
              }}
              className={BUTTON_PRIMARY}
            >
              Allow once
            </button>
            {ask.may_always && (
              <button
                type="button"
                disabled={busy}
                title="Run this same action without asking in this chat, for 30 days or until revoked (Customize, Access). Needs Windows Hello."
                onClick={() => {
                  answer("always");
                }}
                className={BUTTON}
              >
                Always allow
              </button>
            )}
          </div>
          <p className="text-xs text-muted">
            Nothing happens until you choose.{ask.once_needs_passkey ? " Allowing needs Windows Hello." : ""}
          </p>
          {error !== null && (
            <p role="alert" className="text-[13px] text-alert">
              {error}
            </p>
          )}
        </>
      )}
    </div>
  );
}

// A card that opens the Connect screen for one service in one project (ADR-SEC-021). Nothing is asked and nothing
// changes here: the person types any key, or signs in, on that screen with Windows Hello, never in the chat.
export function ChatOpenCard({ open, onOpen }: { open: ChatOpen; onOpen?: ((open: ChatOpen) => void) | undefined }) {
  return (
    <div
      role="group"
      aria-label="Agent Zaaheen offers a screen"
      className="mt-2 flex max-w-full flex-col gap-2 rounded-lg border border-line-strong bg-raised px-3 py-2.5 whitespace-normal"
    >
      <p className="flex items-start gap-2 text-[13px] text-ink">
        <PlugZap className="mt-0.5 size-4 shrink-0 text-brand" aria-hidden="true" />
        <span>{open.says}</span>
      </p>
      {onOpen ? (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => {
              onOpen(open);
            }}
            className={BUTTON_PRIMARY}
          >
            Open the Connect screen
          </button>
        </div>
      ) : (
        <p className="text-xs text-muted">Open Customize, Connectors to connect it.</p>
      )}
      <p className="text-xs text-muted">Keys and sign-ins are never typed into the chat.</p>
    </div>
  );
}
