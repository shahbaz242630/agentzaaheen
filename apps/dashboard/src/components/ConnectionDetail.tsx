// One connection's facts on its detail page (Project connections tab): how it stands, a mailbox's counts, its
// sender, and the in-place confirm before Remove. The actions themselves live in the page's Manage menu.
import { ScanFace, Send, Trash2, TriangleAlert, Unplug } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import type { ConnectService, MailClass, MailboxView, SenderClientInput } from "../api";
import { ago } from "../format";
import {
  MAX_SECRET,
  clientProblem,
  directoryProblem,
  keyEnding,
  needsKey,
  providerWords,
  senderRecipe,
  senderWords,
  sharedSenderWords,
} from "./connectHelpers";
import { BUTTON, BUTTON_DANGER, BUTTON_GHOST, BUTTON_PRIMARY, FIELD_MONO, LABEL, NOTE_ALERT } from "./ui/controlStyles";

interface SenderProps {
  service: ConnectService;
  where: string;
  busy: boolean;
  canSign: boolean;
  onAdd: (input: SenderClientInput) => void;
  onStop: () => void;
}

// The sender's set-up, in one short line; the steps open on request.
function SenderRecipe({ provider }: { provider: string | null | undefined }) {
  const recipe = senderRecipe(provider);
  return (
    <div className="text-xs text-muted">
      <p>{recipe.short}</p>
      <details className="mt-1">
        <summary className="cursor-pointer text-body">How to add a sender</summary>
        <ol className="mt-1 flex list-decimal flex-col gap-1 pl-5">
          {recipe.steps.map((text) => (
            <li key={text}>{text}</li>
          ))}
        </ol>
      </details>
    </div>
  );
}

// A key's end in words, amber at 30 days or fewer and red at 7, never colour alone.
export function KeyEnds({ iso }: { iso: string }) {
  const ending = keyEnding(iso);
  if (ending.tone === "ok") return <span>{ending.words}</span>;
  return (
    <span className="inline-flex items-center gap-1 text-ink">
      <TriangleAlert
        className={`size-3.5 shrink-0 ${ending.tone === "alert" ? "text-alert" : "text-warn"}`}
        aria-hidden="true"
      />
      {ending.words}
    </span>
  );
}

// Today's emails on the escalation ladder (ADR-045 E3): counts by class only, severe and high first.
function InboxCounts({ classes }: { classes: Record<MailClass, number> }) {
  const severe = classes.L4;
  const high = classes.L3;
  const rest = classes.L0 + classes.L1 + classes.L2;
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2" aria-label="Inbox today by class">
      {severe > 0 && (
        <span className="inline-flex items-center gap-1 text-ink">
          <TriangleAlert className="size-3.5 shrink-0 text-warn" aria-hidden="true" />
          {severe} severe
        </span>
      )}
      {high > 0 && <span className="text-ink">{high} high priority</span>}
      <span>{severe + high === 0 ? `Nothing escalated today (${rest} sorted)` : `${rest} other`}</span>
    </span>
  );
}

