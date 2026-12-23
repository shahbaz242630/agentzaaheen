// Turning API values into words. Money arrives as integer minor units and times as UTC;
// both are formatted only here, in the viewer's own locale and time zone.
import type { Freshness, Value } from "./api";

export function minorDigits(currency: string): number {
  return new Intl.NumberFormat("en", { style: "currency", currency }).resolvedOptions().maximumFractionDigits ?? 2;
}

export function formatValue(value: Value, locale?: string): string {
  switch (value.kind) {
    case "money": {
      // Whole amounts drop the cents ($1,240); others keep all of them ($58.50).
      const digits = minorDigits(value.currency);
      const whole = value.minor % 10 ** digits === 0;
      return new Intl.NumberFormat(locale, {
        style: "currency",
        currency: value.currency,
        minimumFractionDigits: whole ? 0 : digits,
        maximumFractionDigits: whole ? 0 : digits,
      }).format(value.minor / 10 ** digits);
    }
    case "count":
      return new Intl.NumberFormat(locale).format(value.value);
    case "percent":
      return `${(value.basis_points / 100).toFixed(2)}%`;
    case "unknown":
      return "unknown";
  }
}

const UNKNOWN_REASONS: Record<string, string> = {
  "source.not_connected": "Not connected yet",
  "freshness.stale": "Data is out of date",
  "freshness.alert": "Data is badly out of date",
  "freshness.never": "Never synced",
  "mrr.price_not_exact": "A price could not be worked out exactly, so no guess is shown",
  "revenue.tax_not_known": "The tax inside some payments is not known, so no guess is shown",
  "revenue.no_payments_yet": "No payments yet",
  "revenue.last_payment_not_known": "None of the newest payments succeeded, so the last one is not known",
  "revenue.disputes_not_known": "Disputes could not be read or have a status we do not know",
  "revenue.not_given": "The payment service does not give this number",
};

export function explainUnknown(reason: string): string {
  return UNKNOWN_REASONS[reason] ?? "Cannot be worked out right now";
}

