// The laptop's Cloudflare service token on the Customize page (F10 slice 4): our
// server's model sits behind Cloudflare Access, which lets in only this token.
// Paste both parts once, Windows Hello confirms that exact save, and they are
// sealed in the vault together. The page never gets either part back: it shows
// only whether a token is saved and when. Using it needs no Windows Hello.
import { ScanFace, Server, ShieldCheck } from "lucide-react";
import { useState } from "react";

import type { ServerTokenStatus } from "../api";
import { ago } from "../format";
import { BUTTON_PRIMARY, FIELD_BOX, FIELD_BOX_INPUT, FIELD_BOX_LABEL } from "./ui/controlStyles";
import { KeySaved, KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

interface Props {
  status: ServerTokenStatus;
  canSign: boolean;
  busy: boolean;
  onSave: (clientId: string, clientSecret: string) => void;
}

const ID_SUFFIX = ".access";
const TOKEN_PART = /^[A-Za-z0-9._-]+$/;

export function ServerTokenPanel({ status, canSign, busy, onSave }: Props) {
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const id = clientId.trim();
  const hidden = secret.trim();
  const idRight = TOKEN_PART.test(id) && id.endsWith(ID_SUFFIX) && id.length > ID_SUFFIX.length;
  const secretRight = TOKEN_PART.test(hidden) && !hidden.endsWith(ID_SUFFIX);
  return (
    <Panel
      title={<KeyTitle icon={Server}>Server access token</KeyTitle>}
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
          Saved {ago(status.saved_at)}, sealed in the vault. The laptop sends it with each call to our server; it is
          never shown again.
        </p>
      ) : (
        <p className="text-[13px] text-body">
          No token saved yet. Cloudflare lets only this token through to our server&apos;s model. Create it in
          Cloudflare Zero Trust (Access → Service credentials → Service tokens) and paste both parts here.
        </p>
      )}
      {!status.vault ? (
        <p className="text-[13px] text-muted">The vault needs its master key first (see the Claude API key).</p>
      ) : !canSign ? (
        <p className="text-[13px] text-muted">Set up your passkey first: saving the token needs Windows Hello.</p>
      ) : (
        <form
          className="flex flex-col gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!idRight || !secretRight) return;
            onSave(id, hidden);
            setClientId(""); // neither part is kept on the page after it is sent
            setSecret("");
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
            {status.saved ? "Replace token" : "Save token"}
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
      )}
    </Panel>
  );
}
