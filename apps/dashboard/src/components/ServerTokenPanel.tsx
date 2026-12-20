// The server access token's own page on the Customize page's Keys tab (F10 slice 4): a model host behind
// Cloudflare Access lets in only calls that carry this service token. It is optional: only a model host
// that asks for a token needs it, so with none saved the card says "Not needed now". Paste both parts once,
// Windows Hello confirms that exact save, and they are sealed in the vault together. The page never gets
// either part back: it shows only whether a token is saved and when. Using it needs no Windows Hello.
import { ScanFace, Server } from "lucide-react";
import { useState } from "react";

import type { ServerTokenStatus } from "../api";
import { BUTTON_PRIMARY, FIELD_BOX, FIELD_BOX_INPUT, FIELD_BOX_LABEL } from "./ui/controlStyles";
import { DetailBox, ReplaceOpens, SavedLine, keyStatus } from "./ui/KeyDetail";
import { DetailPage } from "./ui/SlickCard";

interface Props {
  status: ServerTokenStatus;
  canSign: boolean;
  busy: boolean;
  onSave: (clientId: string, clientSecret: string) => void;
  onBack: () => void;
  back?: string;
}

const ID_SUFFIX = ".access";
const TOKEN_PART = /^[A-Za-z0-9._-]+$/;
export const SERVER_TOKEN_TITLE = "Server access token";

// Optional, so nothing saved is plain words, never a warning.
export function serverTokenStatus(status: ServerTokenStatus) {
  return keyStatus(status.saved && status.saved_at !== null, false, { status: "Not needed now", tone: "plain" });
}

export function ServerTokenPanel({ status, canSign, busy, onSave, onBack, back = "All keys" }: Props) {
  const saved = status.saved && status.saved_at !== null;
  return (
    <DetailPage
      back={back}
      onBack={onBack}
      icon={<Server className="size-5" strokeWidth={1.8} />}
      title={SERVER_TOKEN_TITLE}
      subtitle={serverTokenStatus(status).status}
    >
      <DetailBox title="What it does">
        <p>
          Optional. Only needed when a model host asks for a token: for example one behind Cloudflare Access, which
          lets in only calls that carry this service token. Make it in Cloudflare Zero Trust (Access, Service
          credentials, Service tokens) and paste both parts here.
        </p>
      </DetailBox>
      <DetailBox title="Saved token">
        {saved ? (
          <>
            <SavedLine savedAt={status.saved_at} lead="Sealed in the vault" />
            <p className="text-muted">It goes with each call to the model host; it is never shown again.</p>
          </>
        ) : (
          <p>No token saved. Nothing needs one now.</p>
        )}
        {!status.vault ? (
          <p className="text-muted">The vault needs its master key first (see the Claude API key).</p>
        ) : !canSign ? (
          <p className="text-muted">Set up your passkey first: saving the token needs Windows Hello.</p>
        ) : (
          <ReplaceOpens saved={saved} openLabel={saved ? "Replace" : "Add a token"} startOpen={false}>
            {(done) => <ServerTokenForm saved={saved} busy={busy} onSave={onSave} done={done} />}
          </ReplaceOpens>
        )}
      </DetailBox>
    </DetailPage>
  );
}

interface FormProps {
  saved: boolean;
  busy: boolean;
  onSave: (clientId: string, clientSecret: string) => void;
  done: () => void;
}

function ServerTokenForm({ saved, busy, onSave, done }: FormProps) {
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const id = clientId.trim();
  const hidden = secret.trim();
  const idRight = TOKEN_PART.test(id) && id.endsWith(ID_SUFFIX) && id.length > ID_SUFFIX.length;
  const secretRight = TOKEN_PART.test(hidden) && !hidden.endsWith(ID_SUFFIX);
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (!idRight || !secretRight) return;
        onSave(id, hidden);
        setClientId(""); // neither part is kept on the page after it is sent
        setSecret("");
        done();
      }}
    >
      <label className={FIELD_BOX}>
        <span className={FIELD_BOX_LABEL}>Client ID</span>
        <input
          type="password"
          value={clientId}
          onChange={(event) => {
            setClientId(event.target.value);
          }}
          autoComplete="off"
          spellCheck={false}
          placeholder="….access"
          className={FIELD_BOX_INPUT}
        />
      </label>
      <label className={FIELD_BOX}>
        <span className={FIELD_BOX_LABEL}>Client Secret</span>
        <input
          type="password"
          value={secret}
          onChange={(event) => {
            setSecret(event.target.value);
          }}
          autoComplete="off"
          spellCheck={false}
          placeholder="Client Secret"
          className={FIELD_BOX_INPUT}
        />
      </label>
      <button type="submit" disabled={busy || !idRight || !secretRight} className={`${BUTTON_PRIMARY} self-start`}>
        <ScanFace className="size-4" aria-hidden="true" />
        {saved ? "Replace token" : "Save token"}
      </button>
      {id.length > 0 && !idRight && (
        <span className="text-[13px] text-muted">The Client ID ends with {ID_SUFFIX} and has no spaces.</span>
      )}
      {hidden.length > 0 && !secretRight && (
        <span className="text-[13px] text-muted">
          The Client Secret has no spaces and does not end with {ID_SUFFIX} (are the two swapped?).
        </span>
      )}
    </form>
  );
}
