import { Fingerprint, SquareX } from "lucide-react";
import { useId, useState } from "react";

import { ApiError, api, type EmailSettings, type TriageLists } from "../api";
import { notDone } from "../outerSignIn";
import { PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { BTN, BTN_PRIMARY, FIELD, LABEL } from "./ui/AgentsKit";
import { Panel } from "./ui/Panel";

// A project's email triage lists (ADR-045 E3): who counts as a VIP, which kinds of email are routine, and which
// languages the project answers. Together they decide each email's class on the ladder (L0 no reply to L4
// severe). Members read them; owners and admins change them. A change that gives some emails less care (a
// routine kind or a language added, a VIP removed) asks for Windows Hello, signing exactly the new lists.
// The lists load only when asked for: VIP senders are people's addresses.

export const MAX_VIPS = 200;
export const MAX_LANGUAGES = 20;
const ADDRESS = /^[^@\s<>,]{1,64}@[^@\s<>,]{1,255}$/;
const LANGUAGE = /^[a-z]{2}$/;

// The words for each category the model may call routine (the server sends which ones may be chosen).
const ROUTINE_WORDS: Record<string, string> = {
  how_to: "How-to questions",
  account: "Account and sign-in help",
  billing: "Billing questions (money words still make an email severe)",
  bug: "Bug reports",
  feedback: "Feedback and ideas",
  thanks: "Thank-you notes",
  sales: "Sales questions",
  other: "Anything else the model is sure about",
};

const REASON: Record<string, string> = {
  "email_settings.read_only": "Email settings need the database. Start the dashboard with --switches.",
  "email_settings.store_unavailable": "The database did not answer. Is it running?",
  "email_settings.not_allowed": "Only owners and admins can change these.",
  "email_settings.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "email_settings.changed_meanwhile": "Someone else changed these just now. Look again and redo your change.",
  "email_settings.bad_address": "One of the VIP senders is not an email address.",
  "email_settings.too_many_vips": `At most ${String(MAX_VIPS)} VIP senders.`,
  "email_settings.bad_category": "That kind of email cannot be routine.",
  "email_settings.bad_language": "A language is a two-letter code, like en or ar.",
  "email_settings.no_language": "Keep at least one language.",
  "email_settings.too_many_languages": `At most ${String(MAX_LANGUAGES)} languages.`,
};
const PROBLEM: Record<PasskeyProblem["reason"], string> = {
  unsupported: "This browser can't use Windows Hello here. Use Edge or Chrome.",
  wrong_address: "Open the dashboard at http://localhost to use Windows Hello.",
  cancelled: "Windows Hello was closed, so nothing changed.",
};

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code);
}

// The words in a box, one per line or separated by commas or spaces, lowercased, each once.
export function parseList(text: string): string[] {
  const seen = new Set<string>();
  for (const word of text.split(/[\s,;]+/)) {
    const clean = word.trim().toLowerCase();
    if (clean !== "") seen.add(clean);
  }
  return [...seen];
}

// What is wrong with the lists before they are sent, or null. The server checks the same again.
export function listsProblem(lists: TriageLists): string | null {
  if (lists.vip_senders.length > MAX_VIPS) return REASON["email_settings.too_many_vips"] ?? null;
  const bad = lists.vip_senders.find((address) => address.length > 320 || !ADDRESS.test(address));
  if (bad !== undefined) return `"${bad}" is not an email address.`;
  if (lists.languages.length === 0) return REASON["email_settings.no_language"] ?? null;
  if (lists.languages.length > MAX_LANGUAGES) return REASON["email_settings.too_many_languages"] ?? null;
  const code = lists.languages.find((language) => !LANGUAGE.test(language));
  if (code !== undefined) return `"${code}" is not a two-letter language code (like en or ar).`;
  return null;
}

interface Props {
  slug: string;
  name: string;
}

