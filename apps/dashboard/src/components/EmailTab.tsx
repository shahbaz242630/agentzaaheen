import {
  Check,
  CheckCheck,
  ExternalLink,
  Inbox,
  Lightbulb,
  Mail,
  PenLine,
  Plus,
  RotateCcw,
  Settings2,
  SquareX,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useId, useMemo, useState } from "react";

import {
  type AllWaiting,
  ApiError,
  api,
  type BoardMessage,
  type DaysWithData,
  type EmailMark,
  type MailboxView,
  type Marked,
  type NeedsYou,
  type NeedsYouRow,
  type Recent,
  type SharedConnection,
  type SharedMailbox,
  type SharedMailboxes,
} from "../api";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, markAllWithPasskey, withPasskeyIfNeeded } from "../passkey";
import { DayPicker } from "./DayPicker";
import { EmailRetriagePanel } from "./EmailRetriagePanel";
import { EmailSettingsPanel } from "./EmailSettingsPanel";
import { lessonProblem } from "./Lessons";
import { DraftsInProposals } from "./ProposalsTab";
import { Panel } from "./ui/Panel";
import { BUTTON, BUTTON_PRIMARY, FIELD, LINK_BUTTON } from "./ui/controlStyles";

// The Email tab (agreed 12 Dec), top to bottom: the mailbox strip, "Needs you" (severe first, repeats grouped, each
// with why it was flagged in plain words, Open in Gmail/Outlook, Dealt with, Not important), the daily email report
// with a date picker (moved here from Messages), the one line to the reply drafts in Proposals, and the settings
// folded behind one button. Senders, subjects and the reports' waiting emails are a customer's words: plain text only.
//
// A mark can be taken back (13 Dec): Undo right after the click takes back only what that click marked (never the
// group's marks of other days); Unmark later in the folded "Marked" list takes back the group's marks on the emails
// that list shows. Either way they wait for a person again (their class never changed).
//
// Shared mailboxes (ADR-SEC-020, 14 Dec): an Outlook connection made with "Also read shared mailboxes" can read the
// shared mailboxes the owner lists here (owner only, Windows Hello for each add or remove). The strip shows each one's
// last check or what went wrong. Replies go from that shared mailbox only when the owner added the sender with "Also
// reply from shared mailboxes" (ADR-SEC-002 amendment b); otherwise an email from one says to reply from Outlook.
//
// Write a reply (ADR-SEC-002 amendment d, 19 Dec): an owner or admin writes a reply to an email themselves. Offered
// only when the server says the person may (``may_write``) and a reply to that email could be sent now
// (``reply_ready``: its mailbox has a live sender; a shared mailbox's email, one that replies from shared mailboxes).
// The words only go to the server: who it goes to, the thread and the mailbox it goes from are the stored email's.
// It is saved as a draft under Email reply drafts and sent only with Approve and send (Windows Hello, every rule
// checked again). Since 19 Dec it is offered on every stored email, not only the waiting ones: on the "Marked" list
// and on "Recent emails" (folded: every email of the last days, one row each, the newest first).
//
// Mark all as Not important (19 Dec): when hundreds of old emails wait, an owner or admin clears them in one press. The
// confirm step says how many (from the list's window, older, severe), Windows Hello signs exactly that press, and
// Undo puts the whole press back. Only emails that waited when the list was read are marked, old ones too.
//
// Left out for now: "treat this sender as routine" (the triage lists have VIP senders and routine *kinds*, but no
// routine-sender list to add a sender to).

type Load<T> = { state: "loading" } | { state: "ready"; data: T } | { state: "failed"; why: string };

const REASON: Record<string, string> = {
  "email_marks.read_only": "This needs the database. Start the dashboard with --switches.",
  "email_marks.store_unavailable": "The database did not answer. Is it running?",
  "email_marks.not_allowed": "Only the project's owners and admins can mark emails.",
  "email_marks.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "email_marks.needs_passkey": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "email_marks.bad_time": "The list changed while you looked. It was read again: please try again.",
  "email_marks.bulk_not_important_only": "Only Not important can be given to all emails at once.",
  "passkey.no_passkey": "There is no passkey here to confirm with. Set up your passkey first.",
  "email_shared.not_allowed": "Only the owner can change the shared mailboxes.",
  "email_shared.read_only": "This needs the database and a connected mailbox.",
  "email_shared.store_unavailable": "The database did not answer. Is it running?",
  "email_draft.read_only": "This needs the database. Start the dashboard with --switches.",
  "email_draft.store_unavailable": "The database did not answer. Is it running?",
  "email_draft.not_allowed": "Only the project's owners and admins can write a reply here.",
  "email_draft.no_sender": "Add a sender on the Connectors tab first: replies leave only from a mailbox with a sender.",
  "email_draft.shared_no_sender":
    "Replies from this shared mailbox are not set up: the owner adds the sender with 'Also reply from shared mailboxes' on the Connectors tab.",
  "email_draft.email_gone": "That email is no longer stored here.",
  "email_draft.already_decided": "That same reply is already saved as a draft.",
  "email.link_not_allowed": "Links and web addresses are not allowed in a reply. Take them out and try again.",
  "email.not_plain_text": "A reply is plain text only: no markup.",
  "email.empty_draft": "A reply needs some words.",
  "email.draft_too_long": "A reply is at most 8,000 characters.",
};
const MAX_REPLY = 8000;

function said(failure: unknown, otherwise: string): string {
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code, otherwise);
}

// A number with its thousands marked: "5,000".
function many(n: number): string {
  return n.toLocaleString("en-US");
}

function count(n: number, one: string, more = `${one}s`): string {
  return `${many(n)} ${n === 1 ? one : more}`;
}

