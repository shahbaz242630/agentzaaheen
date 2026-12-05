// The Claude API key's place on the Customize page (ADR-033, F10 slice 2c): paste
// it once, Windows Hello confirms that exact save, and it is sealed in the vault.
// The page never gets the key back: it shows only whether one is saved and when.
// Using the key needs no Windows Hello (the agents run unattended); only saving
// or replacing it does.
import { ScanFace, KeyRound, ShieldCheck, TriangleAlert } from "lucide-react";
import { useState } from "react";

import type { ClaudeKeyStatus } from "../api";
import { ago } from "../format";
import { BUTTON_PRIMARY, FIELD_BOX, FIELD_BOX_INPUT, FIELD_BOX_LABEL } from "./ui/controlStyles";
import { KeySaved, KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

interface Props {
  status: ClaudeKeyStatus;
  canSign: boolean;
  busy: boolean;
  onSave: (key: string) => void;
}

const PREFIX = "sk-ant-";

export function ClaudeKeyPanel({ status, canSign, busy, onSave }: Props) {
  const [key, setKey] = useState("");
  const cleaned = key.trim();
  const looksRight = cleaned.startsWith(PREFIX) && cleaned.length > PREFIX.length && !/\s/.test(cleaned);
  return (
    <Panel
      title={<KeyTitle icon={KeyRound}>Claude API key</KeyTitle>}
      actions={
        <span className="ml-auto">
          <KeySaved saved={status.saved && status.saved_at !== null} />
        </span>
      }
      bodyClassName="flex flex-col gap-3 p-4"
    >
      {status.saved && status.saved_at !== null ? (
        <p className="inline-flex items-start gap-1.5 text-[13px] text-body">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
          Saved {ago(status.saved_at)}, sealed in the vault. Agents open it for each call; it is never shown again.
        </p>
      ) : (
        <p className="text-[13px] text-body">
          No key saved yet. Paste it once; Windows Hello confirms the save, then it is sealed in the vault. Nothing
          calls Claude until it is saved.
        </p>
      )}
      {!status.vault ? (
        <p className="flex items-start gap-2 text-[13px] text-ink">
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
          <span>
            The vault has no master key yet. Run{" "}
            <code className="font-mono text-xs">uv run python -m tools.vault_key make-key</code>, then restart the
            dashboard.
          </span>
        </p>
      ) : !canSign ? (
        <p className="text-[13px] text-muted">Set up your passkey first: saving the key needs Windows Hello.</p>
      ) : (
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!looksRight) return;
            onSave(cleaned);
            setKey(""); // never kept on the page after it is sent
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
            {status.saved ? "Replace key" : "Save key"}
          </button>
          {cleaned.length > 0 && !looksRight && (
            <span className="w-full text-[13px] text-muted">
              Claude API keys start with {PREFIX} and have no spaces.
            </span>
          )}
        </form>
      )}
    </Panel>
  );
}
