// "Your passkeys" (ADR-042 slice 3) on the Customize page's Passkeys tab: the signed-in person's own
// passkeys, one per device, so losing one device never locks them out. Each shows its name, when it was
// added and last used, and "This device" for the one this browser last used. Add makes a new one on this
// device (Windows Hello first signs with one you already have); Rename needs nothing more; Remove is
// confirmed with a *different* passkey, and your last one can't be removed. A sole owner with only one
// passkey is asked to add a second.
import {
  Fingerprint,
  Globe,
  KeyRound,
  MonitorSmartphone,
  Pencil,
  Plus,
  ScanFace,
  Trash2,
  TriangleAlert,
} from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type OwnPasskey, type PasskeysPage } from "../api";
import { ago } from "../format";
import { PASSKEY_PROBLEM, PasskeyProblem, addPasskeyHere, removePasskey, thisDevicePasskey } from "../passkey";
import { BUTTON, BUTTON_DANGER, BUTTON_GHOST, BUTTON_PRIMARY, FIELD, LABEL, NOTE_WARN } from "./ui/controlStyles";
import { KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";
import { StateTag } from "./ui/StateTag";

const MAX_NAME = 60;

// What each refusal means, in plain words.
const PROBLEM: Record<string, string> = {
  "passkey.same_key":
    "A passkey can't confirm its own removal. Confirm with one of your other passkeys (another device or Windows Hello on another computer).",
  "passkey.last_one": "That is your only passkey, so it can't be removed. Add another first.",
  "passkeys.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "passkeys.needs_passkey": "This needs Windows Hello again. Please try again.",
  "passkeys.too_many": "You already have 10 passkeys. Remove one you no longer use first.",
  "passkeys.bad_name": "Names are 1 to 60 characters, with nothing hidden in them.",
  "passkeys.not_saved": "This device already has one of your passkeys.",
  "passkeys.unknown": "That passkey is no longer on your list. Reload the page.",
  "passkeys.read_only": "Passkeys need the laptop database. Start the dashboard with --switches.",
  "passkeys.store_unavailable": "The laptop database did not answer. Is it running?",
};

export function passkeysProblem(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && PROBLEM[code]) ?? "That did not work. Please try again.";
}

function nameOk(name: string): boolean {
  const trimmed = name.trim();
  return trimmed.length >= 1 && trimmed.length <= MAX_NAME;
}

export function YourPasskeysPanel() {
  const [page, setPage] = useState<PasskeysPage | "failed" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [here, setHere] = useState<string | null>(() => thisDevicePasskey());

  useEffect(() => {
    let live = true;
    api.passkeys().then(
      (found) => {
        if (live) setPage(found);
      },
      () => {
        if (live) setPage("failed");
      },
    );
    return () => {
      live = false;
    };
  }, []);

  if (page === null) return null;
  if (page === "failed") {
    return <p className="text-[13px] text-muted">Your passkeys could not be loaded. Reload the page to try again.</p>;
  }
  if (!page.switches) return null;

  function change(work: Promise<PasskeysPage>, after?: () => void) {
    setBusy(true);
    setError(null);
    work.then(
      (next) => {
        setPage(next);
        setHere(thisDevicePasskey());
        after?.();
        setBusy(false);
      },
      (failure: unknown) => {
        setError(passkeysProblem(failure));
        setBusy(false);
      },
    );
  }

  const only = page.passkeys.length <= 1;
  const full = page.passkeys.length >= page.most;

  return (
    <Panel
      title={<KeyTitle icon={KeyRound}>Your passkeys</KeyTitle>}
      meta={`${String(page.passkeys.length)} of ${String(page.most)}`}
      bodyClassName="flex flex-col gap-3 p-4"
    >
      <p className="text-[13px] text-body">
        Each passkey is Windows Hello (or a phone) on one device. Keep one on each device you use, so losing one never
        locks you out.
      </p>
      {page.add_a_second && (
        <p role="note" className={`flex items-start gap-2 ${NOTE_WARN}`}>
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
          <span>
            You are the only owner and have only one passkey. Add a second, on another device, so losing this one never
            locks you out of Agent Zaaheen.
          </span>
        </p>
      )}
      {error !== null && (
        <p role="alert" className="text-[13px] text-alert">
          {error}
        </p>
      )}
      <ul className="flex flex-col divide-y divide-line" aria-label="Your passkeys">
        {page.passkeys.map((passkey) => (
          <PasskeyRow
            key={passkey.ref}
            passkey={passkey}
            thisDevice={passkey.ref === here}
            only={only}
            busy={busy}
            renaming={renaming === passkey.ref}
            draft={draft}
            onDraft={setDraft}
            onRename={() => {
              setRenaming(passkey.ref);
              setDraft(passkey.name);
            }}
            onCancel={() => {
              setRenaming(null);
            }}
            onSave={() => {
              change(api.renamePasskey(passkey.ref, draft.trim()), () => {
                setRenaming(null);
              });
            }}
            onRemove={() => {
              change(removePasskey(passkey.ref));
            }}
          />
        ))}
      </ul>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (!nameOk(newName) || full) return;
          change(addPasskeyHere(newName.trim()), () => {
            setNewName("");
          });
        }}
      >
        <label className="min-w-[14rem] flex-1">
          <span className={LABEL}>
            Name for a new passkey on this device, for {window.location.hostname} (it works only at this address)
          </span>
          <input
            value={newName}
            maxLength={MAX_NAME}
            placeholder="Work laptop"
            onChange={(event) => {
              setNewName(event.target.value);
            }}
            className={FIELD}
          />
        </label>
        <button type="submit" disabled={busy || full || !nameOk(newName)} className={BUTTON_PRIMARY}>
          <Plus className="size-4" aria-hidden="true" />
          Add a passkey
        </button>
      </form>
      {full && <p className="text-[13px] text-muted">You have the most passkeys a person can keep. Remove one first.</p>}
    </Panel>
  );
}