// A moment in the viewer's own time: "12 Dec, 09:05".
function when(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

// The viewer's own date of a moment, as an ISO day ("2026-12-12").
// The mailboxes the list's links open in, each once: the hint names them, so a person signs in to the right one.
function opensIn(rows: readonly NeedsYouRow[]): string[] {
  return [...new Set(rows.flatMap((r) => (r.open_url !== null && r.mailbox !== null ? [r.mailbox] : [])))];
}

export function localDay(iso: string | Date): string {
  const at = typeof iso === "string" ? new Date(iso) : iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${String(at.getFullYear())}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`;
}

interface Props {
  slug: string;
  name: string;
  drafts: number | null;
  onOpenProposals: () => void;
  // How often the shared mailboxes are read again while some are listed, so each "last checked" moves on its
  // own (tests make it short).
  sharedPollMs?: number;
}

// The reader checks every few minutes: once a minute keeps each shared mailbox's "last checked" up to date.
const SHARED_POLL_MS = 60_000;

export function EmailTab({ slug, name, drafts, onOpenProposals, sharedPollMs = SHARED_POLL_MS }: Props) {
  const [needs, setNeeds] = useState<Load<NeedsYou>>({ state: "loading" });
  const [settings, setSettings] = useState(false);
  const [changes, setChanges] = useState(0); // each mark or unmark: the "Marked" list reads again
  const [shared, setShared] = useState<SharedMailboxes | null>(null);

  useEffect(() => {
    let live = true;
    api.emailsShared(slug).then(
      (data) => {
        if (live) setShared(data);
      },
      () => {
        if (live) setShared(null); // no section: nothing to show (no database, or no Outlook connection)
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  // While shared mailboxes are listed, read them again on a timer (a failed look keeps what is shown).
  const listed = (shared?.connections ?? []).some((c) => c.mailboxes.length > 0);
  useEffect(() => {
    if (!listed) return;
    let live = true;
    const timer = window.setInterval(() => {
      api.emailsShared(slug).then(
        (data) => {
          if (live) setShared(data);
        },
        () => undefined,
      );
    }, sharedPollMs);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [listed, slug, sharedPollMs]);

  useEffect(() => {
    let live = true;
    api.emailsNeedsYou(slug).then(
      (data) => {
        if (live) setNeeds({ state: "ready", data });
      },
      (failure: unknown) => {
        if (live) setNeeds({ state: "failed", why: said(failure, "The emails waiting for you could not be read.") });
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  return (
    <div className="grid gap-3">
      <MailboxStrip slug={slug} needs={needs.state === "ready" ? needs.data : null} shared={shared} />
      {shared !== null && shared.may_read && shared.connections.length > 0 && (
        <SharedMailboxesPanel slug={slug} page={shared} onPage={setShared} />
      )}
      <NeedsYouList
        slug={slug}
        load={needs}
        onOpenDrafts={onOpenProposals}
        onPage={(data) => {
          setNeeds({ state: "ready", data });
          setChanges((n) => n + 1);
        }}
      />
      {needs.state === "ready" && needs.data.may_mark && (
        <MarkedList
          slug={slug}
          changes={changes}
          onOpenDrafts={onOpenProposals}
          onPage={(data) => {
            setNeeds({ state: "ready", data });
            setChanges((n) => n + 1);
          }}
        />
      )}
      {needs.state === "ready" && needs.data.may_read && (
        <RecentEmails slug={slug} changes={changes} onOpenDrafts={onOpenProposals} />
      )}
      <EmailReport slug={slug} />
      <DraftsInProposals drafts={drafts} onOpen={onOpenProposals} />
      <div>
        <button
          type="button"
          className={BUTTON}
          aria-expanded={settings}
          onClick={() => {
            setSettings((open) => !open);
          }}
        >
          <Settings2 className="size-4" aria-hidden="true" />
          {settings ? "Hide email settings" : "Email settings"}
        </button>
        <span className="ml-3 text-[13px] text-muted">VIP senders, routine kinds of email, languages.</span>
      </div>
      {settings && (
        <div className="grid gap-3">
          <EmailSettingsPanel key={`email-settings-${slug}`} slug={slug} name={name} />
          <EmailRetriagePanel key={`email-retriage-${slug}`} slug={slug} name={name} onlyWhenNeeded />
        </div>
      )}
    </div>
  );
}

// A shared mailbox's state in a few words: what went wrong, or when it was last checked.
function sharedState(box: SharedMailbox): string {
  if (box.problem !== null) return box.problem;
  return box.last_checked_at === null ? "not checked yet" : `last checked ${when(box.last_checked_at)}`;
}

// 1. The mailbox strip: each connected mailbox's address and last check (and each shared one's), then today's numbers.
function MailboxStrip({ slug, needs, shared }: { slug: string; needs: NeedsYou | null; shared: SharedMailboxes | null }) {
  const [boxes, setBoxes] = useState<MailboxView[] | null>(null);
  useEffect(() => {
    let live = true;
    api.connections().then(
      (page) => {
        const mine = page.projects.find((p) => p.slug === slug);
        const found = (mine?.services ?? []).flatMap((s) => (s.mailbox == null ? [] : [s.mailbox]));
        if (live) setBoxes(found);
      },
      () => {
        if (live) setBoxes([]);
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  const newToday = (boxes ?? []).reduce((sum, b) => sum + b.read_today, 0);
  return (
    <section aria-label="Mailbox" className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-lg border border-line bg-panel px-4 py-3 text-[13px] shadow-panel">
      <Mail className="size-4 shrink-0 text-brand" strokeWidth={1.8} aria-hidden="true" />
      {boxes === null ? (
        <span className="text-muted">Reading the mailbox…</span>
      ) : boxes.length === 0 ? (
        <span className="text-muted">
          No mailbox is connected to this project: these are the emails it kept. Connect one on the Customize page to
          read new mail.
        </span>
      ) : (
        boxes.map((b, n) => (
          <span key={`${b.address ?? "mailbox"}-${String(n)}`} className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-medium text-ink">{b.address ?? "Mailbox"}</span>
            <span className="text-muted">
              {b.needs_reconnecting
                ? "needs reconnecting"
                : b.last_poll_at === null
                  ? "not checked yet"
                  : `last checked ${when(b.last_poll_at)}`}
            </span>
          </span>
        ))
      )}
      {(shared?.connections ?? []).flatMap((c) =>
        c.mailboxes.map((box) => (
          <span key={`shared-${c.connector}-${box.address}`} className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-medium text-ink">{box.address}</span>
            <span className={box.problem === null ? "text-muted" : "text-alert"}>shared · {sharedState(box)}</span>
          </span>
        )),
      )}
      <span className="ml-auto flex flex-wrap gap-x-4 text-body">
        {boxes !== null && boxes.length > 0 && <span>{count(newToday, "new email")} today</span>}
        {needs !== null && (
          <>
            <span>{needs.waiting_today} need you</span>
            <span className={needs.severe_today > 0 ? "font-medium text-alert" : undefined}>{needs.severe_today} severe</span>
          </>
        )}
      </span>
    </section>
  );
}

// 2. "Needs you": severe first, then high priority; repeats are one row.
function NeedsYouList({
  slug,
  load,
  onPage,
  onOpenDrafts,
}: {
  slug: string;
  load: Load<NeedsYou>;
  onPage: (page: NeedsYou) => void;
  onOpenDrafts: () => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [writing, setWriting] = useState<string | null>(null); // the email whose reply box is open
  const [saved, setSaved] = useState(false); // the last reply written was saved as a draft
  // What the last press did; ``undo`` is the click a press on Undo takes back: its email (none for Mark all) and its
  // moment.
  const [note, setNote] = useState<{ text: string; undo: Click | null } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false); // Mark all's confirm step is open
  const [notThis, setNotThis] = useState<ReadonlySet<string>>(new Set()); // rows whose suggestion was waved off

  // "Not this one" (ADR-050): the lesson's suggestion is wrong for this email. The lesson counts it against itself;
  // the email stays on the list and the hint goes away for it.
  async function dismiss(id: string, lessonId: string) {
    if (busy !== null) return;
    setBusy(id);
    setNote(null);
    setProblem(null);
    try {
      await api.dismissLesson(slug, lessonId, id);
      setNotThis((was) => new Set(was).add(id));
      setNote({ text: "Thanks. The hint is gone for that email, and your agents learn from it.", undo: null });
    } catch (failure) {
      setProblem(lessonProblem(failure, "That could not be saved. Please try again."));
    } finally {
      setBusy(null);
    }
  }

  // ``lessonId``: the mark follows a lesson's suggestion ("Mark it"), so the lesson learns it helped.
  async function mark(id: string, how: EmailMark, lessonId?: string) {
    if (busy !== null) return;
    setBusy(id);
    setNote(null);
    setProblem(null);
    try {
      const page = await api.markEmail(slug, id, how, lessonId);
      onPage(page);
      setNote(
        page.marked === 0 || page.marked_at === null
          ? { text: "That email was already off the list.", undo: null }
          : {
              text: `${count(page.marked, "email")} marked ${how === "dealt_with" ? "dealt with" : "not important"}: off this list and Home's Action required.`,
              undo: { id, at: page.marked_at },
            },
      );
    } catch (failure) {
      setProblem(said(failure, "That email could not be marked. Please try again."));
    } finally {
      setBusy(null);
    }
  }

  async function markAll(waiting: AllWaiting) {
    if (busy !== null) return;
    setBusy(ALL);
    setNote(null);
    setProblem(null);
    setSaved(false);
    try {
      const done = await markAllWithPasskey(slug, waiting.as_of);
      onPage(done.page);
      setConfirming(false);
      setNote(
        done.marked === 0 || done.marked_at === null
          ? { text: "Nothing was waiting any more.", undo: null }
          : {
              text: `${count(done.marked, "email")} marked not important: off this list and Home's Action required.${
                done.remaining > 0 ? ` ${count(done.remaining, "more email")} still ${done.remaining === 1 ? "waits" : "wait"}: press Mark all again for the rest.` : ""
              }`,
              undo: { id: null, at: done.marked_at },
            },
      );
    } catch (failure) {
      setProblem(
        failure instanceof PasskeyProblem
          ? PASSKEY_PROBLEM[failure.reason]
          : said(failure, "The emails could not be marked. Please try again."),
      );
    } finally {
      setBusy(null);
    }
  }

  async function undo({ id, at }: Click) {
    if (busy !== null) return;
    setBusy(id ?? ALL);
    setProblem(null);
    try {
      const page = id === null ? await api.undoMarkAll(slug, at) : await api.unmarkEmail(slug, id, at);
      onPage(page);
      setNote({ text: backOnTheList(page.unmarked), undo: null });
    } catch (failure) {
      setProblem(said(failure, "That mark could not be undone. Please try again."));
    } finally {
      setBusy(null);
    }
  }

  async function write(id: string, body: string) {
    if (busy !== null) return;
    setBusy(id);
    setNote(null);
    setProblem(null);
    setSaved(false);
    try {
      await api.writeEmailReply(slug, id, body);
      setWriting(null);
      setSaved(true);
    } catch (failure) {
      setProblem(said(failure, "That reply could not be saved. Please try again."));
    } finally {
      setBusy(null);
    }
  }

  const page = load.state === "ready" ? load.data : null;
  return (
    <Panel title="Needs you" meta={page === null ? undefined : `Last ${String(page.window_days)} days · ${String(page.total)}`} bodyClassName="">
      {load.state === "loading" && <p className="px-4 py-3 text-[13px] text-muted">Loading…</p>}
      {load.state === "failed" && (
        <p role="alert" className="px-4 py-3 text-[13px] text-alert">
          {load.why}
        </p>
      )}
      {page !== null && !page.may_read && (
        <p className="px-4 py-3 text-[13px] text-muted">
          Only the project's owners and admins see which emails wait. {count(page.waiting_today, "email")} from today
          {page.waiting_today === 1 ? " waits" : " wait"} for a person.
        </p>
      )}
      {(note !== null || problem !== null) && (
        <p role={problem === null ? "status" : "alert"} className="mx-4 mt-3 flex items-center gap-2 rounded-md border border-line bg-raised px-3 py-2 text-[13px] text-ink">
          {problem !== null && <SquareX className="size-4 shrink-0 text-alert" aria-hidden="true" />}
          {problem ?? note?.text}
          {problem === null && note?.undo != null && (
            <button
              type="button"
              className={`ml-auto shrink-0 ${LINK_BUTTON}`}
              disabled={busy !== null}
              onClick={() => {
                const click = note.undo;
                if (click !== null) void undo(click);
              }}
            >
              <RotateCcw className="mr-1 inline size-3.5" aria-hidden="true" />
              Undo
            </button>
          )}
        </p>
      )}
      {saved && problem === null && (
        <p role="status" className="mx-4 mt-3 flex flex-wrap items-center gap-2 rounded-md border border-line bg-raised px-3 py-2 text-[13px] text-ink">
          Saved as a draft. It is sent only when you approve it with Windows Hello under Email reply drafts.
          <button type="button" className={`ml-auto shrink-0 ${LINK_BUTTON}`} onClick={onOpenDrafts}>
            Open Email reply drafts
          </button>
        </p>
      )}
      {page?.may_read === true && page.may_mark_all && page.all_waiting !== null && page.all_waiting.total > 0 && (
        <MarkAll
          waiting={page.all_waiting}
          windowDays={page.window_days}
          open={confirming}
          busy={busy !== null}
          onOpen={() => {
            setConfirming(true);
            setNote(null);
            setProblem(null);
          }}
          onCancel={() => {
            setConfirming(false);
          }}
          onConfirm={(waiting) => void markAll(waiting)}
        />
      )}
      {page?.may_read === true && page.rows.length === 0 && (
        <p className="px-4 py-3 text-[13px] text-muted">
          Nothing waits for you from the last {page.window_days} days.
        </p>
      )}
      {page?.may_read === true && opensIn(page.rows).length > 0 && (
        <p className="px-4 pt-3 text-xs text-muted">
          Opens in your browser's signed-in account: sign in to {opensIn(page.rows).join(" and ")} there first, or the
          email won't be found.
        </p>
      )}
      {page?.may_read === true && page.rows.length > 0 && (
        <ul aria-label="Emails that need you" className="flex flex-col divide-y divide-line">
          {page.rows.map((row) => (
            <li key={row.id} className="flex flex-wrap items-start gap-x-3 gap-y-2 px-4 py-3">
              <span
                className={[
                  "mt-0.5 shrink-0 rounded border px-1.5 py-px text-[11px] font-semibold",
                  row.mail_class === "L4" ? "border-alert-line bg-alert-soft text-alert" : "border-warn-line bg-warn-soft text-ink",
                ].join(" ")}
              >
                {row.mail_class === "L4" ? "Severe" : "High"}
              </span>
              <div className="min-w-0 flex-[1_1_18rem]">
                <p className="text-[13px] break-words text-ink">
                  <span className="font-medium">{row.subject}</span>
                  {row.repeats > 1 && <span className="ml-1.5 font-mono text-xs text-muted tabular">× {row.repeats}</span>}
                </p>
                <p className="mt-0.5 text-xs break-words text-muted">
                  {row.sender} · <time dateTime={row.received_at}>{when(row.received_at)}</time>
                  {row.repeats > 1 ? " (the newest)" : ""}
                </p>
                <p className="mt-0.5 text-xs text-body">Why: {row.why.join("; ")}</p>
                {page.may_mark && row.suggestion !== null && !notThis.has(row.id) && (
                  <Suggestion
                    count={row.suggestion.count}
                    subject={row.subject}
                    busy={busy !== null}
                    onMark={() => {
                      const lessonId = row.suggestion?.lesson_id;
                      if (lessonId !== undefined) void mark(row.id, "not_important", lessonId);
                    }}
                    onDismiss={() => {
                      const lessonId = row.suggestion?.lesson_id;
                      if (lessonId !== undefined) void dismiss(row.id, lessonId);
                    }}
                  />
                )}
                {row.shared && (
                  <p className="mt-0.5 text-xs text-muted">
                    {row.shared_reply
                      ? `A reply goes from ${row.mailbox ?? "the shared mailbox"}: approve its draft under Email reply drafts.`
                      : "Reply from Outlook: sending from this shared mailbox is not set up here."}
                  </p>
                )}
              </div>
              <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">
                {row.open_url !== null && (
                  <a
                    href={row.open_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={row.mailbox === null ? undefined : `Opens in ${row.mailbox}`}
                    className={`inline-flex min-w-0 max-w-full items-center text-[13px] ${LINK_BUTTON}`}
                  >
                    <span className="truncate">
                      Open in {row.provider ?? "your mail"}
                      {row.mailbox !== null && ` (${row.mailbox})`}
                    </span>
                    <ExternalLink className="ml-1 size-3 shrink-0" aria-hidden="true" />
                  </a>
                )}
                {page.may_mark && (
                  <>
                    <button
                      type="button"
                      className={BUTTON_PRIMARY}
                      disabled={busy !== null}
                      aria-label={`Dealt with: ${row.subject}`}
                      onClick={() => void mark(row.id, "dealt_with")}
                    >
                      <Check className="size-4" aria-hidden="true" />
                      Dealt with
                    </button>
                    <button
                      type="button"
                      className={BUTTON}
                      disabled={busy !== null}
                      aria-label={`Not important: ${row.subject}`}
                      onClick={() => void mark(row.id, "not_important")}
                    >
                      <X className="size-4" aria-hidden="true" />
                      Not important
                    </button>
                  </>
                )}
                {page.may_write && row.reply_ready && writing !== row.id && (
                  <button
                    type="button"
                    className={BUTTON}
                    disabled={busy !== null}
                    aria-label={`Write a reply: ${row.subject}`}
                    onClick={() => {
                      setWriting(row.id);
                      setSaved(false);
                      setProblem(null);
                    }}
                  >
                    <PenLine className="size-4" aria-hidden="true" />
                    Write a reply
                  </button>
                )}
              </div>
              {page.may_write && row.reply_ready && writing === row.id && (
                <ReplyBox
                  row={row}
                  busy={busy !== null}
                  onSave={(body) => void write(row.id, body)}
                  onCancel={() => {
                    setWriting(null);
                  }}
                />
              )}
            </li>
          ))}
        </ul>
      )}
      {page?.may_read === true && page.total > page.rows.length && (
        <p className="px-4 py-2 text-xs text-muted">
          Showing {page.rows.length} of {page.total}. Mark these to see the rest.
        </p>
      )}
    </Panel>
  );
}

