// The Connectors tab's Connect (F21): connect a service (Stripe, Paddle, GitHub...) to one of your projects
// with a read-only key, on your own. Each project's column shows only the services it uses (any connection it
// has, whatever its state) and how each stands; its "Add a service" lists the rest and opens the Connect wizard
// for that project and service. The wizard goes project → service → guide (numbered steps, a link to the
// vendor's page, the exact permissions to tick) → settings and key → Windows Hello → the probes' results → live.
//
// Before anything is saved the server proves the key: one read it must be allowed, and one change it must be
// refused. A key that is not proven read-only is never saved, and the page says what to fix. The key is
// sent once and never kept on the page: its box empties the moment it is sent, and no answer carries it.
import {
  ArrowLeft,
  CircleCheck,
  CircleMinus,
  CircleX,
  Copy,
  ExternalLink,
  KeyRound,
  Plug,
  PlugZap,
  Plus,
  ScanFace,
  Send,
  ShieldAlert,
  ShieldCheck,
  ShieldQuestion,
  Trash2,
  TriangleAlert,
  Unplug,
  X,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import {
  ApiError,
  api,
  type ConnectGuide,
  type ConnectInput,
  type ConnectResult,
  type ConnectService,
  type ConnectSetting,
  type ConnectionStatus,
  type ConnectionsPage,
  type MailboxView,
  type MailClass,
  type OAuthClientInput,
  type OAuthResult,
  type OAuthReturn,
  type ProjectConnections,
  type SenderClientInput,
} from "../api";
import { CONNECT_PROBLEM, WRITE_UNVERIFIED_NOTE, ago, connectProblem, writeUnverified } from "../format";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { ImportBanner } from "./ImportBanner";
import { reason } from "./RegistrySwitch";
import {
  BUTTON,
  BUTTON_DANGER,
  BUTTON_GHOST,
  BUTTON_PRIMARY,
  FIELD,
  FIELD_MONO,
  LABEL,
  MODE_CHIP,
  NOTE_ALERT,
  NOTE_PLAIN,
  NOTE_WARN,
} from "./ui/controlStyles";
import { KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";
import { StateTag } from "./ui/StateTag";
import type { ChipTone } from "./ui/controlStyles";

const MIN_KEY = 8;
const MAX_KEY = 512;
const SOON_DAYS = 14;
const DAY_MS = 86_400_000;
// A service can be connected (again) when it has no key in use.
const OPEN: ReadonlySet<ConnectionStatus> = new Set(["not_connected", "disconnected"]);
const WORKING: ReadonlySet<ConnectionStatus> = new Set(["live", "failing", "refused_now_writes"]);

const STATUS: Record<ConnectionStatus, { tone: ChipTone; icon: LucideIcon; word: string }> = {
  live: { tone: "ok", icon: CircleCheck, word: "Live" },
  failing: { tone: "warn", icon: TriangleAlert, word: "Failing" },
  refused_now_writes: { tone: "alert", icon: ShieldAlert, word: "Stopped: key can now write" },
  disconnected: { tone: "plain", icon: CircleMinus, word: "Disconnected" },
  not_connected: { tone: "plain", icon: Plug, word: "Not connected" },
};

type Step = "project" | "service" | "guide" | "key" | "checking" | "result";
const STEPS: { step: Step; label: string }[] = [
  { step: "project", label: "Project" },
  { step: "service", label: "Service" },
  { step: "guide", label: "Make the key" },
  { step: "key", label: "Settings and key" },
  { step: "checking", label: "Windows Hello" },
  { step: "result", label: "Result" },
];
// The same steps for a service with no key: nothing to make, only settings to fill in.
const KEYLESS_LABELS: Partial<Record<Step, string>> = { guide: "What it watches", key: "Settings" };
// And for a service you sign in to with your own OAuth app (Gmail, Outlook; ADR-045): no key at all.
function oauthLabels(words: ProviderWords): Partial<Record<Step, string>> {
  return { guide: "Make the OAuth app", key: "Client ID and secret", result: `Sign in at ${words.name}` };
}
const GOOGLE_CLIENT_ID = /^[0-9]{1,30}-[a-z0-9]{8,64}\.apps\.googleusercontent\.com$/;
const MICROSOFT_CLIENT_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
// A Microsoft app's directory, as the server checks it: a fixed word, a directory GUID, or a domain.
const DIRECTORY_WORDS = new Set(["common", "organizations", "consumers"]);
const DIRECTORY_DOMAIN = /^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;
const MIN_SECRET = 10;
const MAX_SECRET = 200;

// The words that name where a sign-in service signs in (Google for Gmail, Microsoft for Outlook).
export interface ProviderWords {
  name: string;
  console: string;
  clientHint: string;
  clientWrong: string;
  stopped: string;
  cancelled: string;
}
const PROVIDERS: { google: ProviderWords; microsoft: ProviderWords } = {
  google: {
    name: "Google",
    console: "Google Cloud",
    clientHint: "….apps.googleusercontent.com",
    clientWrong: "The client ID should end .apps.googleusercontent.com: copy it again from Google Cloud.",
    stopped: "it was cancelled, the password changed, or a test app ran past 7 days",
    cancelled: "(and cancelled at Google where it answered)",
  },
  microsoft: {
    name: "Microsoft",
    console: "Microsoft Entra",
    clientHint: "00000000-0000-0000-0000-000000000000",
    clientWrong: "The client ID should be the app's Application (client) ID, a GUID: copy it again from Microsoft Entra.",
    stopped: "it was cancelled, the password changed, or an admin removed the app's access",
    cancelled: "(Microsoft lets no app cancel its own access: remove it under your account's apps too)",
  },
};

// The words for a provider; Google's when the service does not say (a Gmail card from before Outlook).
export function providerWords(provider: string | null | undefined): ProviderWords {
  return provider === "microsoft" ? PROVIDERS.microsoft : PROVIDERS.google;
}

// Why a pasted OAuth client id or secret can't be right (never quoting them), or null (the server checks again).
export function clientProblem(clientId: string, secret: string, provider = "google"): string | null {
  const words = providerWords(provider);
  const shape = provider === "microsoft" ? MICROSOFT_CLIENT_ID : GOOGLE_CLIENT_ID;
  if (clientId !== "" && !shape.test(clientId)) return words.clientWrong;
  if (secret !== "" && (secret.length < MIN_SECRET || secret.length > MAX_SECRET || /\s/.test(secret))) {
    return `The client secret should be one line with no spaces: copy it again from ${words.console}.`;
  }
  return null;
}

// Why a typed Microsoft directory can't be right, or null (empty means "common"; the server checks again).
export function directoryProblem(directory: string): string | null {
  const typed = directory.trim().toLowerCase();
  if (typed === "" || DIRECTORY_WORDS.has(typed) || MICROSOFT_CLIENT_ID.test(typed) || DIRECTORY_DOMAIN.test(typed)) {
    return null;
  }
  return "The directory is common, organizations, consumers, your Directory (tenant) ID or your domain.";
}

// What the provider sent back, moved by the server into the fragment (`#oauth=state=...&code=...`); null otherwise.
// (A stand-in window may have no fragment at all.)
export function readOAuthReturn(hash: string | undefined): OAuthReturn | null {
  if (hash?.startsWith("#oauth=") !== true) return null;
  const values = new URLSearchParams(hash.slice("#oauth=".length));
  const state = values.get("state");
  if (state === null || state === "") return null;
  return { state, code: values.get("code"), error: values.get("error"), reason: values.get("reason") };
}

// The redirect address the customer registers with their OAuth app: this dashboard's own, as the browser reaches it.
export function callbackAddress(origin: string, guide: ConnectGuide): string | null {
  return guide.oauth == null ? null : `${origin}${guide.oauth.callback_path}`;
}

// A sign-in service that stopped (Google refused its access, or the grant widened) is connected again with Connect.
export function canReconnect(service: ConnectService): boolean {
  return service.write_proof === "scopes" && (service.status === "failing" || service.status === "refused_now_writes");
}

type Intent = "connect" | "rotate";
interface Start {
  intent: Intent;
  slug: string | null;
  connector: string | null;
}

type Load<T> = { state: "loading" } | { state: "ready"; data: T } | { state: "failed"; why: string };

// What went wrong, in plain words: our `connect.*` words first, then the passkey's and the switches' own.
export function connectSaid(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  if (failure instanceof ApiError) return connectProblem(failure.code, failure.why) ?? reason(failure.code);
  return "That did not work. Try again in a moment.";
}

// A manifest's pattern as a browser one (Python's \A and \Z become ^ and $); null if the browser can't read it.
export function browserPattern(pattern: string): RegExp | null {
  const plain = pattern.replace(/^\\A/, "^").replace(/\\Z$/, "$");
  try {
    return new RegExp(plain);
  } catch {
    return null;
  }
}

// Why a pasted key is not the right kind (never quoting it), or null when it looks right.
export function keyProblem(key: string, guide: ConnectGuide): string | null {
  if (key.length < MIN_KEY) return "The key is too short.";
  if (key.length > MAX_KEY) return "The key is too long.";
  if (/\s/.test(key)) return "The key has spaces in it: copy it again, without spaces.";
  // A kind of key the service refuses in its own words (Stripe's sk_ secret keys): say why, not only "wrong".
  for (const refusal of guide.key_refusals ?? []) {
    if (browserPattern(refusal.pattern)?.test(key) === true) {
      return `${refusal.says.charAt(0).toUpperCase()}${refusal.says.slice(1)}.`;
    }
  }
  const shape = browserPattern(guide.key_format);
  const label = guide.key_label ?? "key for this service";
  if (shape !== null && !shape.test(key)) {
    return guide.key_prefix !== null
      ? `This is not a ${label}: it should start with ${guide.key_prefix}.`
      : `This is not a ${label}. Check the steps above for the kind of key to make.`;
  }
  return null;
}

// Whether a service is connected with settings alone (key_format: none): no key box, no "New key".
export function needsKey(of: { needs_key?: boolean | undefined }): boolean {
  return of.needs_key !== false;
}

// Microsoft has no call for an app to take its own access away (Google's is revoked by the server), so after a
// Microsoft sign-in service is disconnected or removed the person is told where to remove the app themselves
// (checked 19 Dec 2026 against Microsoft's own help pages).
export const MICROSOFT_WORK_APPS = "https://myapplications.microsoft.com/";
export const MICROSOFT_PERSONAL_APPS = "https://account.live.com/consent/Manage";
export function removeAtProvider(of: { provider?: string | null | undefined }): string {
  return of.provider === "microsoft"
    ? ` Microsoft still lists the app's access until you remove it: a work or school account at ${MICROSOFT_WORK_APPS}, a personal account at ${MICROSOFT_PERSONAL_APPS}.`
    : "";
}

function listValues(text: string): string[] {
  return text
    .split(/[,\n]/)
    .map((part) => part.trim())
    .filter((part) => part !== "");
}

// Why one setting can't be used, or null when it is fine (the server checks again).
export function settingProblem(setting: ConnectSetting, text: string): string | null {
  const values = setting.kind === "list" ? listValues(text) : [text.trim()].filter((v) => v !== "");
  if (values.length === 0) return setting.required ? `${setting.label} is needed.` : null;
  const shape = setting.pattern === null ? null : browserPattern(setting.pattern);
  for (const value of values) {
    if ((setting.kind === "url" || setting.public === true) && !value.startsWith("https://")) {
      return `${setting.label} must start with https://`;
    }
    if (shape !== null && !shape.test(value)) return `${setting.label} is not in the expected form.`;
  }
  return null;
}

function settingValues(guide: ConnectGuide, texts: Record<string, string>): Record<string, string | string[]> {
  const out: Record<string, string | string[]> = {};
  for (const setting of guide.settings) {
    const text = texts[setting.name] ?? "";
    if (setting.kind === "list") {
      const values = listValues(text);
      if (values.length > 0) out[setting.name] = values;
    } else if (text.trim() !== "") {
      out[setting.name] = text.trim();
    }
  }
  return out;
}

function day(iso: string): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(new Date(iso));
}

function daysLeft(iso: string, now: Date = new Date()): number {
  return Math.ceil((new Date(iso).getTime() - now.getTime()) / DAY_MS);
}

function KeyEnds({ iso }: { iso: string }) {
  const left = daysLeft(iso);
  if (left <= SOON_DAYS) {
    return (
      <span className="inline-flex items-center gap-1 text-ink">
        <TriangleAlert className="size-3.5 shrink-0 text-warn" aria-hidden="true" />
        {left <= 0 ? `Key ended ${day(iso)}` : `Key ends in ${left} day${left === 1 ? "" : "s"} (${day(iso)})`}
      </span>
    );
  }
  return <span>Key ends {day(iso)}</span>;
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
function MailboxLine({ mailbox }: { mailbox: MailboxView }) {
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

// A mailbox's sender beside its reader (ADR-SEC-002): its status in plain words, and what to allow first.
// A sender added before it had its own app (amendment c) was stopped by its daily check with this code.
export const SENDER_OWN_APP = "email.sender_needs_own_app";
const SENDER_OWN_APP_WORDS =
  "Sending stopped: this sender was added with the reader's own app, which breaks both. Add it again with a separate app for sending.";
const SENDER_WORDS: Record<string, string> = {
  live: "Sending is on: a reply leaves only when an owner or admin approves that exact email with their passkey.",
  failing: "Sending stopped: the provider no longer accepts the sender's access. Add the sender again.",
  refused_now_writes: "Sending stopped: the sender's access became wider than sending. Add it again allowing only sending.",
  disconnected: "Sending is off. Replies can be copied and sent by hand.",
};

// The sender has an OAuth app of its own, never the reader's (ADR-SEC-002 amendment c): Microsoft merges every
// permission of one app into every token of it, so one app for reading and sending widens both and breaks both.
export function senderGuide(provider: string | null | undefined): string {
  return provider === "microsoft"
    ? "To send replies: in Microsoft Entra register a second app (not the reader's) with only the delegated permissions Mail.Send, User.Read and offline_access (plus Mail.Send.Shared for shared mailboxes; an admin may need to grant them), then add it here and sign in with this same mailbox."
    : "To send replies: add the scope gmail.send to your OAuth consent screen's data access in Google Cloud, create a second OAuth client ID (not the reader's), then add it here and sign in with this same mailbox.";
}

interface SenderProps {
  service: ConnectService;
  where: string;
  busy: boolean;
  canSign: boolean;
  onAdd: (input: SenderClientInput) => void;
  onStop: () => void;
}

// Replying from an Outlook connection's shared mailboxes (ADR-SEC-002 amendment b): offered only beside a reader
// that reads them; the sender then also asks for Mail.Send.Shared, and Exchange decides who may send as which.
export function sharedSenderWords(live: boolean, senderShared: boolean): string {
  if (live && senderShared)
    return "Replies to emails of the shared mailboxes go from that same shared mailbox, after the same passkey approval.";
  if (live)
    return "Replies to emails of the shared mailboxes are not sent from here. To send them, the owner disconnects the sender and adds it again with 'Also reply from shared mailboxes'.";
  return "Only the owner can tick this. Tick it only if your app also has the delegated Mail.Send.Shared permission and the signed-in person has Send As on each shared mailbox (Exchange admin centre).";
}

// How a sender stands in plain words: its status, or why its daily check stopped it.
function senderWords(sender: string, checkCode: string | null | undefined): string {
  if (sender !== "live" && checkCode === SENDER_OWN_APP) return SENDER_OWN_APP_WORDS;
  return SENDER_WORDS[sender] ?? sender;
}

// Only on a live signed-in mailbox card: Add sender opens the sender's own app (client ID, secret and, for
// Outlook, its directory), then a passkey and the provider's sign-in; or Disconnect sender.
function SenderLine({ service, where, busy, canSign, onAdd, onStop }: SenderProps) {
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
      <p className="text-xs text-muted">
        {sender === null ? senderGuide(service.provider) : senderWords(sender, mailbox.sender_check_code)}
      </p>
      {sender !== null && !live && <p className="text-xs text-muted">{senderGuide(service.provider)}</p>}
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

function ServiceLine({ service }: { service: ConnectService }) {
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
          {service.key_expires_at !== null && <KeyEnds iso={service.key_expires_at} />}
        </p>
      );
    case "failing":
      return (
        <p className="text-xs text-body">
          Its last reads failed. It keeps trying; if this goes on, check {name} or give it a new key.
          {service.key_expires_at !== null && (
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

// How a service not yet added connects, in a few words (the "Add a service" list).
export function howItConnects(service: ConnectService): string {
  if (service.write_proof === "scopes") {
    return `Sign in with your own ${providerWords(service.provider).name} OAuth app: read-only access.`;
  }
  return needsKey(service) ? "Connect it with a read-only key." : "Type the addresses to watch: no key needed.";
}

// A workspace column shows only the services it uses: any connection it has, whatever its state.
export function inUse(service: ConnectService): boolean {
  return service.status !== "not_connected";
}

interface AddProps {
  project: ProjectConnections;
  // The catalogue services this workspace does not have yet.
  unused: ConnectService[];
  disabled: boolean;
  onPick: (connector: string) => void;
  onClose: () => void;
}

// The small "Add a service" picker under a column: one button per service the workspace does not have yet. Each
// starts the same Connect wizard for this workspace and service. Focus starts on the first service; the arrow keys
// move between them; Escape (or Cancel) closes it and focus goes back to "Add a service".
function AddServicePicker({ project, unused, disabled, onPick, onClose }: AddProps) {
  const ids = useId();
  const list = useRef<HTMLUListElement>(null);
  useEffect(() => {
    list.current?.querySelector("button")?.focus();
  }, []);
  function move(by: number) {
    const buttons = Array.from(list.current?.querySelectorAll("button") ?? []);
    const at = buttons.findIndex((button) => button === document.activeElement);
    if (buttons.length === 0) return;
    buttons[(at + by + buttons.length) % buttons.length]?.focus();
  }
  return (
    <div
      id={pickerId(project)}
      role="group"
      aria-labelledby={`${ids}-title`}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.stopPropagation();
          onClose();
        } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          move(event.key === "ArrowDown" ? 1 : -1);
        }
      }}
      className="flex flex-col gap-2.5 rounded-md border border-line-strong bg-panel p-3"
    >
      <p id={`${ids}-title`} className="text-[13px] font-semibold text-ink">
        Add a service to {project.name}
      </p>
      <ul ref={list} aria-label={`Services to add to ${project.name}`} className="flex flex-col gap-1.5">
        {unused.map((service) => (
          <li key={service.connector}>
            <button
              type="button"
              disabled={disabled}
              aria-label={`Connect ${service.display_name} on ${project.name}`}
              aria-describedby={`${ids}-${service.connector}`}
              onClick={() => {
                onPick(service.connector);
              }}
              className="flex w-full flex-col items-start gap-1 rounded-md border border-line px-3 py-2 text-left hover:border-brand hover:bg-brand-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-60"
            >
              <span className="flex flex-wrap items-center gap-2">
                <span className="text-[13.5px] font-medium text-ink">{service.display_name}</span>
                {service.category != null && <span className="text-xs text-muted">{service.category}</span>}
                <StateTag tone="ok" icon={ShieldCheck}>
                  read-only
                </StateTag>
              </span>
              <span id={`${ids}-${service.connector}`} className="flex flex-col gap-0.5 text-xs text-muted">
                {service.description != null && <span className="text-body">{service.description}</span>}{" "}
                <span>{howItConnects(service)}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
      <div>
        <button type="button" onClick={onClose} className={BUTTON}>
          Cancel
        </button>
      </div>
    </div>
  );
}

function addId(project: ProjectConnections): string {
  return `add-service-${project.slug}`;
}

function pickerId(project: ProjectConnections): string {
  return `add-service-picker-${project.slug}`;
}

interface GridProps {
  page: ConnectionsPage;
  busy: boolean;
  canSign: boolean;
  onStart: (start: Start) => void;
  onDisconnect: (project: ProjectConnections, service: ConnectService) => void;
  onRemove: (project: ProjectConnections, service: ConnectService) => void;
  onAddSender: (project: ProjectConnections, service: ConnectService, input: SenderClientInput) => void;
  onStopSender: (project: ProjectConnections, service: ConnectService) => void;
}

function removeId(project: ProjectConnections, service: ConnectService): string {
  return `remove-${project.slug}-${service.connector}`;
}

interface ConfirmProps {
  service: string;
  project: string;
  keyless?: boolean;
  busy: boolean;
  onRemove: () => void;
  onCancel: () => void;
}

// Remove deletes the sealed key for good, so it asks first, in place. Focus starts on Cancel (the safe
// choice); Escape cancels too.
function RemoveConfirm({ service, project, keyless = false, busy, onRemove, onCancel }: ConfirmProps) {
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
        {keyless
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

function Grid({ page, busy, canSign, onStart, onDisconnect, onRemove, onAddSender, onStopSender }: GridProps) {
  // Which connection's Remove is asking to be confirmed, which column's "Add a service" is open, and where focus
  // goes back after either closes.
  const [asking, setAsking] = useState<string | null>(null);
  const [adding, setAdding] = useState<string | null>(null);
  const returnTo = useRef<string | null>(null);
  useEffect(() => {
    if (asking === null && returnTo.current !== null) {
      document.getElementById(returnTo.current)?.focus();
      returnTo.current = null;
    }
  }, [asking, adding]);
  return (
    <div className="grid grid-cols-[repeat(auto-fill,minmax(22rem,1fr))] items-start gap-3">
      {page.projects.map((project) => {
        const used = project.services.filter(inUse);
        const unused = project.services.filter((service) => !inUse(service));
        return (
          <Panel key={project.slug} title={project.name} headingLevel={3} bodyClassName="">
            {project.services.length === 0 ? (
              <p className="px-4 py-3 text-[13px] text-muted">No services can be connected to this project yet.</p>
            ) : used.length === 0 ? (
              <p className="px-4 py-3 text-[13px] text-muted">No services connected yet.</p>
            ) : (
              <ul className="divide-y divide-line">
                {used.map((service) => {
                  const look = STATUS[service.status];
                  const where = `${service.display_name} on ${project.name}`;
                  return (
                    <li key={service.connector} className="flex flex-col gap-2 px-4 py-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[13.5px] font-medium text-ink">{service.display_name}</span>
                        <StateTag tone={look.tone} icon={look.icon}>
                          {look.word}
                        </StateTag>
                        {service.write_proof === "unavailable" && WORKING.has(service.status) && (
                          <span
                            className="inline-flex items-center gap-1 text-xs text-muted"
                            title={`${service.display_name} gives no way to prove a key cannot change things.`}
                          >
                            <ShieldQuestion className="size-3.5 shrink-0 text-warn" aria-hidden="true" />
                            {WRITE_UNVERIFIED_NOTE}
                          </span>
                        )}
                      </div>
                      <ServiceLine service={service} />
                      <SenderLine
                        service={service}
                        where={where}
                        busy={busy}
                        canSign={canSign}
                        onAdd={(input) => {
                          onAddSender(project, service, input);
                        }}
                        onStop={() => {
                          onStopSender(project, service);
                        }}
                      />
                      <div className="flex flex-wrap gap-2">
                        {(OPEN.has(service.status) || canReconnect(service)) && (
                          <button
                            type="button"
                            disabled={busy || !canSign}
                            aria-label={`Connect ${where}`}
                            onClick={() => {
                              onStart({ intent: "connect", slug: project.slug, connector: service.connector });
                            }}
                            className={BUTTON_GHOST}
                          >
                            <PlugZap className="size-3.5" aria-hidden="true" />
                            Connect
                          </button>
                        )}
                        {WORKING.has(service.status) && (
                          <>
                            {needsKey(service) && (
                              <button
                                type="button"
                                disabled={busy || !canSign}
                                aria-label={`New key for ${where}`}
                                onClick={() => {
                                  onStart({ intent: "rotate", slug: project.slug, connector: service.connector });
                                }}
                                className={BUTTON_GHOST}
                              >
                                <KeyRound className="size-3.5" aria-hidden="true" />
                                New key
                              </button>
                            )}
                            <button
                              type="button"
                              disabled={busy}
                              aria-label={`Disconnect ${where}`}
                              onClick={() => {
                                onDisconnect(project, service);
                              }}
                              className={BUTTON_GHOST}
                            >
                              <Unplug className="size-3.5" aria-hidden="true" />
                              Disconnect
                            </button>
                          </>
                        )}
                        {service.status !== "not_connected" && (
                          <button
                            id={removeId(project, service)}
                            type="button"
                            disabled={busy || asking !== null}
                            aria-label={`Remove ${where}`}
                            aria-expanded={asking === removeId(project, service)}
                            onClick={() => {
                              setAsking(removeId(project, service));
                            }}
                            className={BUTTON_GHOST}
                          >
                            <Trash2 className="size-3.5" aria-hidden="true" />
                            Remove
                          </button>
                        )}
                      </div>
                      {asking === removeId(project, service) && (
                        <RemoveConfirm
                          service={service.display_name}
                          project={project.name}
                          keyless={!needsKey(service)}
                          busy={busy}
                          onRemove={() => {
                            setAsking(null);
                            onRemove(project, service);
                          }}
                          onCancel={() => {
                            returnTo.current = removeId(project, service);
                            setAsking(null);
                          }}
                        />
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
            {unused.length > 0 && (
              <div className="flex flex-col gap-2.5 border-t border-line px-4 py-3">
                <div>
                  <button
                    id={addId(project)}
                    type="button"
                    disabled={busy || !canSign}
                    aria-label={`Add a service to ${project.name}`}
                    aria-expanded={adding === project.slug}
                    aria-controls={adding === project.slug ? pickerId(project) : undefined}
                    onClick={() => {
                      setAdding(adding === project.slug ? null : project.slug);
                    }}
                    className={BUTTON_GHOST}
                  >
                    <Plus className="size-3.5" aria-hidden="true" />
                    Add a service
                  </button>
                </div>
                {adding === project.slug && (
                  <AddServicePicker
                    project={project}
                    unused={unused}
                    disabled={busy || !canSign}
                    onPick={(connector) => {
                      setAdding(null);
                      onStart({ intent: "connect", slug: project.slug, connector });
                    }}
                    onClose={() => {
                      returnTo.current = addId(project);
                      setAdding(null);
                    }}
                  />
                )}
              </div>
            )}
          </Panel>
        );
      })}
    </div>
  );
}

// Each probe in plain words; for a service that can't prove a key read-only, the write line says so instead.
function ProbeLines({ result, unverified }: { result: ConnectResult; unverified: string | null }) {
  const unproven = result.code === "connect.accepted_write_unverified" && unverified !== null;
  return (
    <ul aria-label="What the key test found" className="flex flex-col gap-1.5">
      {unproven && (
        <li key="unverified" className="order-last flex items-start gap-2 text-[13px] text-ink">
          <ShieldQuestion className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
          {unverified}
        </li>
      )}
      {result.probes.filter((probe) => !unproven || probe.kind === "read").map((probe) => (
        <li key={probe.kind} className="flex items-start gap-2 text-[13px] text-ink">
          {probe.good ? (
            <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
          ) : (
            <CircleX className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
          )}
          {probe.says}
        </li>
      ))}
    </ul>
  );
}

interface WizardProps {
  page: ConnectionsPage;
  start: Start;
  canSign: boolean;
  onPage: (page: ConnectionsPage) => void;
  onClose: () => void;
  // Where the browser goes for a sign-in (Google's page); the real window by default, a stand-in in tests.
  navigate?: ((url: string) => void) | undefined;
}

function leaveFor(url: string): void {
  window.location.assign(url);
}

// The Connect wizard. The key lives only in its own box until it is sent, then the box is emptied.
export function ConnectWizard({ page, start, canSign, onPage, onClose, navigate = leaveFor }: WizardProps) {
  const ids = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const preset = start.slug !== null && start.connector !== null;
  const [step, setStep] = useState<Step>(preset ? "guide" : "project");
  const [slug, setSlug] = useState<string | null>(start.slug);
  const [connector, setConnector] = useState<string | null>(start.connector);
  const [guide, setGuide] = useState<ConnectGuide | null>(null);
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [key, setKey] = useState("");
  const [ends, setEnds] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<ConnectResult | null>(null);
  const [loading, setLoading] = useState(preset);
  const [attested, setAttested] = useState(false);
  // "saved": use the key already saved on this server (offered only when there is one); "paste": paste a key.
  const [keyFrom, setKeyFrom] = useState<"saved" | "paste">("saved");
  // A sign-in service (ADR-045): the customer's own OAuth client (and, for Microsoft, its directory), and the
  // provider's page once a sign-in started.
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [directory, setDirectory] = useState("common");
  // Outlook only (ADR-SEC-020): the owner may also let it read shared mailboxes their account can open.
  const [shared, setShared] = useState(false);
  const [signInUrl, setSignInUrl] = useState<string | null>(null);
  const intent = start.intent;

  const project = page.projects.find((p) => p.slug === slug) ?? null;
  const service = project?.services.find((s) => s.connector === connector) ?? null;
  const choosable = page.projects.filter((p) => p.services.some((s) => OPEN.has(s.status)));
  const name = guide?.display_name ?? service?.display_name ?? "the service";

  // Each step (and the guide once it arrives) moves the focus to its heading, for keyboard and screen readers.
  useEffect(() => {
    heading.current?.focus();
  }, [step, guide]);

  function loadGuide(where: string, which: string) {
    setLoading(true);
    setProblem(null);
    api.connectGuide(where, which).then(
      (found) => {
        setGuide(found);
        setLoading(false);
        setStep("guide");
      },
      (failure: unknown) => {
        setProblem(connectSaid(failure));
        setLoading(false);
      },
    );
  }

  // Opened on one project's service (Connect or New key on the grid): its guide, once.
  useEffect(() => {
    if (start.slug === null || start.connector === null) return;
    let live = true;
    api.connectGuide(start.slug, start.connector).then(
      (found) => {
        if (!live) return;
        setGuide(found);
        setLoading(false);
      },
      (failure: unknown) => {
        if (!live) return;
        setProblem(connectSaid(failure));
        setLoading(false);
      },
    );
    return () => {
      live = false;
    };
  }, [start.slug, start.connector]);

  const settingProblems = guide === null || intent === "rotate" ? {} : Object.fromEntries(
    guide.settings.map((s) => [s.name, settingProblem(s, texts[s.name] ?? "")]),
  );
  const cleanedKey = key.trim();
  const keyWrong = guide === null || cleanedKey === "" ? null : keyProblem(cleanedKey, guide);
  const today = new Date().toISOString().slice(0, 10);
  const endsWrong = ends !== "" && ends <= today ? "The end date must be after today." : null;
  const unprovable = guide?.write_proof === "unavailable";
  // Probes run AND the owner's word is needed (Stripe: some writes cannot be probed safely).
  const partlyProvable = guide?.write_proof === "probe" && guide.attest_required === true;
  const needsWord = unprovable || partlyProvable;
  // A service with no key (uptime): settings only, confirmed with Windows Hello; nothing to paste or test.
  const keyless = guide !== null && !needsKey(guide);
  // The key already saved on this server (Healthchecks: the one Monitoring reads), for a new connection only.
  const useSaved = !keyless && intent === "connect" && guide?.saved_key === true && keyFrom === "saved";
  const oauth = guide?.oauth ?? null;
  const words = providerWords(oauth?.provider);
  const microsoft = oauth?.provider === "microsoft";
  const callback = guide === null ? null : callbackAddress(window.location.origin, guide);
  const cleanClientId = clientId.trim();
  const cleanSecret = clientSecret.trim();
  const cleanDirectory = directory.trim().toLowerCase() || "common";
  const clientWrong =
    clientProblem(cleanClientId, cleanSecret, oauth?.provider) ?? (microsoft ? directoryProblem(directory) : null);
  const clientReady = cleanClientId !== "" && cleanSecret !== "" && clientWrong === null;
  const settingsReady = Object.values(settingProblems).every((p) => p === null);
  const ready =
    guide !== null &&
    settingsReady &&
    (keyless ||
      ((!needsWord || attested) && (useSaved || (cleanedKey !== "" && keyWrong === null)) && endsWrong === null));

  // A sign-in: Windows Hello signs this client, then the browser goes to the provider. Nothing is kept until it
  // comes back and the server proves the grant (exact read-only scopes, a read). The secret box empties when sent.
  function signIn() {
    if (!clientReady || slug === null || connector === null) return;
    const input: OAuthClientInput = microsoft
      ? { client_id: cleanClientId, client_secret: cleanSecret, tenant: cleanDirectory, shared }
      : { client_id: cleanClientId, client_secret: cleanSecret };
    setClientSecret("");
    setProblem(null);
    setStep("checking");
    withPasskeyIfNeeded(
      () => api.oauthStart(slug, connector, input),
      () => api.oauthOptions(slug, connector, input),
      (credential) => api.oauthStart(slug, connector, input, credential),
    ).then(
      (url) => {
        setSignInUrl(url);
        setStep("result");
        navigate(url);
      },
      (failure: unknown) => {
        setProblem(connectSaid(failure));
        setStep("key");
      },
    );
  }

  function send() {
    if (oauth !== null) {
      signIn();
      return;
    }
    if (!ready || slug === null || connector === null) return;
    const sentKey = keyless || useSaved ? "" : cleanedKey;
    setKey(""); // never kept on the page once it is sent
    setProblem(null);
    setStep("checking");
    const expires_at = ends === "" || keyless ? null : `${ends}T23:59:59Z`;
    const attest_read_only = needsWord && attested;
    const asked =
      intent === "connect"
        ? (() => {
            const input: ConnectInput = {
              settings: settingValues(guide, texts),
              key: sentKey,
              expires_at,
              attest_read_only,
              ...(useSaved ? { use_saved_key: true } : {}),
            };
            return withPasskeyIfNeeded(
              () => api.connect(slug, connector, input),
              () => api.connectOptions(slug, connector, input),
              (credential) => api.connect(slug, connector, input, credential),
            );
          })()
        : withPasskeyIfNeeded(
            () => api.rotate(slug, connector, { key: sentKey, expires_at, attest_read_only }),
            () => api.rotateOptions(slug, connector, { key: sentKey, expires_at, attest_read_only }),
            (credential) => api.rotate(slug, connector, { key: sentKey, expires_at, attest_read_only }, credential),
          );
    asked.then(
      (answer) => {
        setResult(answer);
        onPage(answer.page);
        setStep("result");
      },
      (failure: unknown) => {
        setProblem(connectSaid(failure));
        setStep("key");
      },
    );
  }

  const labels = oauth !== null ? oauthLabels(words) : keyless ? KEYLESS_LABELS : {};
  const shownSteps = STEPS.filter(({ step: s }) => !preset || (s !== "project" && s !== "service")).map((one) => ({
    ...one,
    label: labels[one.step] ?? one.label,
  }));
  const title =
    intent === "rotate" ? `New key for ${name}${project ? ` on ${project.name}` : ""}` : "Connect a service";

  return (
    <section
      aria-labelledby={`${ids}-title`}
      className="flex flex-col gap-4 rounded-lg border border-line-strong bg-panel p-5 shadow-panel"
      onKeyDown={(event) => {
        if (event.key === "Escape" && step !== "checking") onClose();
      }}
    >
      <div className="flex items-start justify-between gap-3">
        <h2 id={`${ids}-title`} className="text-[17px] font-semibold tracking-[-0.015em] text-ink">
          {title}
        </h2>
        <button
          type="button"
          aria-label="Close"
          disabled={step === "checking"}
          onClick={onClose}
          className={BUTTON_GHOST}
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>

      <ol aria-label="Steps" className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        {shownSteps.map(({ step: s, label }, n) => (
          <li
            key={s}
            aria-current={s === step ? "step" : undefined}
            className={s === step ? "font-semibold text-ink" : undefined}
          >
            {n + 1}. {label}
          </li>
        ))}
      </ol>

      {problem !== null && (
        <p role="alert" className={`flex items-start gap-2 ${NOTE_ALERT}`}>
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
          {problem}
        </p>
      )}

      {step === "project" && (
        <fieldset className="flex flex-col gap-3">
          <legend className="contents">
            <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
              Which project is it for?
            </h3>
          </legend>
          {choosable.length === 0 ? (
            <p className="text-[13px] text-muted">Every service offered to your projects is connected.</p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {choosable.map((p) => (
                <label key={p.slug} className={MODE_CHIP}>
                  <input
                    type="radio"
                    name={`${ids}-project`}
                    checked={slug === p.slug}
                    onChange={() => {
                      setSlug(p.slug);
                      setConnector(null);
                    }}
                    className="sr-only"
                  />
                  {p.name}
                </label>
              ))}
            </div>
          )}
          <div className="flex gap-2">
            <button
              type="button"
              disabled={slug === null}
              onClick={() => {
                setStep("service");
              }}
              className={BUTTON_PRIMARY}
            >
              Next
            </button>
          </div>
        </fieldset>
      )}

      {step === "service" && project !== null && (
        <fieldset className="flex flex-col gap-3">
          <legend className="contents">
            <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
              Which service for {project.name}?
            </h3>
          </legend>
          <div className="flex flex-wrap gap-2">
            {project.services
              .filter((s) => OPEN.has(s.status))
              .map((s) => (
                <label key={s.connector} className={MODE_CHIP}>
                  <input
                    type="radio"
                    name={`${ids}-service`}
                    checked={connector === s.connector}
                    onChange={() => {
                      setConnector(s.connector);
                    }}
                    className="sr-only"
                  />
                  {s.display_name}
                </label>
              ))}
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                setStep("project");
              }}
              className={BUTTON}
            >
              <ArrowLeft className="size-4" aria-hidden="true" />
              Back
            </button>
            <button
              type="button"
              disabled={connector === null || loading}
              onClick={() => {
                if (connector !== null) loadGuide(project.slug, connector);
              }}
              className={BUTTON_PRIMARY}
            >
              Next
            </button>
          </div>
        </fieldset>
      )}

      {step === "guide" && guide === null && (
        <p ref={heading} tabIndex={-1} className="text-[13px] text-muted outline-none">
          {loading ? "Loading the guide…" : "The guide could not be loaded."}
        </p>
      )}

      {step === "guide" && guide !== null && (
        <div className="flex flex-col gap-4">
          <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
            {oauth !== null
              ? `Make your own OAuth app for ${guide.display_name}`
              : keyless
                ? `What ${guide.display_name} watches`
                : `Make a read-only key at ${guide.display_name}`}
          </h3>
          <ol className="flex list-decimal flex-col gap-1.5 pl-5 text-[13px] text-body">
            {guide.steps.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ol>
          {guide.deep_link !== null && (
            <div>
              <a href={guide.deep_link} target="_blank" rel="noopener noreferrer" className={BUTTON}>
                <ExternalLink className="size-4" aria-hidden="true" />
                Open {guide.display_name}
                <span className="sr-only"> (opens in a new tab)</span>
              </a>
            </div>
          )}
          {oauth !== null ? (
            <div className={NOTE_PLAIN}>
              <p className="font-medium">Allow exactly this access, and nothing else:</p>
              <ul aria-label="Access to allow" className="mt-1.5 flex flex-col gap-1">
                {oauth.scopes.map((scope) => (
                  <li key={scope} className="flex items-start gap-1.5">
                    <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
                    <code className="break-all text-xs">{scope}</code>
                  </li>
                ))}
              </ul>
              {callback !== null && (
                <div className="mt-2">
                  <p className="font-medium">Authorised redirect URI to add, exactly:</p>
                  <div className="mt-1 flex flex-wrap items-center gap-2">
                    <code aria-label="Redirect URI" className="break-all text-xs">
                      {callback}
                    </code>
                    <button
                      type="button"
                      onClick={() => {
                        void navigator.clipboard.writeText(callback);
                      }}
                      className={BUTTON_GHOST}
                    >
                      <Copy className="size-3.5" aria-hidden="true" />
                      Copy
                    </button>
                  </div>
                  <p className="mt-1 text-xs text-muted">
                    It is the address this page is open at. Connect from this same address: if you also open the
                    dashboard at another one (localhost or your site address), add that address&apos;s redirect URI
                    too, or connect from here.
                  </p>
                </div>
              )}
              <p className="mt-2 text-xs text-muted">
                It is your own app: nobody else's app ever sees your mail. After you sign in we check {words.name} gave
                exactly read-only access and that the mailbox can be read; anything wider is refused and nothing is saved.
                Emails are read by code every few minutes; only counts are shown.
              </p>
            </div>
          ) : keyless ? (
            <div className={NOTE_PLAIN}>
              <p className="font-medium">No key is needed.</p>
              <p className="mt-1.5 text-xs text-muted">
                Only public https addresses can be watched: each is checked before it is saved. You confirm the
                addresses with Windows Hello, because they change what is asked on your behalf.
              </p>
            </div>
          ) : (
            <div className={NOTE_PLAIN}>
              <p className="font-medium">Tick exactly these permissions, and nothing else:</p>
              <ul aria-label="Permissions to tick" className="mt-1.5 flex flex-col gap-1">
                {guide.required_read_permissions.map((permission) => (
                  <li key={permission} className="flex items-start gap-1.5">
                    <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
                    {permission}
                  </li>
                ))}
              </ul>
              <p className="mt-2 text-xs text-muted">
                We test the key before saving it: it must be able to read and must be refused when it tries to change
                something. A key that can change anything is not saved.
              </p>
            </div>
          )}
          <div className="flex gap-2">
            {!preset && (
              <button
                type="button"
                onClick={() => {
                  setStep("service");
                }}
                className={BUTTON}
              >
                <ArrowLeft className="size-4" aria-hidden="true" />
                Back
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setStep("key");
              }}
              className={BUTTON_PRIMARY}
            >
              {oauth !== null ? "I have the client ID" : keyless ? "Next" : "I have the key"}
            </button>
          </div>
        </div>
      )}

      {step === "key" && guide !== null && oauth !== null && (
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            send();
          }}
        >
          <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
            Your OAuth client
          </h3>
          <div>
            <label htmlFor={`${ids}-client-id`} className={LABEL}>
              Client ID
            </label>
            <input
              id={`${ids}-client-id`}
              value={clientId}
              onChange={(event) => {
                setClientId(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              placeholder={words.clientHint}
              className={FIELD_MONO}
            />
            <p className="mt-1 text-xs text-muted">Not secret: kept with the connection.</p>
          </div>
          {microsoft && (
            <div>
              <label htmlFor={`${ids}-directory`} className={LABEL}>
                Directory
              </label>
              <input
                id={`${ids}-directory`}
                value={directory}
                onChange={(event) => {
                  setDirectory(event.target.value);
                }}
                autoComplete="off"
                spellCheck={false}
                maxLength={253}
                className={FIELD_MONO}
              />
              <p className="mt-1 text-xs text-muted">
                Your Directory (tenant) ID for one organisation; common for any work or personal account; organizations
                for work accounts only; consumers for personal accounts only. Not secret: kept with the connection.
              </p>
            </div>
          )}
          {microsoft && (
            <div className="text-[13px] text-ink">
              <label className="flex items-start gap-2">
                <input
                  type="checkbox"
                  checked={shared}
                  onChange={(event) => {
                    setShared(event.target.checked);
                  }}
                  className="mt-0.5 accent-brand"
                />
                Also read shared mailboxes
              </label>
              <p className="mt-1 text-xs text-muted">
                Only the owner can tick this. Tick it only if your app also has the Mail.Read.Shared permission. Then
                list the shared mailboxes to read (such as support@) on the project's Email tab; only those your
                account can already open are read. Leave it unticked otherwise.
              </p>
            </div>
          )}
          <div>
            <label htmlFor={`${ids}-client-secret`} className={LABEL}>
              Client secret
            </label>
            <input
              id={`${ids}-client-secret`}
              type="password"
              value={clientSecret}
              onChange={(event) => {
                setClientSecret(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              maxLength={MAX_SECRET}
              aria-describedby={`${ids}-client-check`}
              className={FIELD_MONO}
            />
            <p id={`${ids}-client-check`} aria-live="polite" className="mt-1 text-xs text-muted">
              {clientWrong !== null ? (
                <span className="text-ink">{clientWrong}</span>
              ) : (
                "Sent once, locked in the vault, never shown again."
              )}
            </p>
          </div>
          {!canSign && (
            <p className={NOTE_WARN}>Set up your passkey first (Access tab): connections are saved with Windows Hello.</p>
          )}
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                setStep("guide");
              }}
              className={BUTTON}
            >
              <ArrowLeft className="size-4" aria-hidden="true" />
              Back
            </button>
            <button type="submit" disabled={!clientReady || !canSign} className={BUTTON_PRIMARY}>
              <ScanFace className="size-4" aria-hidden="true" />
              Confirm with Windows Hello and sign in
            </button>
          </div>
        </form>
      )}

      {step === "key" && guide !== null && oauth === null && (
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            send();
          }}
        >
          <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
            {keyless ? "Settings" : intent === "connect" ? "Settings and key" : "The new key"}
          </h3>
          {intent === "connect" &&
            guide.settings.map((setting) => {
              const fieldId = `${ids}-setting-${setting.name}`;
              const text = texts[setting.name] ?? "";
              const wrong = text.trim() === "" ? null : (settingProblems[setting.name] ?? null);
              return (
                <div key={setting.name}>
                  <label htmlFor={fieldId} className={LABEL}>
                    {setting.label}
                    {setting.required ? "" : " (optional)"}
                  </label>
                  <input
                    id={fieldId}
                    value={text}
                    onChange={(event) => {
                      setTexts({ ...texts, [setting.name]: event.target.value });
                    }}
                    type={setting.kind === "url" ? "url" : "text"}
                    autoComplete="off"
                    spellCheck={false}
                    required={setting.required}
                    aria-invalid={wrong !== null}
                    aria-describedby={`${fieldId}-hint`}
                    placeholder={setting.kind === "url" ? "https://" : undefined}
                    className={FIELD}
                  />
                  <p id={`${fieldId}-hint`} className="mt-1 text-xs text-muted">
                    {wrong ?? (setting.kind === "list" ? "Separate several with commas." : "Not secret: shown on this page.")}
                  </p>
                </div>
              );
            })}
          {intent === "rotate" && service !== null && Object.keys(service.settings).length > 0 && (
            <p className="text-[13px] text-muted">Its settings stay as they are.</p>
          )}
          {!keyless && intent === "connect" && guide.saved_key === true && (
            <fieldset>
              <legend className={LABEL}>Which key?</legend>
              <label className="mt-1 flex items-start gap-2 text-[13px] text-ink">
                <input
                  type="radio"
                  name={`${ids}-key-from`}
                  checked={keyFrom === "saved"}
                  onChange={() => {
                    setKeyFrom("saved");
                  }}
                  className="mt-0.5 accent-brand"
                />
                Use the {guide.display_name} key already saved on this server
              </label>
              <label className="mt-1 flex items-start gap-2 text-[13px] text-ink">
                <input
                  type="radio"
                  name={`${ids}-key-from`}
                  checked={keyFrom === "paste"}
                  onChange={() => {
                    setKeyFrom("paste");
                  }}
                  className="mt-0.5 accent-brand"
                />
                Paste a key
              </label>
              {useSaved && (
                <p className="mt-1 text-xs text-muted">
                  The server uses the key it already has; it is never shown here. It is tested the same way as a
                  pasted key.
                </p>
              )}
            </fieldset>
          )}
          {!keyless && !useSaved && (
            <div>
              <label htmlFor={`${ids}-key`} className={LABEL}>
                {guide.key_label}
              </label>
              <input
                id={`${ids}-key`}
                type="password"
                value={key}
                onChange={(event) => {
                  setKey(event.target.value);
                }}
                autoComplete="off"
                spellCheck={false}
                maxLength={MAX_KEY}
                aria-invalid={keyWrong !== null}
                aria-describedby={`${ids}-key-check`}
                placeholder={guide.key_prefix !== null ? `${guide.key_prefix}…` : "Paste the key"}
                className={FIELD_MONO}
              />
              <p id={`${ids}-key-check`} aria-live="polite" className="mt-1 text-xs text-muted">
                {cleanedKey === "" ? (
                  guide.key_prefix !== null ? (
                    `A ${guide.key_label ?? "key"} starts with ${guide.key_prefix}. It is sent once and never shown again.`
                  ) : (
                    "It is sent once and never shown again."
                  )
                ) : keyWrong !== null ? (
                  <span className="text-ink">{keyWrong}</span>
                ) : (
                  <span className="inline-flex items-center gap-1 text-ink">
                    <CircleCheck className="size-3.5 text-ok" aria-hidden="true" />
                    Looks like a {guide.key_label}.
                  </span>
                )}
              </p>
            </div>
          )}
          {!keyless && (
            <div>
              <label htmlFor={`${ids}-ends`} className={LABEL}>
                The key's end date (optional)
              </label>
              <input
                id={`${ids}-ends`}
                type="date"
                value={ends}
                min={today}
                onChange={(event) => {
                  setEnds(event.target.value);
                }}
                aria-invalid={endsWrong !== null}
                aria-describedby={`${ids}-ends-hint`}
                className={`${FIELD} w-auto`}
              />
              <p id={`${ids}-ends-hint`} className="mt-1 text-xs text-muted">
                {endsWrong ??
                  (guide.expiry === "ask"
                    ? "Enter the end date you set for the key, so you are reminded before it ends."
                    : guide.expiry === "header"
                      ? `Leave it empty: ${guide.display_name} says when the key ends.`
                      : `Leave it empty and you will be reminded to make a new key after ${guide.default_days ?? 90} days.`)}
              </p>
            </div>
          )}
          {guide.write_proof === "unavailable" && (
            <div className={NOTE_WARN}>
              <p className="flex items-start gap-1.5 font-medium">
                <ShieldQuestion className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
                {guide.display_name} gives no way to prove a key cannot change things.
              </p>
              {guide.unverified_reason !== null && <p className="mt-1">{guide.unverified_reason}</p>}
              <p className="mt-1">We still check the key can read. The rest is on your word:</p>
              <label className="mt-2 flex items-start gap-2">
                <input
                  type="checkbox"
                  checked={attested}
                  required
                  onChange={(event) => {
                    setAttested(event.target.checked);
                  }}
                  className="mt-0.5 accent-brand"
                />
                I created this key with only these read permissions: {guide.required_read_permissions.join(", ")}.
              </label>
            </div>
          )}
          {partlyProvable && (
            <div className={NOTE_WARN}>
              <p className="flex items-start gap-1.5 font-medium">
                <ShieldQuestion className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
                We test that the key is refused on every change {guide.display_name} lets us try safely.
              </p>
              <p className="mt-1">Some changes cannot be tried safely, so for those we need your word too:</p>
              <label className="mt-2 flex items-start gap-2">
                <input
                  type="checkbox"
                  checked={attested}
                  required
                  onChange={(event) => {
                    setAttested(event.target.checked);
                  }}
                  className="mt-0.5 accent-brand"
                />
                I made this key with Read permissions only, and no Write permission anywhere.
              </label>
            </div>
          )}
          {!canSign && (
            <p className={NOTE_WARN}>Set up your passkey first (Access tab): keys are saved with Windows Hello.</p>
          )}
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                setStep("guide");
              }}
              className={BUTTON}
            >
              <ArrowLeft className="size-4" aria-hidden="true" />
              Back
            </button>
            <button type="submit" disabled={!ready || !canSign} className={BUTTON_PRIMARY}>
              <ScanFace className="size-4" aria-hidden="true" />
              {keyless ? "Confirm with Windows Hello" : "Test the key with Windows Hello"}
            </button>
          </div>
        </form>
      )}

      {step === "checking" && (
        <p ref={heading} tabIndex={-1} role="status" className="text-[13px] text-body outline-none">
          {oauth !== null
            ? `Confirm with Windows Hello, then ${words.name} asks you to allow read-only access to ${name}. Nothing is saved until you come back and the access is proven read-only.`
            : keyless
              ? `Confirm with Windows Hello to let ${name} watch these addresses. Nothing is saved or asked until you do.`
              : `Confirm with Windows Hello, then we test the key with ${name}: one read it must be allowed, and one change it must be refused. Nothing is saved unless both go as they should.`}
        </p>
      )}

      {step === "result" && signInUrl !== null && (
        <p ref={heading} tabIndex={-1} role="status" className="text-[13px] text-body outline-none">
          Taking you to {words.name} to sign in. If nothing happens,{" "}
          <a href={signInUrl} className="underline">
            open {words.name}'s sign-in page
          </a>
          .
        </p>
      )}

      {step === "result" && result !== null && result.accepted && (
        <div className="flex flex-col gap-3">
          <h3
            ref={heading}
            tabIndex={-1}
            className="flex items-center gap-2 text-[14px] font-semibold text-ink outline-none"
          >
            <CircleCheck className="size-4 text-ok" aria-hidden="true" />
            {intent === "connect" ? `${name} is connected and live` : `${name} has its new key`}
          </h3>
          {result.probes.length > 0 && (
            <ProbeLines
              result={result}
              unverified={guide?.write_proof === "unavailable" ? writeUnverified(name, guide.unverified_reason) : null}
            />
          )}
          {result.code === "connect.accepted_proven_and_attested" && (
            <p className="flex items-start gap-2 text-[13px] text-ink">
              <ShieldQuestion className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
              Refused on every change we could test. The changes that cannot be tested safely rest on your word: no
              Write permission anywhere.
            </p>
          )}
          {result.key_expires_at !== null && (
            <p className="text-[13px] text-body">
              {name} says this key ends on {day(result.key_expires_at)}. You will be reminded before then.
            </p>
          )}
          <p className="text-[13px] text-body">
            {keyless ? "No key was needed, so nothing was stored in the vault." : "The key is locked in the vault and never shown again."}
            {project !== null && ` The first numbers show on ${project.name}'s page within a few minutes.`}
          </p>
          <div>
            <button type="button" onClick={onClose} className={BUTTON_PRIMARY}>
              Done
            </button>
          </div>
        </div>
      )}

      {step === "result" && result !== null && !result.accepted && (
        <div className="flex flex-col gap-3">
          <div role="alert" className={NOTE_ALERT}>
            <h3
              ref={heading}
              tabIndex={-1}
              className="flex items-center gap-2 text-[14px] font-semibold text-ink outline-none"
            >
              <CircleX className="size-4 text-alert" aria-hidden="true" />
              Not connected: nothing was saved
            </h3>
            <p className="mt-1.5">{result.says}</p>
            {result.alarm && (
              <p className="mt-1.5 font-medium">
                Check {name} now for anything new, and delete this key there.
              </p>
            )}
          </div>
          <ProbeLines
            result={result}
            unverified={guide?.write_proof === "unavailable" ? writeUnverified(name, guide.unverified_reason) : null}
          />
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                setResult(null);
                setStep("guide");
              }}
              className={BUTTON_PRIMARY}
            >
              Try another key
            </button>
            <button type="button" onClick={onClose} className={BUTTON}>
              Close
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

// Back from the provider (ADR-045): the page sends what came back, signed in, from its own origin, and says how
// it went.
// Shown wherever the dashboard opens; the values were already taken out of the address bar.
export function OAuthReturnNote({ back, onOpen }: { back: OAuthReturn; onOpen: () => void }) {
  const [answer, setAnswer] = useState<{ result: OAuthResult } | { problem: string } | null>(null);
  const sent = useRef(false);
  useEffect(() => {
    if (sent.current) return; // a sign-in's state works once: never sent twice
    sent.current = true;
    api.oauthFinish(back).then(
      (result) => {
        setAnswer({ result });
      },
      (failure: unknown) => {
        setAnswer({ problem: connectSaid(failure) });
      },
    );
  }, [back]);
  if (answer === null) {
    return (
      <p role="status" className={NOTE_PLAIN}>
        Checking the access you allowed…
      </p>
    );
  }
  const good = "result" in answer && answer.result.accepted;
  const says = "result" in answer ? answer.result.says : answer.problem;
  return (
    <div role={good ? "status" : "alert"} className={`flex flex-wrap items-center gap-3 ${good ? NOTE_PLAIN : NOTE_ALERT}`}>
      {good ? (
        <CircleCheck className="size-4 shrink-0 text-ok" aria-hidden="true" />
      ) : (
        <CircleX className="size-4 shrink-0 text-alert" aria-hidden="true" />
      )}
      <p className="max-w-[70ch] flex-1">{good ? `Mailbox connected. ${says}` : `Not connected: ${says}`}</p>
      <button type="button" onClick={onOpen} className={BUTTON}>
        Open Connectors
      </button>
    </div>
  );
}

// Where the Connect wizard opens straight away: a chat's "Open the Connect screen" card (ADR-SEC-021).
export interface ConnectAt {
  slug: string;
  connector: string;
}

interface Props {
  canSign: boolean;
  navigate?: ((url: string) => void) | undefined;
  startWith?: ConnectAt | null | undefined;
}

// The Connectors tab's own part: the grid of each project's services, and the Connect wizard.
export function ConnectorsPanel({ canSign, navigate, startWith = null }: Props) {
  const [load, setLoad] = useState<Load<ConnectionsPage>>({ state: "loading" });
  const [start, setStart] = useState<Start | null>(
    startWith === null ? null : { intent: "connect", slug: startWith.slug, connector: startWith.connector },
  );
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api.connections().then(
      (page) => {
        if (live) setLoad({ state: "ready", data: page });
      },
      (failure: unknown) => {
        if (live) setLoad({ state: "failed", why: connectSaid(failure) });
      },
    );
    return () => {
      live = false;
    };
  }, []);

  function takeAway(change: Promise<ConnectionsPage>, said: string) {
    setBusy(true);
    setProblem(null);
    setDone(null);
    change.then(
      (page) => {
        setLoad({ state: "ready", data: page });
        setDone(said);
        setBusy(false);
      },
      (failure: unknown) => {
        setProblem(connectSaid(failure));
        setBusy(false);
      },
    );
  }

  if (load.state === "loading") return null;
  if (load.state === "failed") {
    return <p className="text-[13px] text-muted">Connected services could not be loaded: {load.why}</p>;
  }
  const page = load.data;
  if (!page.available) {
    return <p className="text-[13px] text-muted">{CONNECT_PROBLEM["connect.not_available"]}</p>;
  }
  return (
    <div className="flex flex-col gap-3">
      <Panel
        title={<KeyTitle icon={PlugZap}>Connect a service</KeyTitle>}
        bodyClassName="flex flex-wrap items-center gap-3 p-4"
      >
        <p className="max-w-[70ch] flex-1 text-[13px] text-body">
          See a service's live numbers on a project's page: make a read-only key at the service, paste it here, and
          confirm with Windows Hello. The key is tested first and saved only if it can read and cannot change
          anything.
        </p>
        {canSign ? (
          <button
            type="button"
            disabled={busy || start !== null}
            onClick={() => {
              setDone(null);
              setStart({ intent: "connect", slug: null, connector: null });
            }}
            className={BUTTON_PRIMARY}
          >
            <PlugZap className="size-4" aria-hidden="true" />
            Connect a service
          </button>
        ) : (
          <p className="text-[13px] text-muted">Set up your passkey first (Access tab): keys are saved with Windows Hello.</p>
        )}
      </Panel>

      <ImportBanner
        canSign={canSign}
        said={connectSaid}
        onPage={(next) => {
          setLoad({ state: "ready", data: next });
        }}
      />

      {problem !== null && (
        <p role="alert" className={`flex items-start gap-2 ${NOTE_ALERT}`}>
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
          {problem}
        </p>
      )}
      {done !== null && (
        <p role="status" className={NOTE_PLAIN}>
          {done}
        </p>
      )}

      {start !== null && (
        <ConnectWizard
          key={`${start.intent}:${start.slug ?? ""}:${start.connector ?? ""}`}
          page={page}
          start={start}
          canSign={canSign}
          navigate={navigate}
          onPage={(next) => {
            setLoad({ state: "ready", data: next });
          }}
          onClose={() => {
            setStart(null);
          }}
        />
      )}

      <Grid
        page={page}
        busy={busy}
        canSign={canSign}
        onStart={(next) => {
          setDone(null);
          setStart(next);
        }}
        onDisconnect={(project, service) => {
          takeAway(
            api.disconnect(project.slug, service.connector),
            `${service.display_name} is disconnected from ${project.name}.${needsKey(service) ? " Its key was deleted." : ""}${removeAtProvider(service)}`,
          );
        }}
        onAddSender={(project, service, input) => {
          // Windows Hello signs adding a sender to this mailbox; then the browser goes to the provider's sign-in,
          // which comes back through the same finish as Connect. Nothing is kept until the grant is proven.
          setBusy(true);
          setProblem(null);
          setDone(null);
          withPasskeyIfNeeded(
            () => api.senderStart(project.slug, service.connector, input),
            () => api.senderOptions(project.slug, service.connector, input),
            (credential) => api.senderStart(project.slug, service.connector, input, credential),
          ).then(
            (url) => {
              (navigate ?? leaveFor)(url);
            },
            (failure: unknown) => {
              setProblem(connectSaid(failure));
              setBusy(false);
            },
          );
        }}
        onStopSender={(project, service) => {
          setBusy(true);
          setProblem(null);
          setDone(null);
          api.senderDisconnect(project.slug, service.connector).then(
            (result) => {
              setLoad({ state: "ready", data: result.page });
              setDone(result.says);
              setBusy(false);
            },
            (failure: unknown) => {
              setProblem(connectSaid(failure));
              setBusy(false);
            },
          );
        }}
        onRemove={(project, service) => {
          takeAway(
            api.removeConnection(project.slug, service.connector),
            `${service.display_name} is removed from ${project.name}. ${needsKey(service) ? "Its key was deleted; its" : "Its"} history is kept.${removeAtProvider(service)}`,
          );
        }}
      />
    </div>
  );
}
