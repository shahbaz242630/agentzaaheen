// Setting up Claude or GPT inside the chat (V1-REVIEW item 7, ADR-048 step 1). Two steps, each once:
// 1. the key: its own password field (never the chat box); your passkey confirms that exact save, then it
//    is sealed in the vault (the same save as Customize, Keys) and never shown again;
// 2. the notice: plainly, what goes to Anthropic or OpenAI; an owner or admin says yes, once per company.
// Then the chat answers with that model at once.
import { KeyRound, ScanFace, ShieldAlert } from "lucide-react";
import { useState } from "react";

import { ApiError, api, type ModelChoice } from "../api";
import { COMPANY_NAME, KEY_START, type KeyProvider, PROVIDER_NAME, keyFits } from "../keyShapes";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { BUTTON, BUTTON_PRIMARY, FIELD_BOX, FIELD_BOX_INPUT, FIELD_BOX_LABEL, NOTE_PLAIN, NOTE_WARN } from "./ui/controlStyles";

interface Props {
  model: ModelChoice;
  provider: KeyProvider;
  localLabel: string; // the local model's name, for "Keep using …"
  caughtKey: string | null; // a key caught in the chat box, moved here so it can be saved
  onModels: (models: ModelChoice[]) => void; // the menu as it stands after a save or a yes
  onLocal: () => void; // back to the local model
}

const SAVE: Record<KeyProvider, (key: string, credential?: unknown) => Promise<unknown>> = {
  anthropic: api.saveClaudeKey,
  openai: api.saveOpenAIKey,
};
const OPTIONS: Record<KeyProvider, (key: string) => Promise<Record<string, unknown>>> = {
  anthropic: api.claudeKeyOptions,
  openai: api.openaiKeyOptions,
};

// What went wrong, in words (the server sends a code, never the key).
export function setupProblem(failure: unknown, provider: KeyProvider): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  const name = PROVIDER_NAME[provider];
  switch (code?.replace(/^(claude|openai)_key\./, "key.")) {
    case "key.bad_key":
      return `That doesn't look like ${provider === "openai" ? "an" : "a"} ${name} API key (they start with ${KEY_START[provider]}). Copy it again.`;
    case "key.passkey_failed":
      return "Your passkey did not confirm it, so the key was not saved. Please try again.";
    case "key.no_vault":
      return "The vault has no master key yet, so no key can be saved here. Ask whoever runs the server to make one.";
    case "key.not_allowed":
    case "cloud_chat.not_allowed":
      return "Only an owner or admin can do this. Ask one of them, or keep using the local model.";
    case "key.read_only":
      return "Keys can't be saved on this copy (it has no database).";
    default:
      return notDone(code, `That did not work${code === null ? "" : ` (${code})`}. Nothing was changed.`);
  }
}

export function ChatCloudSetup({ model, provider, localLabel, caughtKey, onModels, onLocal }: Props) {
  const [key, setKey] = useState(caughtKey ?? "");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const name = PROVIDER_NAME[provider];
  const company = COMPANY_NAME[provider];
  const cleaned = key.trim();
  const fits = keyFits(provider, cleaned);

  function run(step: () => Promise<ModelChoice[]>) {
    setBusy(true);
    setProblem(null);
    step().then(
      (models) => {
        setBusy(false);
        onModels(models);
      },
      (failure: unknown) => {
        setBusy(false);
        setProblem(setupProblem(failure, provider));
      },
    );
  }

  function saveKey() {
    if (!fits) return;
    const pasted = cleaned;
    setKey(""); // never kept on the page once it is sent
    run(async () => {
      await withPasskeyIfNeeded(
        () => SAVE[provider](pasted),
        () => OPTIONS[provider](pasted),
        (credential) => SAVE[provider](pasted, credential),
      );
      return api.models();
    });
  }

  return (
    <section aria-label={`Set up ${model.label}`} className="flex flex-col gap-3 border-b border-line px-4 py-3">
      {model.needs_key ? (
        <form
          className="flex flex-col gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            saveKey();
          }}
        >
          <p className="inline-flex items-center gap-1.5 text-[13.5px] font-semibold text-ink">
            <KeyRound className="size-4 text-brand" aria-hidden="true" />
            Add your {name} key
          </p>
          <p className="text-[13px] text-body">
            Paste it here, not in the chat box. Your passkey confirms the save; then it is sealed in the vault and
            never shown again.
          </p>
          <label className={FIELD_BOX}>
            <span className={FIELD_BOX_LABEL}>{name} key</span>
            <input
              type="password"
              value={key}
              onChange={(event) => {
                setKey(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              placeholder={`${KEY_START[provider]}…`}
              className={FIELD_BOX_INPUT}
            />
          </label>
          {cleaned.length > 0 && !fits && (
            <p className="text-[13px] text-muted">
              {name} API keys start with {KEY_START[provider]} and have no spaces.
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="submit" disabled={busy || !fits} className={BUTTON_PRIMARY}>
              <ScanFace className="size-4" aria-hidden="true" />
              Save with passkey
            </button>
            <button type="button" onClick={onLocal} className={BUTTON}>
              Keep using {localLabel}
            </button>
          </div>
        </form>
      ) : (
        <div className={`${NOTE_WARN} flex flex-col gap-2`}>
          <p className="inline-flex items-center gap-1.5 font-semibold">
            <ShieldAlert className="size-4 text-warn" aria-hidden="true" />
            Before {name} answers
          </p>
          <p>
            Your questions, this conversation and the project facts on this page (cards, summaries, and documents
            found for a question) are sent to {company} to answer them.
          </p>
          <p>
            Customer names, email addresses, card numbers and customer IDs are checked first: a question that holds
            any is not sent. Your private server folders never go. What it costs counts against the monthly limit.
          </p>
          <p className="text-muted">Asked once for {company}. Only an owner or admin can say yes.</p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                run(() => api.acceptCloudNotice(model.id));
              }}
              className={BUTTON_PRIMARY}
            >
              I understand, use {name}
            </button>
            <button type="button" onClick={onLocal} className={BUTTON}>
              Keep using {localLabel}
            </button>
          </div>
        </div>
      )}
      {problem !== null && (
        <p role="alert" className={NOTE_PLAIN}>
          {problem}
        </p>
      )}
    </section>
  );
}