// A lesson's quiet hint on a Needs you row (ADR-050 slice 1): only a suggestion, never a mark by itself.
function Suggestion({
  count: n,
  subject,
  busy,
  onMark,
  onDismiss,
}: {
  count: number;
  subject: string;
  busy: boolean;
  onMark: () => void;
  onDismiss: () => void;
}) {
  return (
    <p className="mt-1.5 inline-flex flex-wrap items-center gap-x-2.5 gap-y-1 rounded-full border border-line bg-raised px-2.5 py-0.5 text-xs text-body">
      <Lightbulb className="size-3.5 shrink-0 text-muted" strokeWidth={1.8} aria-hidden="true" />
      <span>
        Likely not important: {many(n)} like it {n === 1 ? "was" : "were"} marked.
      </span>
      <button type="button" className={LINK_BUTTON} disabled={busy} aria-label={`Mark it not important: ${subject}`} onClick={onMark}>
        Mark it
      </button>
      <button type="button" className={LINK_BUTTON} disabled={busy} aria-label={`Not this one: ${subject}`} onClick={onDismiss}>
        Not this one
      </button>
    </p>
  );
}

type Click = { id: string | null; at: string }; // an email's mark, or (no id) a Mark all press
const ALL = "all"; // what is busy while Mark all runs

