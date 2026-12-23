// The words, checks and small facts the Connectors and Project connections tabs share (F21): how a connection
// stands, what a pasted key or OAuth client must look like, and the sender's words. No markup here.
import {
  CircleCheck,
  CircleMinus,
  Plug,
  ShieldAlert,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react";

import {
  ApiError,
  api,
  type ConnectGuide,
  type ConnectInput,
  type ConnectResult,
  type Level,
  type Use,
  type ConnectService,
  type ConnectSetting,
  type ConnectionStatus,
  type OAuthReturn,
} from "../api";
import { connectProblem } from "../format";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { reason } from "./RegistrySwitch";
import type { ChipTone } from "./ui/controlStyles";

export const MIN_KEY = 8;
export const MAX_KEY = 512;
export const SOON_DAYS = 14;
export const DAY_MS = 86_400_000;
// A service can be connected (again) when it has no key in use.
export const OPEN: ReadonlySet<ConnectionStatus> = new Set(["not_connected", "disconnected"]);
export const WORKING: ReadonlySet<ConnectionStatus> = new Set(["live", "failing", "refused_now_writes"]);

export const STATUS: Record<ConnectionStatus, { tone: ChipTone; icon: LucideIcon; word: string }> = {
  live: { tone: "ok", icon: CircleCheck, word: "Live" },
  failing: { tone: "warn", icon: TriangleAlert, word: "Failing" },
  refused_now_writes: { tone: "alert", icon: ShieldAlert, word: "Stopped: key can now write" },
  disconnected: { tone: "plain", icon: CircleMinus, word: "Disconnected" },
  not_connected: { tone: "plain", icon: Plug, word: "Not connected" },
};

const GOOGLE_CLIENT_ID = /^[0-9]{1,30}-[a-z0-9]{8,64}\.apps\.googleusercontent\.com$/;
const MICROSOFT_CLIENT_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
// A Microsoft app's directory, as the server checks it: a fixed word, a directory GUID, or a domain.
const DIRECTORY_WORDS = new Set(["common", "organizations", "consumers"]);
const DIRECTORY_DOMAIN = /^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;
const MIN_SECRET = 10;
export const MAX_SECRET = 200;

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

export type Intent = "connect" | "rotate";
export interface Start {
  intent: Intent;
  slug: string | null;
  connector: string | null;
  // Settings already known (the repository picked in Add a project), filled in for the person to see.
  settings?: Record<string, string> | undefined;
}

export type Load<T> = { state: "loading" } | { state: "ready"; data: T } | { state: "failed"; why: string };

// Connect one service to one project: the server asks for Windows Hello, which signs exactly this change.
export function connectWithPasskey(slug: string, connector: string, input: ConnectInput): Promise<ConnectResult> {
  return withPasskeyIfNeeded(
    () => api.connect(slug, connector, input),
    () => api.connectOptions(slug, connector, input),
    (credential) => api.connect(slug, connector, input, credential),
  );
}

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

export function listValues(text: string): string[] {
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

export function settingValues(guide: ConnectGuide, texts: Record<string, string>): Record<string, string | string[]> {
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

export function day(iso: string): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(new Date(iso));
}

export function daysLeft(iso: string, now: Date = new Date()): number {
  return Math.ceil((new Date(iso).getTime() - now.getTime()) / DAY_MS);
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
export function senderWords(sender: string, checkCode: string | null | undefined): string {
  if (sender !== "live" && checkCode === SENDER_OWN_APP) return SENDER_OWN_APP_WORDS;
  return SENDER_WORDS[sender] ?? sender;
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

// The sender's set-up recipe, short (one line on the page) and in steps (behind "How to add a sender").
export function senderRecipe(provider: string | null | undefined): { short: string; steps: string[] } {
  if (provider === "microsoft") {
    return {
      short: "To send replies, add a second app of your own, made only for sending.",
      steps: [
        "In Microsoft Entra, register a second app (not the reader's).",
        "Give it only the delegated permissions Mail.Send, User.Read and offline_access (plus Mail.Send.Shared for shared mailboxes). An admin may need to grant them.",
        "Add it here with Add sender, then sign in with this same mailbox.",
      ],
    };
  }
  return {
    short: "To send replies, add a second OAuth client of your own, made only for sending.",
    steps: [
      "In Google Cloud, add the scope gmail.send to your OAuth consent screen's data access.",
      "Create a second OAuth client ID (not the reader's).",
      "Add it here with Add sender, then sign in with this same mailbox.",
    ],
  };
}

export const KEY_WARN_DAYS = 30;
export const KEY_ALERT_DAYS = 7;

// How near a key's end is, in words and a tone that never stands alone: amber at 30 days or fewer, red at 7.
export function keyEnding(iso: string, now: Date = new Date()): { words: string; tone: "ok" | "warn" | "alert" } {
  const left = daysLeft(iso, now);
  if (left <= 0) return { words: `Key ended ${day(iso)}`, tone: "alert" };
  const words = `Key ends in ${String(left)} day${left === 1 ? "" : "s"}`;
  if (left <= KEY_ALERT_DAYS) return { words, tone: "alert" };
  if (left <= KEY_WARN_DAYS) return { words, tone: "warn" };
  return { words: `Key ends ${day(iso)}`, tone: "ok" };
}

// A connection's card status in a few words: Live, Key ends in N days, Problem, Stopped or Disconnected.
export function cardStatus(
  service: ConnectService,
  now: Date = new Date(),
): { words: string; tone: "ok" | "warn" | "alert" | "plain" } {
  switch (service.status) {
    case "live": {
      if (service.mailbox?.needs_reconnecting === true) return { words: "Problem: needs reconnecting", tone: "alert" };
      if (service.key_expires_at !== null) {
        const ending = keyEnding(service.key_expires_at, now);
        if (ending.tone !== "ok") return { words: ending.words, tone: ending.tone };
      }
      return { words: "Live", tone: "ok" };
    }
    case "failing":
      return service.mailbox?.needs_reconnecting === true
        ? { words: "Problem: needs reconnecting", tone: "alert" }
        : { words: "Problem: last reads failed", tone: "alert" };
    case "refused_now_writes":
      return { words: "Stopped: key can now write", tone: "alert" };
    case "disconnected":
      return { words: "Disconnected", tone: "plain" };
    case "not_connected":
      return { words: "Not connected", tone: "plain" };
  }
}

// The projects that use a connector, from every source the page has: the registry's own uses (cards, agents)
// and each project's connections, mailboxes included. Never from a project's name: any workspace counts.
export function projectsUsing(
  connector: string,
  registryUses: readonly { project_id: string }[],
  projects: readonly { slug: string; services: readonly ConnectService[] }[],
): string[] {
  const found = new Set(registryUses.map((use) => use.project_id));
  for (const project of projects) {
    if (project.services.some((service) => service.connector === connector && inUse(service))) found.add(project.slug);
  }
  return [...found];
}

// How a registry use stands (a project card or an agent reads the connector), in words and a tone.
export const USE_WORDS: Record<Use, { words: string; tone: "ok" | "warn" | "alert" }> = {
  live: { words: "Live", tone: "ok" },
  failed: { words: "Problem: read failed", tone: "alert" },
  needs_key: { words: "Needs a key", tone: "warn" },
};

// What a connector may do, in plain words.
export const LEVEL_WORDS: Record<Level, string> = {
  read: "Read-only",
  draft: "Writes drafts, each needs approval",
  act: "Can act, each action needs approval",
  forbidden: "Blocked",
};
