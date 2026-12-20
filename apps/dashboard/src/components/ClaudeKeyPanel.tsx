// The Claude API key's own page on the Customize page's Keys tab (ADR-033, F10 slice 2c): paste it once,
// Windows Hello confirms that exact save, and it is sealed in the vault. The page never gets the key back:
// it shows only whether one is saved and when. Using the key needs no Windows Hello (the agents run
// unattended); only saving or replacing it does. The input waits behind "Replace" once a key is saved.
import { KeyRound, ScanFace, TriangleAlert } from "lucide-react";
import { useState } from "react";

import type { ClaudeKeyStatus } from "../api";
import { BUTTON_PRIMARY, FIELD_BOX, FIELD_BOX_INPUT, FIELD_BOX_LABEL } from "./ui/controlStyles";
import { DetailBox, ReplaceOpens, SavedLine, keyStatus } from "./ui/KeyDetail";
import { DetailPage } from "./ui/SlickCard";

interface Props {
  status: ClaudeKeyStatus;
  canSign: boolean;
  busy: boolean;
  onSave: (key: string) => void;
  onBack: () => void;
  back?: string;
}

const PREFIX = "sk-ant-";
export const CLAUDE_KEY_TITLE = "Claude API key";

export function claudeKeyStatus(status: ClaudeKeyStatus) {
  if (!status.vault && !status.saved) return { status: "Vault not ready", tone: "warn" as const };
  return keyStatus(status.saved && status.saved_at !== null);
}

export function ClaudeKeyPanel({ status, canSign, busy, onSave, onBack, back = "All keys" }: Props) {
  const saved = status.saved && status.saved_at !== null;
  return (
    <DetailPage
      back={back}
      onBack={onBack}
      icon={<KeyRound className="size-5" strokeWidth={1.8} />}
      title={CLAUDE_KEY_TITLE}
      subtitle={claudeKeyStatus(status).status}
    >
      <DetailBox title="What it does">
        <p>
          The agents use it for each call to Claude. Nothing calls Claude until it is saved. Using it never asks
          Windows Hello; only saving or replacing it does.
        </p>
      </DetailBox>
      <DetailBox title="Saved key">
        {saved ? (
          <>
            <SavedLine savedAt={status.saved_at} lead="Sealed in the vault" />
            <p className="text-muted">It is never shown again.</p>
          </>
        ) : (
          <p>No key saved yet. Paste it once; Windows Hello confirms the save, then it is sealed in the vault.</p>
        )}
        {!status.vault ? (
          <p className="flex items-start gap-2 text-ink">
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
            <span>
              The vault has no master key yet. Run{" "}
              <code className="font-mono text-xs">uv run python -m tools.vault_key make-key</code>, then restart
              Agent Zaaheen.
            </span>
          </p>
        ) : !canSign ? (
          <p className="text-muted">Set up your passkey first: saving the key needs Windows Hello.</p>
        ) : (
          <ReplaceOpens saved={saved}>
            {(done) => <ClaudeKeyForm saved={saved} busy={busy} onSave={onSave} done={done} />}
          </ReplaceOpens>
        )}
      </DetailBox>
    </DetailPage>
  );
}

function ClaudeKeyForm({ saved, busy, onSave, done }: { saved: boolean; busy: boolean; onSave: (key: string) => void; done: () => void }) {
  const [key, setKey] = useState("");
  const cleaned = key.trim();
  const looksRight = cleaned.startsWith(PREFIX) && cleaned.length > PREFIX.length && !/\s/.test(cleaned);
  return (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (!looksRight) return;
        onSave(cleaned);
        setKey(""); // never kept on the page after it is sent
        done();
      }}
    >
      <label className={`${FIELD_BOX} flex-1`}>
        <span className={FIELD_BOX_LABEL}>Key</span>
        <input
          type="password"
          value={key}
          onChange={(event) => {
            setKey(event.target.value);
          }}
          autoComplete="off"
          spellCheck={false}
          placeholder="sk-ant-…"
          className={FIELD_BOX_INPUT}
        />
      </label>
      <button type="submit" disabled={busy || !looksRight} className={BUTTON_PRIMARY}>
        <ScanFace className="size-4" aria-hidden="true" />
        {saved ? "Replace key" : "Save key"}
      </button>
      {cleaned.length > 0 && !looksRight && (
        <span className="w-full text-[13px] text-muted">Claude API keys start with {PREFIX} and have no spaces.</span>
      )}
    </form>
  );
}