// Mark all as Not important (19 Dec): the button, then the confirm step with the numbers, then Windows Hello.
function MarkAll({
  waiting,
  windowDays,
  open,
  busy,
  onOpen,
  onCancel,
  onConfirm,
}: {
  waiting: AllWaiting;
  windowDays: number;
  open: boolean;
  busy: boolean;
  onOpen: () => void;
  onCancel: () => void;
  onConfirm: (waiting: AllWaiting) => void;
}) {
  if (!open) {
    return (
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 pt-3">
        <button type="button" className={BUTTON} disabled={busy} onClick={onOpen}>
          <CheckCheck className="size-4" aria-hidden="true" />
          Mark all as Not important
        </button>
        <span className="text-[13px] text-muted">
          {count(waiting.total, "email")} {waiting.total === 1 ? "waits" : "wait"} for you, older ones included.
        </span>
      </div>
    );
  }
  const every = waiting.total === 1 ? "the 1 waiting email" : `all ${many(waiting.total)} waiting emails`;
  return (
    <div role="group" aria-label="Mark all as Not important" className="mx-4 mt-3 grid gap-2 rounded-md border border-warn-line bg-warn-soft px-3 py-2.5 text-[13px] text-ink">
      <p>
        Mark {every} as Not important? ({many(waiting.recent)} from the last {windowDays} days, {many(waiting.older)} older;{" "}
        {many(waiting.severe)} rated severe). You can undo this.
      </p>
      {waiting.total > waiting.limit && (
        <p className="text-xs text-body">
          One press marks the oldest {many(waiting.limit)}; press again for the rest.
        </p>
      )}
      <p className="text-xs text-body">
        Emails that arrive from now on stay on the list. Windows Hello asks you to confirm.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className={BUTTON_PRIMARY}
          disabled={busy}
          onClick={() => {
            onConfirm(waiting);
          }}
        >
          <CheckCheck className="size-4" aria-hidden="true" />
          {busy ? "Marking…" : "Yes, mark all"}
        </button>
        <button type="button" className={BUTTON} disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

// A person's own reply to one email (ADR-SEC-002 amendment d): plain text, saved as a draft; nothing is sent here.
type ReplyTo = Pick<NeedsYouRow, "sender" | "shared" | "mailbox">;

function ReplyBox({
  row,
  busy,
  onSave,
  onCancel,
}: {
  row: ReplyTo;
  busy: boolean;
  onSave: (body: string) => void;
  onCancel: () => void;
}) {
  const [text, setText] = useState("");
  const id = useId();
  const from = row.shared ? (row.mailbox ?? "the shared mailbox") : "this mailbox";
  return (
    <form
      className="grid w-full gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (text.trim() !== "") onSave(text);
      }}
    >
      <label htmlFor={id} className="text-xs text-body">
        Your reply to {row.sender}, from {from}. Plain text, no links. It waits under Email reply drafts until you
        approve and send it with Windows Hello.
      </label>
      <textarea
        id={id}
        className={`${FIELD} min-h-28 w-full`}
        maxLength={MAX_REPLY}
        value={text}
        onChange={(event) => {
          setText(event.target.value);
        }}
      />
      <div className="flex flex-wrap items-center gap-2">
        <button type="submit" className={BUTTON_PRIMARY} disabled={busy || text.trim() === ""}>
          Save as draft
        </button>
        <button type="button" className={BUTTON} disabled={busy} onClick={onCancel}>
          Cancel
        </button>
        <span className="text-xs text-muted tabular">
          {text.length} / {MAX_REPLY}
        </span>
      </div>
    </form>
  );
}