// A connected mailbox: its address and counts only, never an email's words (ADR-045).
export function MailboxLine({ mailbox }: { mailbox: MailboxView }) {
  const read = mailbox.read_today;
  return (
    <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted">
      {mailbox.address !== null && <span className="text-body">{mailbox.address}</span>}
      <span>
        {read} email{read === 1 ? "" : "s"} read today
      </span>
      {mailbox.classes != null && <InboxCounts classes={mailbox.classes} />}
      <span>{mailbox.last_poll_at !== null ? `Checked ${ago(mailbox.last_poll_at)}` : "Waiting for its first check"}</span>
    </p>
  );
}
// Only on a live signed-in mailbox card: Add sender opens the sender's own app (client ID, secret and, for
// Outlook, its directory), then a passkey and the provider's sign-in; or Disconnect sender.
export function SenderLine({ service, where, busy, canSign, onAdd, onStop }: SenderProps) {
  const ids = useId();
  const [shared, setShared] = useState(false);
  const [open, setOpen] = useState(false);
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [directory, setDirectory] = useState("");
  const mailbox = service.mailbox;
  if (service.write_proof !== "scopes" || service.status !== "live" || mailbox == null) return null;
  const sender = mailbox.sender ?? null;
  const live = sender === "live";
  const microsoft = service.provider === "microsoft";
  const offerShared = microsoft && mailbox.shared_read === true;
  const words = providerWords(service.provider);
  const cleanId = clientId.trim();
  const cleanSecret = clientSecret.trim();
  const cleanDirectory = directory.trim().toLowerCase();
  const wrong =
    clientProblem(cleanId, cleanSecret, service.provider ?? "google") ??
    (microsoft && cleanDirectory !== "" ? directoryProblem(cleanDirectory) : null);
  const ready = cleanId !== "" && cleanSecret !== "" && wrong === null;
  function add() {
    if (!ready) return;
    const input: SenderClientInput = { client_id: cleanId, client_secret: cleanSecret, shared: offerShared && shared };
    if (microsoft && cleanDirectory !== "") input.tenant = cleanDirectory;
    setClientSecret(""); // sent once: the box empties
    onAdd(input);
  }
  return (
    <div className="flex flex-col gap-1.5">
      {sender !== null && <p className="text-xs text-muted">{senderWords(sender, mailbox.sender_check_code)}</p>}
      {!live && <SenderRecipe provider={service.provider} />}
      {offerShared && live && <p className="text-xs text-muted">{sharedSenderWords(true, mailbox.sender_shared === true)}</p>}
      {!live && open && (
        <form
          className="flex flex-col gap-2"
          aria-label={`The sender's own app for ${where}`}
          onSubmit={(event) => {
            event.preventDefault();
            add();
          }}
        >
          <div>
            <label htmlFor={`${ids}-sender-id`} className={LABEL}>
              Sender app's client ID
            </label>
            <input
              id={`${ids}-sender-id`}
              value={clientId}
              onChange={(event) => {
                setClientId(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              placeholder={words.clientHint}
              className={FIELD_MONO}
            />
            <p className="mt-1 text-xs text-muted">A separate app from the reader's. Not secret: kept with the sender.</p>
          </div>
          {microsoft && (
            <div>
              <label htmlFor={`${ids}-sender-directory`} className={LABEL}>
                Sender app's directory
              </label>
              <input
                id={`${ids}-sender-directory`}
                value={directory}
                onChange={(event) => {
                  setDirectory(event.target.value);
                }}
                autoComplete="off"
                spellCheck={false}
                maxLength={253}
                placeholder="Same as the reader's"
                className={FIELD_MONO}
              />
              <p className="mt-1 text-xs text-muted">Leave it empty to use the reader's directory.</p>
            </div>
          )}
          <div>
            <label htmlFor={`${ids}-sender-secret`} className={LABEL}>
              Sender app's client secret
            </label>
            <input
              id={`${ids}-sender-secret`}
              type="password"
              value={clientSecret}
              onChange={(event) => {
                setClientSecret(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              maxLength={MAX_SECRET}
              aria-describedby={`${ids}-sender-check`}
              className={FIELD_MONO}
            />
            <p id={`${ids}-sender-check`} aria-live="polite" className="mt-1 text-xs text-muted">
              {wrong !== null ? <span className="text-ink">{wrong}</span> : "Sent once, locked in the vault, never shown again."}
            </p>
          </div>
          {offerShared && (
            <div className="text-xs text-ink">
          <label className="flex items-start gap-2">
            <input
              type="checkbox"
              checked={shared}
              disabled={busy}
              onChange={(event) => {
                setShared(event.target.checked);
              }}
              className="mt-0.5 accent-brand"
            />
            Also reply from shared mailboxes
          </label>
              <p className="mt-1 text-muted">{sharedSenderWords(false, false)}</p>
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setOpen(false);
                setClientSecret("");
              }}
              className={BUTTON_GHOST}
            >
              Cancel
            </button>
            <button type="submit" disabled={busy || !canSign || !ready} className={BUTTON_PRIMARY}>
              <ScanFace className="size-4" aria-hidden="true" />
              Confirm with Windows Hello and sign in
            </button>
          </div>
        </form>
      )}
      <div className="flex flex-wrap gap-2">
        {live ? (
          <button type="button" disabled={busy} aria-label={`Disconnect sender for ${where}`} onClick={onStop} className={BUTTON_GHOST}>
            <Unplug className="size-3.5" aria-hidden="true" />
            Disconnect sender
          </button>
        ) : (
          !open && (
            <button
              type="button"
              disabled={busy || !canSign}
              aria-label={`Add sender for ${where}`}
              onClick={() => {
                setOpen(true);
              }}
              className={BUTTON_GHOST}
            >
              <Send className="size-3.5" aria-hidden="true" />
              Add sender
            </button>
          )
        )}
      </div>
    </div>
  );
}

// ``keyShown``: the key's end is already shown beside it, so the line leaves it out.
export function ServiceLine({ service, keyShown = false }: { service: ConnectService; keyShown?: boolean }) {
  const name = service.display_name;
  const signedIn = service.write_proof === "scopes";
  const words = providerWords(service.provider);
  if (signedIn && service.status === "live" && service.mailbox != null) {
    return <MailboxLine mailbox={service.mailbox} />;
  }
  if (signedIn && service.status === "failing") {
    return (
      <p className="text-xs text-ink">
        {service.mailbox?.needs_reconnecting === true
          ? `Needs reconnecting: ${words.name} no longer accepts its access (${words.stopped}). Connect it again.`
          : `Its last reads failed. Connect it again if this goes on.`}
      </p>
    );
  }
  if (signedIn && service.status === "refused_now_writes") {
    return (
      <p className="text-xs text-ink">
        Its access at {name} became wider than read-only, so reading stopped and the access was cancelled. Connect it
        again allowing only read access.
      </p>
    );
  }
  switch (service.status) {
    case "live":
      return (
        <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted">
          <span>{service.last_read_at !== null ? `Read ${ago(service.last_read_at)}` : "Waiting for its first read"}</span>
          {service.key_expires_at !== null && !keyShown && <KeyEnds iso={service.key_expires_at} />}
        </p>
      );
    case "failing":
      return (
        <p className="text-xs text-body">
          Its last reads failed. It keeps trying; if this goes on, check {name} or give it a new key.
          {service.key_expires_at !== null && !keyShown && (
            <span className="ml-2 text-muted">
              <KeyEnds iso={service.key_expires_at} />
            </span>
          )}
        </p>
      );
    case "refused_now_writes":
      return (
        <p className="text-xs text-ink">
          Its key can now change things at {name}, so reading stopped. Make a read-only key and use New key.
        </p>
      );
    case "disconnected":
      return (
        <p className="text-xs text-muted">
          Disconnected{service.status_at !== null ? ` ${ago(service.status_at)}` : ""}.
          {signedIn
            ? ` Its access was deleted here ${words.cancelled}; Connect to read it again.`
            : needsKey(service)
              ? " Its key was deleted; Connect to use it again."
              : " Connect to watch it again."}
        </p>
      );
    case "not_connected": // not shown as a card: it is offered under "Add a service" instead
      return null;
  }
}
interface ConfirmProps {
  service: string;
  project: string;
  keyless?: boolean;
  // A mailbox you signed in to: its access is what is deleted, not a key.
  signedIn?: boolean;
  busy: boolean;
  onRemove: () => void;
  onCancel: () => void;
}

// Remove deletes the sealed key for good, so it asks first, in place. Focus starts on Cancel (the safe
// choice); Escape cancels too.
export function RemoveConfirm({ service, project, keyless = false, signedIn = false, busy, onRemove, onCancel }: ConfirmProps) {
  const ids = useId();
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    cancel.current?.focus();
  }, []);
  return (
    <div
      role="group"
      aria-labelledby={`${ids}-ask`}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.stopPropagation();
          onCancel();
        }
      }}
      className={`flex flex-col gap-2.5 ${NOTE_ALERT}`}
    >
      <p id={`${ids}-ask`}>
        {signedIn
          ? `Remove ${service} on ${project}? Its sign-in is deleted and it stops reading for good; history is kept.`
          : keyless
          ? `Remove ${service} on ${project}? It stops watching for good; history is kept.`
          : `Remove the key for ${service} on ${project}? The key is deleted and can't be recovered; history is kept.`}
      </p>
      <div className="flex gap-2">
        <button type="button" disabled={busy} onClick={onRemove} className={BUTTON_DANGER}>
          <Trash2 className="size-4" aria-hidden="true" />
          Remove
        </button>
        <button ref={cancel} type="button" onClick={onCancel} className={BUTTON}>
          Cancel
        </button>
      </div>
    </div>
  );
}
