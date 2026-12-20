// The passkey's place on the Customize page (ADR-SEC-007): set it up with the
// code printed at start (or replace a lost one the same way), then show that it
// is ready and when it was set up, so a passkey nobody here made is noticed
// (ADR-SEC-015: the first one may be set up on the sign-in page with no code).
// A page opened at 127.0.0.1 is told to use localhost, because passkeys need a
// name, not an IP.
import { ScanFace, ShieldCheck, TriangleAlert } from "lucide-react";
import { useState } from "react";

import type { PasskeyStatus } from "../api";
import { formatWhen } from "../format";
import { useSettings } from "../settings";
import { BUTTON_PRIMARY, FIELD_BOX, FIELD_BOX_INPUT, FIELD_BOX_LABEL, NOTE_WARN } from "./ui/controlStyles";
import { KeySaved, KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

// For a day after a passkey is set up, its notice is shown first (Customize and the sign-in screen).
export const DAY_MS = 24 * 60 * 60 * 1000;

export function setUpWithinADay(status: PasskeyStatus): boolean {
  return status.set_up_at ? Date.now() - Date.parse(status.set_up_at) < DAY_MS : false;
}

interface Props {
  status: PasskeyStatus;
  onAddress: boolean;
  busy: boolean;
  onSetUp: (code: string) => void;
}

export function PasskeyPanel({ status, onAddress, busy, onSetUp }: Props) {
  const [code, setCode] = useState("");
  const port = window.location.port ? `:${window.location.port}` : "";
  if (!onAddress) {
    return (
      <p className={`flex items-start gap-2 ${NOTE_WARN}`}>
        <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
        <span>
          Passkeys only work at{" "}
          <a className="font-medium text-brand-ink underline underline-offset-3" href={`http://localhost${port}/`}>
            http://localhost{port}
          </a>
          . Open the dashboard there to approve requests.
        </span>
      </p>
    );
  }
  if (!status.enrolment_open) {
    return (
      <Panel
        title={<KeyTitle icon={ScanFace}>Passkey</KeyTitle>}
        actions={
          <span className="ml-auto">
            <KeySaved saved={status.enrolled} yes="Set up" no="Not set up" />
          </span>
        }
        bodyClassName="p-4"
      >
        {status.enrolled ? (
          <div className="flex flex-col gap-2">
            <p className="inline-flex items-start gap-1.5 text-[13px] text-body">
              <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
              Your passkey is set up: approvals ask Windows Hello.
            </p>
            {status.set_up_at && <SetUpNotice at={status.set_up_at} />}
          </div>
        ) : (
          <p className="text-[13px] text-body">
            No passkey yet. Set one up with Set up Windows Hello on the sign-in page.
          </p>
        )}
      </Panel>
    );
  }
  const valid = /^[0-9a-f]{8}$/.test(code);
  const replacing = status.enrolled;
  return (
    <Panel
      title={<KeyTitle icon={ScanFace}>{replacing ? "Replace your passkey" : "Set up your passkey"}</KeyTitle>}
      bodyClassName="flex flex-col gap-3 p-4"
    >
      <p className="text-[13px] text-body">
        Type the one-time code Agent Zaaheen printed when it started (in its terminal or server log), then confirm
        with your device. This passkey is the only way to approve requests.
      </p>
      {replacing && (
        <p className="flex items-start gap-2 text-[13px] text-ink">
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
          {status.keeps_others === true
            ? "This adds a new passkey for the owner; their other passkeys keep working."
            : "Only do this if your passkeys are lost: the owner's other passkeys stop working as soon as the new one is set up."}
        </p>
      )}
      <form
        className="flex flex-wrap items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (valid) onSetUp(code);
        }}
      >
        <label className={FIELD_BOX}>
          <span className={FIELD_BOX_LABEL}>Code</span>
          <input
            value={code}
            onChange={(event) => {
              // A pasted code may bring quotes or spaces with it: keep only the code's own characters.
              setCode(event.target.value.toLowerCase().replace(/[^0-9a-f]/g, "").slice(0, 8));
            }}
            autoComplete="off"
            className={`${FIELD_BOX_INPUT} w-24 flex-none`}
          />
        </label>
        {code.length > 0 && !valid && (
          <span className="text-[13px] text-muted tabular">{code.length} of 8 characters</span>
        )}
        <button type="submit" disabled={busy || !valid} className={BUTTON_PRIMARY}>
          <ScanFace className="size-4" aria-hidden="true" />
          {replacing ? "Replace passkey" : "Set up passkey"}
        </button>
      </form>
    </Panel>
  );
}

// When the passkey was set up, with what to do if it wasn't you (also on the sign-in screen for a day).
export function SetUpNotice({ at }: { at: string }) {
  const zone = useSettings().time_zone;
  return (
    <p role="note" className="text-[13px] text-body">
      A passkey was set up on <time dateTime={at} className="tabular">{formatWhen(at, zone)}</time>. If that
      wasn't you, someone else set it up: stop using Agent Zaaheen here and replace the passkey.
    </p>
  );
}