// "Write a reply" on one row of the Marked list or Recent emails: the button, then the box, then what came of it.
function WriteReply({ slug, row, onOpenDrafts }: { slug: string; row: ReplyTo & { id: string; subject: string }; onOpenDrafts: () => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function save(body: string) {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    setSaved(false);
    try {
      await api.writeEmailReply(slug, row.id, body);
      setOpen(false);
      setSaved(true);
    } catch (failure) {
      setProblem(said(failure, "That reply could not be saved. Please try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {!open && (
        <button
          type="button"
          className={BUTTON}
          disabled={busy}
          aria-label={`Write a reply: ${row.subject}`}
          onClick={() => {
            setOpen(true);
            setSaved(false);
            setProblem(null);
          }}
        >
          <PenLine className="size-4" aria-hidden="true" />
          Write a reply
        </button>
      )}
      {open && (
        <ReplyBox
          row={row}
          busy={busy}
          onSave={(body) => void save(body)}
          onCancel={() => {
            setOpen(false);
          }}
        />
      )}
      {problem !== null && (
        <p role="alert" className="flex w-full items-center gap-2 text-[13px] text-ink">
          <SquareX className="size-4 shrink-0 text-alert" aria-hidden="true" />
          {problem}
        </p>
      )}
      {saved && (
        <p role="status" className="flex w-full flex-wrap items-center gap-2 text-[13px] text-ink">
          Saved as a draft. It is sent only when you approve it with Windows Hello under Email reply drafts.
          <button type="button" className={LINK_BUTTON} onClick={onOpenDrafts}>
            Open Email reply drafts
          </button>
        </p>
      )}
    </>
  );
}

// 1b. Shared mailboxes of an Outlook connection (ADR-SEC-020): the list, Add (an address) and Remove, both the
// owner's with Windows Hello. Until Outlook was connected with "Also read shared mailboxes", only how to do that.
function SharedMailboxesPanel({
  slug,
  page,
  onPage,
}: {
  slug: string;
  page: SharedMailboxes;
  onPage: (page: SharedMailboxes) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [note, setNote] = useState<{ text: string; good: boolean } | null>(null);

  async function change(kind: "add" | "remove", connector: string, address: string) {
    if (busy) return;
    const asked = { connector, address: address.trim() };
    setBusy(true);
    setNote(null);
    try {
      const result = await withPasskeyIfNeeded(
        () => (kind === "add" ? api.addShared(slug, asked) : api.removeShared(slug, asked)),
        () => api.sharedOptions(slug, asked, kind),
        (credential) => (kind === "add" ? api.addShared(slug, asked, credential) : api.removeShared(slug, asked, credential)),
      );
      onPage(result.page);
      setNote({ text: result.says, good: result.done });
      if (result.done && kind === "add") setTyped((was) => ({ ...was, [connector]: "" }));
    } catch (failure) {
      setNote({ text: said(failure, "That change could not be made. Please try again."), good: false });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Shared mailboxes" meta={`Up to ${String(page.limit)} per Outlook connection`} bodyClassName="p-4">
      <div className="grid gap-4 text-[13px]">
        {note !== null && (
          <p role={note.good ? "status" : "alert"} className="rounded-md border border-line bg-raised px-3 py-2 text-ink">
            {note.text}
          </p>
        )}
        {page.connections.map((c) => (
          <SharedConnectionView
            key={c.connector}
            connection={c}
            limit={page.limit}
            mayChange={page.may_change}
            busy={busy}
            typed={typed[c.connector] ?? ""}
            onType={(text) => {
              setTyped((was) => ({ ...was, [c.connector]: text }));
            }}
            onAdd={(address) => void change("add", c.connector, address)}
            onRemove={(address) => void change("remove", c.connector, address)}
          />
        ))}
      </div>
    </Panel>
  );
}

function SharedConnectionView({
  connection,
  limit,
  mayChange,
  busy,
  typed,
  onType,
  onAdd,
  onRemove,
}: {
  connection: SharedConnection;
  limit: number;
  mayChange: boolean;
  busy: boolean;
  typed: string;
  onType: (text: string) => void;
  onAdd: (address: string) => void;
  onRemove: (address: string) => void;
}) {
  const label = connection.address === null ? "Outlook" : `Outlook (${connection.address})`;
  if (!connection.opted_in) {
    return (
      <div>
        <p className="font-medium text-ink">{label}</p>
        <p className="mt-1 text-body">Reconnect Outlook with 'Also read shared mailboxes' to add them.</p>
        <p className="mt-1 text-xs text-muted">
          On the Connectors tab: Disconnect Outlook, then Connect it again and tick 'Also read shared mailboxes' (the
          owner only). Your Microsoft app needs the Mail.Read.Shared permission too.
        </p>
      </div>
    );
  }
  const full = connection.mailboxes.length >= limit;
  const inputId = `shared-add-${connection.connector}`;
  return (
    <div>
      <p className="font-medium text-ink">{label}</p>
      <p className="mt-1 text-xs text-muted">
        {connection.replies
          ? "Their emails come to Needs you like any other. A reply (an agent's draft, or one an owner or admin writes) goes from that same shared mailbox once you approve and send it with your passkey under Proposals, Email reply drafts."
          : "Replies cannot go from these shared mailboxes yet, so reply from Outlook. To send them from here with approve and send, the owner adds the sender on the Connectors tab with 'Also reply from shared mailboxes'."}
      </p>
      {connection.mailboxes.length === 0 ? (
        <p className="mt-1 text-muted">No shared mailboxes are read yet.</p>
      ) : (
        <ul aria-label={`Shared mailboxes of ${label}`} className="mt-2 flex flex-col divide-y divide-line">
          {connection.mailboxes.map((box) => (
            <li key={box.address} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2">
              <Inbox className="size-4 shrink-0 text-muted" aria-hidden="true" />
              <span className="font-medium text-ink">{box.address}</span>
              {box.display_name !== null && <span className="text-body">{box.display_name}</span>}
              <span className={box.problem === null ? "text-muted" : "text-alert"}>{sharedState(box)}</span>
              {mayChange && (
                <button
                  type="button"
                  className={`ml-auto ${BUTTON}`}
                  disabled={busy}
                  aria-label={`Remove ${box.address}`}
                  onClick={() => {
                    onRemove(box.address);
                  }}
                >
                  <Trash2 className="size-4" aria-hidden="true" />
                  Remove
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {mayChange && connection.live && !full && (
        <form
          className="mt-3 flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (typed.trim() !== "") onAdd(typed);
          }}
        >
          <div className="min-w-0 flex-[1_1_16rem]">
            <label htmlFor={inputId} className="mb-1.5 block text-xs text-muted">
              Shared mailbox's address
            </label>
            <input
              id={inputId}
              type="email"
              value={typed}
              onChange={(event) => {
                onType(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              maxLength={320}
              placeholder="support@yourdomain.com"
              className={FIELD}
            />
          </div>
          <button type="submit" className={BUTTON_PRIMARY} disabled={busy || typed.trim() === ""}>
            <Plus className="size-4" aria-hidden="true" />
            Add
          </button>
        </form>
      )}
      {mayChange && full && <p className="mt-2 text-xs text-muted">That is the most for one connection. Remove one to add another.</p>}
      {!mayChange && <p className="mt-2 text-xs text-muted">Only the owner can add or remove shared mailboxes.</p>}
      <p className="mt-2 text-xs text-muted">
        Only mailboxes the signed-in Outlook account already has Full Access to can be read. Replying from one also needs
        Send As on it in Exchange.
      </p>
    </div>
  );
}

function backOnTheList(n: number): string {
  return n === 0
    ? "That email was not marked any more."
    : `${count(n, "email")} back on the list and in Home's Action required.`;
}

const MARK_WORDS: Record<EmailMark, string> = { dealt_with: "Dealt with", not_important: "Not important" };

// 2b. "Marked", folded: the emails of the same window someone marked, the latest first, each with Unmark (owners and
// admins). Read when opened, and again after each mark or unmark.
function MarkedList({
  slug,
  changes,
  onPage,
  onOpenDrafts,
}: {
  slug: string;
  changes: number;
  onPage: (page: NeedsYou) => void;
  onOpenDrafts: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [load, setLoad] = useState<Load<Marked>>({ state: "loading" });
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let live = true;
    api.emailsMarked(slug).then(
      (data) => {
        if (live) setLoad({ state: "ready", data });
      },
      (failure: unknown) => {
        if (live) setLoad({ state: "failed", why: said(failure, "The marked emails could not be read.") });
      },
    );
    return () => {
      live = false;
    };
  }, [slug, open, changes]);

  async function unmark(id: string) {
    if (busy !== null) return;
    setBusy(id);
    setNote(null);
    setProblem(null);
    try {
      const page = await api.unmarkEmail(slug, id);
      onPage(page);
      setNote(backOnTheList(page.unmarked));
    } catch (failure) {
      setProblem(said(failure, "That mark could not be taken back. Please try again."));
    } finally {
      setBusy(null);
    }
  }

  const data = load.state === "ready" ? load.data : null;
  return (
    <div>
      <button
        type="button"
        className={BUTTON}
        aria-expanded={open}
        onClick={() => {
          setOpen((was) => !was);
        }}
      >
        <RotateCcw className="size-4" aria-hidden="true" />
        {open ? "Hide marked emails" : "Marked emails"}
      </button>
      <span className="ml-3 text-[13px] text-muted">Marked by mistake? Unmark it to put it back on the list.</span>
      {open && (
        <div className="mt-3">
          <Panel title="Marked" meta={data === null ? undefined : `Last ${String(data.window_days)} days · ${String(data.total)}`} bodyClassName="">
            {load.state === "loading" && <p className="px-4 py-3 text-[13px] text-muted">Loading…</p>}
            {load.state === "failed" && (
              <p role="alert" className="px-4 py-3 text-[13px] text-alert">
                {load.why}
              </p>
            )}
            {(note !== null || problem !== null) && (
              <p role={problem === null ? "status" : "alert"} className="mx-4 mt-3 rounded-md border border-line bg-raised px-3 py-2 text-[13px] text-ink">
                {problem ?? note}
              </p>
            )}
            {data !== null && data.rows.length === 0 && (
              <p className="px-4 py-3 text-[13px] text-muted">Nothing marked from the last {data.window_days} days.</p>
            )}
            {data !== null && data.rows.length > 0 && (
              <ul aria-label="Marked emails" className="flex flex-col divide-y divide-line">
                {data.rows.map((row) => (
                  <li key={row.id} className="flex flex-wrap items-start gap-x-3 gap-y-2 px-4 py-3">
                    <div className="min-w-0 flex-[1_1_18rem]">
                      <p className="text-[13px] break-words text-ink">
                        <span className="font-medium">{row.subject}</span>
                        {row.repeats > 1 && <span className="ml-1.5 font-mono text-xs text-muted tabular">× {row.repeats}</span>}
                      </p>
                      <p className="mt-0.5 text-xs break-words text-muted">
                        {row.sender} · {MARK_WORDS[row.mark]}, <time dateTime={row.marked_at}>{when(row.marked_at)}</time>
                      </p>
                    </div>
                    {data.may_mark && (
                      <button
                        type="button"
                        className={BUTTON}
                        disabled={busy !== null}
                        aria-label={`Unmark: ${row.subject}`}
                        onClick={() => void unmark(row.id)}
                      >
                        <RotateCcw className="size-4" aria-hidden="true" />
                        Unmark
                      </button>
                    )}
                    {data.may_write && row.reply_ready && <WriteReply slug={slug} row={row} onOpenDrafts={onOpenDrafts} />}
                  </li>
                ))}
              </ul>
            )}
            {data !== null && data.total > data.rows.length && (
              <p className="px-4 py-2 text-xs text-muted">
                Showing {data.rows.length} of {data.total}, the latest marked first.
              </p>
            )}
          </Panel>
        </div>
      )}
    </div>
  );
}

const CLASS_WORDS: Record<string, string> = { L0: "No reply", L1: "Routine", L2: "Normal", L3: "High", L4: "Severe" };

// 2c. "Recent emails", folded (19 Dec): every stored email of the last days, one row each, the newest first, waiting
// or not, so an owner or admin can write a reply to any of them (an L1 one, or one already marked). Read when opened,
// and again after each mark or unmark.
function RecentEmails({ slug, changes, onOpenDrafts }: { slug: string; changes: number; onOpenDrafts: () => void }) {
  const [open, setOpen] = useState(false);
  const [load, setLoad] = useState<Load<Recent>>({ state: "loading" });

  useEffect(() => {
    if (!open) return;
    let live = true;
    api.emailsRecent(slug).then(
      (data) => {
        if (live) setLoad({ state: "ready", data });
      },
      (failure: unknown) => {
        if (live) setLoad({ state: "failed", why: said(failure, "The recent emails could not be read.") });
      },
    );
    return () => {
      live = false;
    };
  }, [slug, open, changes]);

  const data = load.state === "ready" ? load.data : null;
  return (
    <div>
      <button
        type="button"
        className={BUTTON}
        aria-expanded={open}
        onClick={() => {
          setOpen((was) => !was);
        }}
      >
        <Inbox className="size-4" aria-hidden="true" />
        {open ? "Hide recent emails" : "Recent emails"}
      </button>
      <span className="ml-3 text-[13px] text-muted">Every email of the last days, to reply to any of them.</span>
      {open && (
        <div className="mt-3">
          <Panel title="Recent emails" meta={data === null ? undefined : `Last ${String(data.window_days)} days · ${String(data.total)}`} bodyClassName="">
            {load.state === "loading" && <p className="px-4 py-3 text-[13px] text-muted">Loading…</p>}
            {load.state === "failed" && (
              <p role="alert" className="px-4 py-3 text-[13px] text-alert">
                {load.why}
              </p>
            )}
            {data !== null && data.rows.length === 0 && (
              <p className="px-4 py-3 text-[13px] text-muted">No emails from the last {data.window_days} days.</p>
            )}
            {data !== null && data.rows.length > 0 && (
              <ul aria-label="Recent emails" className="flex flex-col divide-y divide-line">
                {data.rows.map((row) => (
                  <li key={row.id} className="flex flex-wrap items-start gap-x-3 gap-y-2 px-4 py-3">
                    <span className="mt-0.5 shrink-0 rounded border border-line px-1.5 py-px text-[11px] font-semibold text-body">
                      {row.mail_class === null ? "Not sorted yet" : CLASS_WORDS[row.mail_class]}
                    </span>
                    <div className="min-w-0 flex-[1_1_18rem]">
                      <p className="text-[13px] font-medium break-words text-ink">{row.subject}</p>
                      <p className="mt-0.5 text-xs break-words text-muted">
                        {row.sender} · <time dateTime={row.received_at}>{when(row.received_at)}</time>
                        {row.mark !== null && ` · ${MARK_WORDS[row.mark]}`}
                      </p>
                    </div>
                    <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">
                      {row.open_url !== null && (
                        <a
                          href={row.open_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          title={row.mailbox === null ? undefined : `Opens in ${row.mailbox}`}
                          className={`inline-flex min-w-0 max-w-full items-center text-[13px] ${LINK_BUTTON}`}
                        >
                          <span className="truncate">Open in {row.provider ?? "your mail"}</span>
                          <ExternalLink className="ml-1 size-3 shrink-0" aria-hidden="true" />
                        </a>
                      )}
                      {data.may_write && row.reply_ready && <WriteReply slug={slug} row={row} onOpenDrafts={onOpenDrafts} />}
                    </div>
                  </li>
                ))}
              </ul>
            )}
            {data !== null && data.total > data.rows.length && (
              <p className="px-4 py-2 text-xs text-muted">
                Showing the newest {data.rows.length} of {data.total}.
              </p>
            )}
          </Panel>
        </div>
      )}
    </div>
  );
}

// 3. The daily email report (written by code each morning), one day at a time. Owners and admins read it in full;
// anyone else gets its counts. Days are the viewer's own dates of when each report was written.
function EmailReport({ slug }: { slug: string }) {
  const [load, setLoad] = useState<Load<BoardMessage[]>>({ state: "loading" });
  const [chosen, setChosen] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    api.readEmailReports(slug).then(
      (data) => {
        if (live) setLoad({ state: "ready", data });
      },
      (failure: unknown) => {
        const counts = failure instanceof ApiError && (failure.status === 403 || failure.status === 401);
        if (!counts) {
          if (live) setLoad({ state: "failed", why: "The email reports could not be read." });
          return;
        }
        api.emailReportCounts(slug).then(
          (data) => {
            if (live) setLoad({ state: "ready", data });
          },
          () => {
            if (live) setLoad({ state: "failed", why: "The email reports could not be read." });
          },
        );
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  const reports = useMemo(() => (load.state === "ready" ? load.data : []), [load]);
  const days: DaysWithData | null = useMemo(() => {
    if (load.state !== "ready") return null;
    const found = [...new Set(reports.map((r) => localDay(r.posted_at)))].sort().reverse();
    return { connected: true, today: localDay(new Date()), days: found };
  }, [load, reports]);
  const shown = chosen ?? days?.days[0] ?? days?.today ?? null;
  const report = shown === null ? undefined : reports.find((r) => localDay(r.posted_at) === shown);

  return (
    <Panel
      title="Daily email report"
      meta="Written by code each morning"
      actions={
        shown !== null && days !== null && days.days.length > 0 ? (
          <DayPicker label="Report day" value={shown} days={days} onPick={setChosen} />
        ) : undefined
      }
      bodyClassName="p-4"
    >
      {load.state === "loading" && <p className="text-[13px] text-muted">Loading…</p>}
      {load.state === "failed" && (
        <p role="alert" className="text-[13px] text-alert">
          {load.why}
        </p>
      )}
      {load.state === "ready" && reports.length === 0 && (
        <p className="text-[13px] text-muted">No email report yet. The first one comes with tomorrow's daily summary.</p>
      )}
      {load.state === "ready" && reports.length > 0 && report === undefined && (
        <p className="text-[13px] text-muted">No email report was written that day.</p>
      )}
      {report !== undefined && (
        <p className="max-h-96 overflow-y-auto text-[13px] break-words whitespace-pre-wrap text-ink">{report.body}</p>
      )}
    </Panel>
  );
}
