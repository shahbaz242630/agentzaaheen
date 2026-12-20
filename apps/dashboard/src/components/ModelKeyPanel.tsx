// Our server model's own key, as its own page on the Customize page's Keys tab (F10 slice 6): the server's
// model answers only calls that carry it, on top of the server access token. Paste it once, Windows Hello
// confirms that exact save, and it is sealed in its own place in the vault. The page never gets the key
// back: it shows only whether one is saved and when. Using it needs no Windows Hello.
import { Cpu, ScanFace } from "lucide-react";
import { useState } from "react";

import type { ModelKeyStatus } from "../api";
import { BUTTON_PRIMARY, FIELD_BOX, FIELD_BOX_INPUT, FIELD_BOX_LABEL } from "./ui/controlStyles";
import { DetailBox, ReplaceOpens, SavedLine, keyStatus } from "./ui/KeyDetail";
import { DetailPage } from "./ui/SlickCard";

interface Props {
  status: ModelKeyStatus;
  canSign: boolean;
  busy: boolean;
  onSave: (key: string) => void;
  onBack: () => void;
  back?: string;
}

const MIN_CHARS = 32;
const MAX_CHARS = 256;
const KEY_CHARS = /^[A-Za-z0-9_-]+$/;
const CLAUDE_PREFIX = "sk-ant-";
export const MODEL_KEY_TITLE = "Server model key";

export function modelKeyStatus(status: ModelKeyStatus) {
  if (!status.vault && !status.saved) return { status: "Vault not ready", tone: "warn" as const };
  return keyStatus(status.saved && status.saved_at !== null);
}

export function ModelKeyPanel({ status, canSign, busy, onSave, onBack, back = "All keys" }: Props) {
  const saved = status.saved && status.saved_at !== null;
  return (
    <DetailPage
      back={back}
      onBack={onBack}
      icon={<Cpu className="size-5" strokeWidth={1.8} />}
      title={MODEL_KEY_TITLE}
      subtitle={modelKeyStatus(status).status}
    >
      <DetailBox title="What it does">
        <p>
          Our server&apos;s model answers only calls that carry its own key, as well as the server access token. It
          goes with each call; using it never asks Windows Hello.
        </p>
      </DetailBox>
      <DetailBox title="Saved key">
        {saved ? (
          <SavedLine savedAt={status.saved_at} />
        ) : (
          <p>Not saved yet. Paste it once; Windows Hello confirms the save.</p>
        )}
        {!status.vault ? (
          <p className="text-muted">Set up the vault&apos;s master key first (see the Claude API key).</p>
        ) : !canSign ? (
          <p className="text-muted">Set up your passkey first: the model key is saved with Windows Hello.</p>
        ) : (
          <ReplaceOpens saved={saved}>
            {(done) => <ModelKeyForm saved={saved} busy={busy} onSave={onSave} done={done} />}
          </ReplaceOpens>
        )}
      </DetailBox>
    </DetailPage>
  );
}

function ModelKeyForm({ saved, busy, onSave, done }: { saved: boolean; busy: boolean; onSave: (key: string) => void; done: () => void }) {
  const [key, setKey] = useState("");
  const cleaned = key.trim();
  const looksRight =
    KEY_CHARS.test(cleaned) &&
    cleaned.length >= MIN_CHARS &&
    cleaned.length <= MAX_CHARS &&
    !cleaned.startsWith(CLAUDE_PREFIX);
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
        {saved ? "Replace model key" : "Save model key"}
      </button>
      {cleaned.length > 0 && !looksRight && (
        <span className="w-full text-[13px] text-muted">
          {cleaned.startsWith(CLAUDE_PREFIX)
            ? "That is a Claude key. This box is for our server's model key."
            : `The model key is ${MIN_CHARS} or more letters and digits, with no spaces.`}
        </span>
      )}
    </form>
  );
}