export function EmailSettingsPanel({ slug, name }: Props) {
  const [page, setPage] = useState<EmailSettings | null>(null);
  const [open, setOpen] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function show() {
    setOpen(true);
    setBusy(true);
    setProblem(null);
    try {
      setPage(await api.emailSettings(slug));
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  async function save(lists: TriageLists) {
    setProblem(null);
    setNote(null);
    const wrong = listsProblem(lists);
    if (wrong !== null) {
      setProblem(wrong);
      return;
    }
    setBusy(true);
    try {
      setPage(
        await withPasskeyIfNeeded(
          () => api.saveEmailSettings(slug, lists),
          () => api.emailSettingsOptions(slug, lists),
          (credential) => api.saveEmailSettings(slug, lists, credential),
        ),
      );
      setNote("Saved. New emails are sorted with these from the next check.");
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Email triage" meta="How much care each email gets" bodyClassName="">
      <div className="flex flex-col gap-3 px-4 py-3">
        <p className="text-[13px] text-body">
          Who counts as a VIP, which kinds of customer email are routine, and which languages {name} answers. These
          decide each email's class, from L0 (no reply needed) to L4 (severe: you are told at once). Nothing here sends
          an email.
        </p>
        {!open && (
          <div>
            <button type="button" className={BTN} disabled={busy} onClick={() => void show()}>
              Show email triage settings
            </button>
          </div>
        )}
        {problem !== null && (
          <p role="alert" className="flex gap-2 rounded-md border border-alert-line bg-alert-soft px-3 py-2 text-[13px] text-ink">
            <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
            {problem}
          </p>
        )}
        {note !== null && (
          <p role="status" className="rounded-md border border-line bg-raised px-3 py-2 text-[13px] text-ink">
            {note}
          </p>
        )}
        {open && page === null && problem === null && <p className="text-[13px] text-muted">Loading email triage settings…</p>}
        {page !== null && !page.may_read && (
          <p className="text-[13px] text-muted">Only members, admins and owners can see these settings.</p>
        )}
        {page?.may_read === true && (
          <SettingsForm key={JSON.stringify([page.vip_senders, page.routine_categories, page.languages])} page={page} busy={busy} onSave={(lists) => void save(lists)} />
        )}
      </div>
    </Panel>
  );
}

interface FormProps {
  page: EmailSettings;
  busy: boolean;
  onSave: (lists: TriageLists) => void;
}

function SettingsForm({ page, busy, onSave }: FormProps) {
  const [vips, setVips] = useState(page.vip_senders.join("\n"));
  const [routine, setRoutine] = useState<Set<string>>(new Set(page.routine_categories));
  const [languages, setLanguages] = useState(page.languages.join(", "));
  const ids = useId();
  const locked = !page.may_change || busy;
  const vipCount = parseList(vips).length;

  function toggle(category: string) {
    setRoutine((now) => {
      const next = new Set(now);
      if (next.has(category)) next.delete(category);
      else next.add(category);
      return next;
    });
  }

  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        onSave({
          vip_senders: parseList(vips),
          routine_categories: page.routine_choices.filter((c) => routine.has(c)),
          languages: parseList(languages),
        });
      }}
    >
      {!page.may_change && <p className="text-[13px] text-muted">Only owners and admins can change these.</p>}

      <div className="flex flex-col gap-1.5">
        <label htmlFor={`${ids}-vips`} className="text-[13px] font-medium text-ink">
          VIP senders
        </label>
        <p id={`${ids}-vips-help`} className={LABEL}>
          Emails from these addresses are always high priority (L3), and only when the sender is proven (their email
          passed DMARC), so a fake copy of the address is not a VIP. One address per line, at most {MAX_VIPS}.
        </p>
        <textarea
          id={`${ids}-vips`}
          aria-describedby={`${ids}-vips-help`}
          className={`${FIELD} min-h-24 font-mono`}
          value={vips}
          disabled={locked}
          spellCheck={false}
          onChange={(event) => {
            setVips(event.target.value);
          }}
        />
        <p className="text-xs text-muted">
          {vipCount} of {MAX_VIPS}
        </p>
      </div>

      <fieldset className="flex flex-col gap-1.5">
        <legend className="text-[13px] font-medium text-ink">Routine kinds of email</legend>
        <p className={LABEL}>
          The local model may mark an email of a ticked kind as routine (L1): the lowest care a real question gets.
          Leave all unticked and nothing is routine. Money, legal, complaints, security and the other severe kinds are
          never routine, whatever is ticked. Ticking a kind gives those emails less care, so it asks for Windows Hello.
        </p>
        <div className="grid gap-1.5 sm:grid-cols-2">
          {page.routine_choices.map((category) => (
            <label key={category} className="flex items-start gap-2 text-[13px] text-body">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={routine.has(category)}
                disabled={locked}
                onChange={() => {
                  toggle(category);
                }}
              />
              {ROUTINE_WORDS[category] ?? category}
            </label>
          ))}
        </div>
      </fieldset>

      <div className="flex flex-col gap-1.5">
        <label htmlFor={`${ids}-languages`} className="text-[13px] font-medium text-ink">
          Languages handled
        </label>
        <p id={`${ids}-languages-help`} className={LABEL}>
          Two-letter codes (ISO 639-1), separated by commas: en is English, ar Arabic, fr French. An email in a language
          not on the list is high priority (L3). Today the check can only tell English from not English, so with English
          and another language on the list it makes no guess. Adding a language asks for Windows Hello.
        </p>
        <input
          id={`${ids}-languages`}
          aria-describedby={`${ids}-languages-help`}
          className={`${FIELD} font-mono`}
          value={languages}
          disabled={locked}
          spellCheck={false}
          onChange={(event) => {
            setLanguages(event.target.value);
          }}
        />
      </div>

      {page.may_change && (
        <div className="flex flex-wrap items-center gap-3">
          <button type="submit" className={BTN_PRIMARY} disabled={busy}>
            <Fingerprint className="size-4" aria-hidden="true" />
            Save
          </button>
          <p className="text-xs text-muted">
            Adding a VIP, or removing a routine kind or a language, saves at once. Anything that gives emails less care
            asks for Windows Hello.
          </p>
        </div>
      )}
      {page.changed_at !== null && <p className="text-xs text-muted">Last changed {new Date(page.changed_at).toLocaleString()}.</p>}
    </form>
  );
}