export function ago(iso: string, now: Date = new Date()): string {
  const seconds = Math.max(0, Math.round((now.getTime() - new Date(iso).getTime()) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  return days === 1 ? "yesterday" : `${days} days ago`;
}

export function freshnessLabel(freshness: Freshness, lastSuccess: string | null, now?: Date): string {
  switch (freshness) {
    case "fresh":
      return lastSuccess === null ? "Up to date" : `Updated ${ago(lastSuccess, now)}`;
    case "stale":
      return "Out of date: numbers hidden";
    case "alert":
      return "Badly out of date: numbers hidden";
    case "never":
      return "Not connected yet";
  }
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// The one way a moment is written on the page: "9 Dec 2026, 21:22" (day, short month, year, 24-hour time),
// in the time zone given (the tenant's setting; the browser's own when none). Built from parts so every
// browser writes it the same; a zone the browser doesn't know falls back to the browser's own.
export function formatWhen(iso: string, timeZone?: string): string {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return iso;
  let parts: Intl.DateTimeFormatPart[];
  const options: Intl.DateTimeFormatOptions = {
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  };
  try {
    parts = new Intl.DateTimeFormat("en-GB", { ...options, timeZone }).formatToParts(at);
  } catch {
    parts = new Intl.DateTimeFormat("en-GB", options).formatToParts(at);
  }
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((p) => p.type === type)?.value ?? "";
  const month = MONTHS[Number(part("month")) - 1] ?? part("month");
  return `${String(Number(part("day")))} ${month} ${part("year")}, ${part("hour")}:${part("minute")}`;
}

// Money in US cents, for spend caps (ADR-039).
export function money(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`;
}

// A cap in words: "not set" means nothing may be spent.
export function capWords(cents: number | null): string {
  return cents === null ? "not set" : money(cents);
}

// Dollars typed by a person, as cents; empty means no cap (then nothing may be spent).
export function centsFrom(text: string): number | null | "bad" {
  const trimmed = text.trim().replace(/^\$/, "");
  if (trimmed === "") return null;
  if (!/^\d{1,7}(\.\d{1,2})?$/.test(trimmed)) return "bad";
  return Math.round(Number(trimmed) * 100);
}

// Connecting a service (F21): every `connect.*` code the server sends, in plain words that say what to do.
export const CONNECT_PROBLEM: Record<string, string> = {
  "connect.done": "Done.",
  "connect.accepted": "The key can read and cannot change anything, so it is connected.",
  "connect.not_available": "Connecting services needs the database: start the dashboard with --switches.",
  "connect.store_unavailable": "The database did not answer. Try again in a moment.",
  "connect.not_allowed": "Only the owner, signed in on this dashboard, can connect services.",
  "connect.rate_limited": "There were 5 tries in the last 10 minutes. Wait a few minutes, then try again.",
  "connect.unknown_connector": "That service cannot be connected from the dashboard.",
  "connect.not_for_project": "That service is not offered for this project.",
  "connect.no_vault":
    "Keys cannot be saved yet: the vault's master key or Windows Hello is not set up. Set up your passkey and the vault first.",
  "connect.bad_key": "That does not look like the right kind of key. Check the guide for the kind of key to make.",
  "connect.bad_settings": "A setting is missing or not in the expected form. Check each box above.",
  "connect.secret_in_settings":
    "A setting looks like a key or password. Put the key only in the key box: settings are not kept secret.",
  "connect.bad_expiry": "The key's end date must be in the future. Pick a later date, or leave it empty.",
  "connect.already_connected": "This service is already connected to this project. Use New key to replace its key.",
  "connect.not_connected": "This service is not connected to this project any more. Reload the page.",
  "connect.needs_passkey": "Confirm with Windows Hello to continue.",
  "connect.passkey_failed": "Windows Hello did not confirm this exact change, so nothing was saved. Try again.",
  "connect.key_refused": "The key was not proven read-only, so nothing was saved.",
  "connect.write_went_through":
    "The key was able to create something when we tested it, so it was not saved. Check the service for anything new, delete this key there, and make a read-only one.",
  "connect.key_can_write":
    "The key is allowed to change things, so it was not saved. Make a new key with only the read permissions listed.",
  "connect.read_refused":
    "The service refused the key when reading, so it was not saved. Check the key was copied whole and has the read permissions listed.",
  "connect.read_failed":
    "The read test did not work, so the key was not saved. Try again in a few minutes; the service may be down.",
  "connect.accepted_write_unverified":
    "The key can read. This service gives no way to prove a key cannot change things, so it was connected on your word that you made it with only the read permissions listed.",
  "connect.not_attested":
    "This service can't prove a key is read-only, and the box confirming you made it with only the read permissions listed was not ticked, so the key was not saved.",
  "connect.needs_attestation":
    "This service can't prove a key is read-only. Tick the box to confirm you made the key with only the read permissions listed.",
  "connect.nothing_to_import": "There are no keys left to import. Reload the page.",
  "connect.too_many_to_import": "There are more than 20 keys to import at once. Connect some of them one by one.",
  "connect.write_unexpected":
    "The service gave an answer we did not expect when we checked the key cannot change things, so it was not saved. Try again in a few minutes.",
  "connect.accepted_proven_and_attested":
    "The key can read and was refused on every change we could test; the rest is connected on your word that it has no Write permission anywhere.",
  "connect.keyless": "Connected. This service needs no key: it only asks the addresses you gave whether they answer.",
  "connect.no_key_to_replace":
    "This service has no key to replace. To watch other addresses, disconnect it, then connect it again with the new ones.",
  // The key already saved on this server (the Healthchecks read key Monitoring uses), chosen instead of pasting one.
  "connect.no_saved_key":
    "No key for this service is saved on this server. Save it first (Customize, Settings, Service keys), or paste a key here.",
  "connect.key_and_saved_key": "Choose one: paste a key, or use the key saved on this server, not both.",
  // Signing in with the customer's own OAuth app (ADR-045): a mailbox (Gmail at Google, Outlook at Microsoft). A
  // finished sign-in comes back with the server's own words for its provider; these cover the rest.
  "connect.oauth_started": "Sign in and allow read-only access. You come back here afterwards.",
  // A mailbox's sender beside its reader (ADR-SEC-002): replies leave only on a person's passkey for that email.
  "connect.sender_needs_reader": "Connect the mailbox for reading first: a sender is only added beside a working reader.",
  "connect.sender_already_connected": "Sending is already connected for this mailbox.",
  "connect.sender_not_connected": "Sending is not connected for this mailbox. Reload the page.",
  // The sender signs in with its own app (ADR-SEC-002 amendment c): one app for both widens and breaks both.
  "connect.sender_same_app":
    "Use a separate app for sending: one app for reading and sending breaks both. See the set-up guide.",
  "connect.oauth_bad_client":
    "That client ID, secret or directory does not look right. Copy them again from your OAuth app (Google Cloud: the client ID ends .apps.googleusercontent.com; Microsoft Entra: the Application (client) ID, a GUID, and a client secret's Value).",
  "connect.oauth_busy": "Too many sign-ins are waiting. Try again in a few minutes.",
  "connect.oauth_bad_state":
    "This sign-in is not one this page started, was already used, or took longer than 10 minutes, so nothing was saved. Start again from Connect.",
  "connect.oauth_declined": "Access was not given (the sign-in was cancelled or refused), so nothing was saved.",
  "connect.oauth_token_refused":
    "The sign-in could not be finished, so nothing was saved. Check the client secret and that the redirect address in your OAuth app matches the one shown, then start again.",
  "connect.oauth_scopes_extra":
    "More access than read-only was given (another scope or permission was allowed), so nothing was saved. Allow only the read-only access the guide lists, then connect again.",
  "connect.oauth_scopes_missing":
    "Read access to the mailbox was not given, so nothing was saved. Connect again and allow reading your email.",
  "connect.oauth_no_refresh_token":
    "No lasting access was given, so nothing was saved. Remove the app's access in your account, then connect again.",
  "connect.oauth_read_failed":
    "The mailbox could not be read with this access, so nothing was saved and the access was given up.",
};

// The refusals where the server's own reason (never the key) says more than our general words.
const CONNECT_WITH_WHY = new Set(["connect.bad_key", "connect.bad_settings", "connect.secret_in_settings"]);

// Why a connect did not go through, in plain words; null when the code is not a `connect.*` one.
export function connectProblem(code: string | null, why: string | null = null): string | null {
  if (code?.startsWith("connect.") !== true) return null;
  if (why !== null && CONNECT_WITH_WHY.has(code)) return why;
  return CONNECT_PROBLEM[code] ?? "That did not work. Try again in a moment.";
}

// A connection whose key could not be proven read-only (the vendor gives no way): said on the grid and the result.
export const WRITE_UNVERIFIED_NOTE = "Read-only confirmed by you (this service can't be tested)";
export function writeUnverified(vendor: string, reason: string | null): string {
  return `Write could not be verified by ${vendor}${reason !== null ? ` (${reason.replace(/\.$/, "")})` : ""}.`;
}
