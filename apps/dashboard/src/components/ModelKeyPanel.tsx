// Our server model's own key on the Customize page (F10 slice 6): the server's
// model answers only calls that carry it, on top of the Cloudflare token above.
// Paste it once, Windows Hello confirms that exact save, and it is sealed in its
// own place in the vault. The page never gets the key back: it shows only whether
// one is saved and when. Using it needs no Windows Hello.
import { Cpu, ScanFace, ShieldCheck } from "lucide-react";
import { useState } from "react";

import type { ModelKeyStatus } from "../api";
import { ago } from "../format";
import { BUTTON_PRIMARY, FIELD_BOX, FIELD_BOX_INPUT, FIELD_BOX_LABEL } from "./ui/controlStyles";
import { KeySaved, KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

interface Props {
  status: ModelKeyStatus;
  canSign: boolean;
  busy: boolean;
  onSave: (key: string) => void;
}

const MIN_CHARS = 32;
const MAX_CHARS = 256;
const KEY_CHARS = /^[A-Za-z0-9_-]+$/;
const CLAUDE_PREFIX = "sk-ant-";

export function ModelKeyPanel({ status, canSign, busy, onSave }: Props) {
  const [key, setKey] = useState("");
  const cleaned = key.trim();
  const looksRight =
    KEY_CHARS.test(cleaned) &&
    cleaned.length >= MIN_CHARS &&
    cleaned.length <= MAX_CHARS &&
    !cleaned.startsWith(CLAUDE_PREFIX);
  return (
    <Panel
      title={<KeyTitle icon={Cpu}>Server model key</KeyTitle>}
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
          Saved {ago(status.saved_at)}, locked in the vault. It goes with each call to our server's model.
        </p>
      ) : (
        <p className="text-[13px] text-body">
          Not saved yet. Our server's model answers only calls that carry its own key, as well as the token above.
          Paste it once; Windows Hello confirms the save.
        </p>
      )}
      {!status.vault ? (
        <p className="text-[13px] text-muted">Set up the vault's master key first (see the Claude key above).</p>
      ) : !canSign ? (
        <p className="text-[13px] text-muted">Set up your passkey first: the model key is saved with Windows Hello.</p>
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
            <span className={FIELD_BOX_LABEL}>Model key</span>
            <input
              type="password"
              value={key}
              onChange={(event) => {
                setKey(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              placeholder="letters and digits"
              className={FIELD_BOX_INPUT}
            />
          </label>
          <button type="submit" disabled={busy || !looksRight} className={BUTTON_PRIMARY}>
            <ScanFace className="size-4" aria-hidden="true" />
            {status.saved ? "Replace model key" : "Save model key"}
          </button>
          {cleaned.length > 0 && !looksRight && (
            <span className="w-full text-[13px] text-muted">
              {cleaned.startsWith(CLAUDE_PREFIX)
                ? "That is a Claude key. This box is for our server's model key."
                : `The model key is ${MIN_CHARS} or more letters and digits, with no spaces.`}
            </span>
          )}
        </form>
      )}
    </Panel>
  );
}