interface RowProps {
  passkey: OwnPasskey;
  thisDevice: boolean;
  only: boolean;
  busy: boolean;
  renaming: boolean;
  draft: string;
  onDraft: (name: string) => void;
  onRename: () => void;
  onCancel: () => void;
  onSave: () => void;
  onRemove: () => void;
}

function PasskeyRow({
  passkey,
  thisDevice,
  only,
  busy,
  renaming,
  draft,
  onDraft,
  onRename,
  onCancel,
  onSave,
  onRemove,
}: RowProps) {
  return (
    <li aria-label={passkey.name} className="flex flex-wrap items-center gap-3 py-2.5 first:pt-0 last:pb-0">
      <Fingerprint className="size-4 shrink-0 text-muted" aria-hidden="true" />
      {renaming ? (
        <form
          className="flex flex-1 flex-wrap items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (nameOk(draft)) onSave();
          }}
        >
          <input
            aria-label="New name"
            value={draft}
            maxLength={MAX_NAME}
            onChange={(event) => {
              onDraft(event.target.value);
            }}
            className={`${FIELD} max-w-[18rem]`}
          />
          <button type="submit" disabled={busy || !nameOk(draft)} className={BUTTON}>
            Save
          </button>
          <button type="button" onClick={onCancel} className={BUTTON_GHOST}>
            Cancel
          </button>
        </form>
      ) : (
        <div className="min-w-0 flex-1">
          <p className="flex flex-wrap items-center gap-2 text-[13.5px] font-medium text-ink">
            <span className="truncate">{passkey.name}</span>
            {thisDevice && (
              <StateTag tone="ok" icon={MonitorSmartphone}>
                This device
              </StateTag>
            )}
            {!passkey.here && (
              <StateTag tone="warn" icon={Globe}>
                Another address
              </StateTag>
            )}
          </p>
          <p className="text-[12.5px] text-muted">
            Works at <span className="font-mono">{passkey.site}</span> only · Added {ago(passkey.added_at)} ·{" "}
            {passkey.last_used_at ? `last used ${ago(passkey.last_used_at)}` : "never used"}
          </p>
        </div>
      )}
      {!renaming && (
        <div className="flex gap-1.5">
          <button type="button" onClick={onRename} disabled={busy} className={BUTTON_GHOST}>
            <Pencil className="size-3.5" aria-hidden="true" />
            Rename
          </button>
          <button
            type="button"
            onClick={onRemove}
            disabled={busy || only}
            title={only ? "Your only passkey can't be removed" : undefined}
            className={BUTTON_DANGER}
          >
            {busy ? <ScanFace className="size-3.5" aria-hidden="true" /> : <Trash2 className="size-3.5" aria-hidden="true" />}
            Remove
          </button>
        </div>
      )}
    </li>
  );
}
