import { Ban, Copy, Fingerprint, Mail, Pencil, Send, SquareX, TriangleAlert, X } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { ApiError, api, type DraftStepped, type EmailDraft, type EmailDrafts, type EmailSend, type EmailSends } from "../api";
import { notDone } from "../outerSignIn";
import { PasskeyProblem, sendDraftWithPasskey, withPasskeyIfNeeded } from "../passkey";
import { BTN, BTN_PRIMARY, FIELD } from "./ui/AgentsKit";
import { Panel } from "./ui/Panel";

// Email drafts (ADR-045 E4): replies an agent drafted, or a person wrote on the Email tab (ADR-SEC-002 amendment d,
// "Written by a person"), for a person to check. From E5 (ADR-SEC-002) an owner or
// admin may approve and send one with their own passkey when the mailbox has a live sender (a severe L4 draft:
// the owner only); otherwise they copy the text and send it from Gmail or Outlook. Everyone sees
// how many wait; only owners and admins see the email and the reply. Both are someone else's words (the
// customer's and a model's): shown as plain text only, never as markup, never with links or images.

const REASON: Record<string, string> = {
  "email_send.not_available": "Sending needs the database and a connected mailbox.",
  "email_send.store_unavailable": "The database did not answer. Is it running?",
  "email_draft.read_only": "Email drafts need the database. Start the dashboard with --switches.",
  "email_draft.store_unavailable": "The database did not answer. Is it running?",
  "email_draft.not_allowed": "Only owners and admins can do that.",
  "email_draft.unknown": "That draft is not in this project.",
  "email_draft.already_decided": "That draft was already rejected or replaced.",
  "email_draft.held": "This draft failed the leak check, so it can never be used.",
  "email_draft.email_gone": "The email it answers is no longer stored, so it cannot be edited.",
  "email.link_not_allowed": "Links are not allowed in a reply. Take the link out and try again.",
  "email.not_plain_text": "A reply is plain text only: no markup.",
  "email.empty_draft": "A reply needs some words.",
  "email.draft_too_long": "A reply is at most 8,000 characters.",
  "tool_grant.read_only": "This needs the database. Start the dashboard with --switches.",
  "tool_grant.not_allowed": "Only owners and admins can change this, with their passkey.",
  "tool_grant.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "tool_grant.not_on_card": "This agent's job card does not name email.draft.",
  "tool_grant.above_permission": "This agent's role may only read, so it cannot draft.",
  "tool_grant.already_given": "This agent may already draft email replies.",
  "tool_grant.not_given": "This agent could not draft email replies.",
};
const PROBLEM: Record<PasskeyProblem["reason"], string> = {
  unsupported: "This browser can't use Windows Hello here. Use Edge or Chrome.",
  wrong_address: "Open the dashboard at http://localhost to use Windows Hello.",
  cancelled: "Windows Hello was closed, so nothing changed.",
};
const CLASS: Record<string, string> = {
  L0: "L0 no reply",
  L1: "L1 routine",
  L2: "L2 normal",
  L3: "L3 high priority",
  L4: "L4 severe",
};

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code);
}

// A send's state as a badge (ADR-SEC-002 rule 6): sending, sent, failed, or maybe (it left, no clear answer).
const STATE: Record<string, { label: string; tone: string }> = {
  approved: { label: "Approved", tone: "border-line bg-raised text-body" },
  sending: { label: "Sending", tone: "border-line-strong bg-well text-body" },
  sent: { label: "Sent", tone: "border-line bg-raised text-ink" },
  failed: { label: "Failed", tone: "border-alert-line bg-alert-soft text-ink" },
  maybe: { label: "May have been sent, checking", tone: "border-warn-line bg-warn-soft text-ink" },
};

function when(iso: string | null): string {
  return iso === null ? "" : new Date(iso).toLocaleString();
}

// Why a draft is held, in words (the leak check's kinds). "no_name_list": the customer-name check (G24) is not
// set up, its list is empty and the owner has not confirmed there are no customer names (8 Dec 2026), or its
// names could not be read just now.
function heldWhy(hits: readonly string[], checkOn: boolean | null | undefined, names?: string | null): string {
  if (hits.length === 0) return "it was held when it was drafted; edit it to check it again";
  return hits
    .map((hit) =>
      hit === "no_name_list"
        ? checkOn === false
          ? "the customer-name check is not set up"
          : names === "empty"
            ? "the customer-name list is empty"
            : "the customer names could not be read"
        : hit,
    )
    .join(", ");
}

const TEXT = "rounded-md border border-line bg-well px-3 py-2.5 text-[13px] wrap-anywhere whitespace-pre-wrap text-body";

interface Props {
  slug: string;
  name: string;
  // Opens Customize -> Customer names, where the customer-name check is set up (G24).
  onSetUpNames?: (() => void) | undefined;
  // How many drafts wait, told after every read and step (the Proposals tab's count).
  onWaiting?: ((waiting: number) => void) | undefined;
}

// On the workspace's Proposals tab since 12 Dec (V1 review): the Email tab keeps one line pointing here.
export function EmailDraftsPanel({ slug, name, onSetUpNames, onWaiting }: Props) {
  const [page, setPage] = useState<EmailDrafts | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sends, setSends] = useState<EmailSends | null>(null);

  useEffect(() => {
    let live = true;
    // The count first (a read names nobody); the drafts only when some wait (the server answers owners and
    // admins with them, anyone else with the count again).
    const load = async (): Promise<EmailDrafts> => {
      const waiting = await api.emailDraftCount(slug);
      if (waiting === 0) return { waiting, may_read: false, sending: "", drafts: [] };
      return api.emailDrafts(slug);
    };
    load().then(
      (data) => {
        if (!live) return;
        setPage(data);
        // Which mailboxes can send, and the newest sends: asked only when an approver has drafts to act on.
        if (data.may_read && data.drafts.length > 0) {
          api.emailSends(slug).then(
            (found) => {
              if (live) setSends(found);
            },
            () => {
              if (live) setSends(null);
            },
          );
        }
      },
      (failure: unknown) => {
        if (live) setProblem(said(failure));
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  const waitingNow = page?.waiting ?? null;
  useEffect(() => {
    if (waitingNow !== null) onWaiting?.(waitingNow);
  }, [waitingNow, onWaiting]);

  async function step(change: () => Promise<DraftStepped>, done: string) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      setPage((await change()).page);
      setNote(done);
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  async function copy(draft: EmailDraft) {
    setProblem(null);
    setNote(null);
    try {
      await navigator.clipboard.writeText(draft.body);
    } catch {
      setProblem("The browser did not let the text be copied. Select it and copy it by hand.");
      return;
    }
    await step(() => api.emailDraftCopied(slug, draft.id), "Copied. Paste it into a reply in Gmail or Outlook.");
  }

  async function send(draft: EmailDraft) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      const result = await sendDraftWithPasskey(slug, draft.id);
      if ("refused" in result) {
        setProblem(result.refused);
        return;
      }
      setSends(result.sends);
      if (result.sent) setNote(result.says);
      else setProblem(result.says);
      // The draft is no longer waiting once it was approved: read the page again.
      setPage(await api.emailDrafts(slug));
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  // A shared mailbox's email (ADR-SEC-002 amendment b) is sent only by a sender added with "Also reply from shared
  // mailboxes"; the server checks that and the mailbox's list again at send.
  const canSend = (draft: EmailDraft): boolean =>
    !draft.held &&
    draft.email !== null &&
    sends?.senders[draft.email.connector] === true &&
    (!draft.email.shared || sends.shared_senders[draft.email.connector] === true);

  if (page === null) {
    return (
      <Panel title="Email reply drafts">
        <p className="text-[13px] text-muted">{problem ?? "Loading email drafts…"}</p>
      </Panel>
    );
  }

  return (
    <Panel title="Email reply drafts" meta={`${String(page.waiting)} waiting`} bodyClassName="">
      <div className="flex flex-col gap-3 border-b border-line px-4 py-3">
        <p className="text-[13px] text-body">
          Replies to {name}'s emails: drafted by its agents, or written by an owner or admin on the Email tab.{" "}
          {page.sending ||
            "An owner or admin sends one with approve and send and their passkey; without a sender, copy the text and send it yourself."}
        </p>
        {page.may_read && page.name_check === false && (
          <div className="flex flex-wrap items-center gap-2 rounded-md border border-warn-line bg-warn-soft px-3 py-2 text-[13px] text-ink">
            <TriangleAlert className="size-4 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
            <span>The customer-name check is not set up, so every draft is held.</span>
            {onSetUpNames !== undefined && (
              <button type="button" className={BTN} onClick={onSetUpNames}>
                Set up the customer-name check
              </button>
            )}
          </div>
        )}
        {page.may_read && page.name_check !== false && page.names === "empty" && (
          <div className="flex flex-wrap items-center gap-2 rounded-md border border-warn-line bg-warn-soft px-3 py-2 text-[13px] text-ink">
            <TriangleAlert className="size-4 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
            <span>
              The customer-name list is empty, so every email reply is held: the check could not catch another
              customer's name. Add your customers' names, or have the owner confirm you have none.
            </span>
            {onSetUpNames !== undefined && (
              <button type="button" className={BTN} onClick={onSetUpNames}>
                Open Customer names
              </button>
            )}
          </div>
        )}
        {!page.may_read && page.waiting > 0 && (
          <p className="text-[13px] text-muted">Only owners and admins can read the drafts and the emails they answer.</p>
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
      </div>
      {page.waiting === 0 ? (
        <p className="px-4 py-3.5 text-[13px] text-muted">No reply drafts waiting.</p>
      ) : (
        <ul className="divide-y divide-line">
          {page.drafts.map((draft) => (
            <DraftItem
              key={draft.id}
              draft={draft}
              checkOn={page.name_check}
              names={page.names}
              busy={busy}
              canSend={canSend(draft)}
              onSend={() => void send(draft)}
              onCopy={() => void copy(draft)}
              onEdit={(body) =>
                void step(() => api.editEmailDraft(slug, draft.id, body), "Saved as a new draft by you. The old one was replaced.")
              }
              onReject={() => void step(() => api.rejectEmailDraft(slug, draft.id), "Rejected. Nothing was sent.")}
            />
          ))}
        </ul>
      )}
      {sends !== null && sends.sends.length > 0 && <RecentSends sends={sends.sends} />}
    </Panel>
  );
}

// The newest sends: state and plain words only (never the address or the reply's words).
function RecentSends({ sends }: { sends: EmailSend[] }) {
  return (
    <section aria-label="Recent sends" className="flex flex-col gap-2 border-t border-line px-4 py-3">
      <h3 className="text-[13px] font-medium text-ink">Recent sends</h3>
      <ul className="flex flex-col gap-1.5">
        {sends.map((item) => {
          const state = STATE[item.state] ?? { label: item.state, tone: "border-line bg-raised text-body" };
          return (
            <li key={item.action_id} className="flex flex-wrap items-center gap-2 text-[13px] text-body">
              <span className={`rounded border px-2 py-px text-xs ${state.tone}`}>{state.label}</span>
              <span className="text-xs text-muted">{when(item.finished_at ?? item.approved_at)}</span>
              <span>{item.says}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

interface ItemProps {
  draft: EmailDraft;
  checkOn?: boolean | null | undefined;
  names?: string | null | undefined;
  busy: boolean;
  canSend: boolean;
  onSend: () => void;
  onCopy: () => void;
  onEdit: (body: string) => void;
  onReject: () => void;
}

function DraftItem({ draft, checkOn, names, busy, canSend, onSend, onCopy, onEdit, onReject }: ItemProps) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(draft.body);
  const field = useId();
  const email = draft.email;
  return (
    <li className="flex flex-col gap-2 px-4 py-3.5">
      {email === null ? (
        <p className="text-[13px] text-muted">The email it answers is no longer stored.</p>
      ) : (
        <section aria-label="The customer's email" className="flex flex-col gap-1.5">
          <p className="flex items-center gap-1.5 font-medium text-ink">
            <Mail className="size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
            {email.subject || "(no subject)"}
          </p>
          <p className="text-xs text-muted">
            From {email.sender} · {when(email.received_at)} · {email.mail_class === null ? "not classified yet" : (CLASS[email.mail_class] ?? email.mail_class)}
            {email.category !== null ? ` (${email.category})` : ""}
            {email.attachments > 0 ? ` · ${String(email.attachments)} attachment(s), not opened` : ""}
          </p>
          {email.rule_ids.length > 0 && <p className="text-xs text-muted">Rules: {email.rule_ids.join(", ")}</p>}
          <pre className={TEXT}>{email.body ?? "(The body was blanked after 30 days.)"}</pre>
        </section>
      )}
      <section aria-label="The draft reply" className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[13px] font-medium text-ink">Reply to {draft.to}</span>
          {draft.written_by !== null && (
            <span className="rounded border border-line-strong bg-well px-2 py-px text-xs text-body">
              {draft.via === "chat" ? `Written by the chat for ${draft.writer_name ?? "a person"}` : "Written by a person"}
            </span>
          )}
          {draft.edited_by !== null && (
            <span className="rounded border border-line-strong bg-well px-2 py-px text-xs text-body">Edited by a person</span>
          )}
          {draft.tainted && (
            <span className="inline-flex items-center gap-1 rounded border border-warn-line bg-warn-soft px-2 py-px text-xs text-ink">
              <TriangleAlert className="size-3 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
              Made after reading outside text
            </span>
          )}
          {draft.held ? (
            <span className="inline-flex items-center gap-1 rounded border border-alert-line bg-alert-soft px-2 py-px text-xs text-ink">
              <Ban className="size-3 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
              Held by the leak check: {heldWhy(draft.leak_hits, checkOn, names)}
            </span>
          ) : (
            <span className="rounded border border-line bg-raised px-2 py-px text-xs text-body">Leak check passed</span>
          )}
        </div>
        <p className="text-xs text-muted">Drafted {when(draft.created_at)}</p>
        {canSend && email?.mail_class === "L4" && (
          <p className="inline-flex items-center gap-1.5 rounded-md border border-alert-line bg-alert-soft px-3 py-2 text-[13px] text-ink">
            <TriangleAlert className="size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
            Severe: only the owner can approve this reply.
            {email.rule_ids.length > 0 ? ` Rules that fired: ${email.rule_ids.join(", ")}.` : ""}
          </p>
        )}
        {editing ? (
          <>
            <label htmlFor={field} className="text-xs text-muted">
              Your reply (plain text, no links)
            </label>
            <textarea
              id={field}
              className={`${FIELD} min-h-32`}
              value={text}
              maxLength={8000}
              onChange={(event) => {
                setText(event.target.value);
              }}
            />
          </>
        ) : (
          <pre className={TEXT}>{draft.body}</pre>
        )}
      </section>
      <div className="flex flex-wrap gap-2">
        {editing ? (
          <>
            <button type="button" className={BTN_PRIMARY} disabled={busy || text.trim() === ""} onClick={() => {
                onEdit(text);
              }}>
              Save as a new draft
            </button>
            <button
              type="button"
              className={BTN}
              disabled={busy}
              onClick={() => {
                setEditing(false);
                setText(draft.body);
              }}
            >
              Cancel
            </button>
          </>
        ) : (
          <>
            {canSend && (
              <button type="button" className={BTN_PRIMARY} disabled={busy} onClick={onSend}>
                <Fingerprint className="size-4" aria-hidden="true" />
                <Send className="size-4" aria-hidden="true" />
                Approve and send
              </button>
            )}
            {!draft.held && (
              <button type="button" className={canSend ? BTN : BTN_PRIMARY} disabled={busy} onClick={onCopy}>
                <Copy className="size-4" aria-hidden="true" />
                Copy text
              </button>
            )}
            <button
              type="button"
              className={BTN}
              disabled={busy}
              onClick={() => {
                setEditing(true);
              }}
            >
              <Pencil className="size-4" aria-hidden="true" />
              Edit
            </button>
            <button type="button" className={BTN} disabled={busy} onClick={onReject}>
              <X className="size-4" aria-hidden="true" />
              Reject
            </button>
          </>
        )}
      </div>
    </li>
  );
}

// On an agent's card (Agents tab): whether it may draft email replies. Its job card naming email.draft only
// makes it eligible; an owner or admin must say yes with Windows Hello. Taking it away needs no passkey.
export function EmailDraftGrant({ slug, agentId, title }: { slug: string; agentId: string; title: string }) {
  const [granted, setGranted] = useState<boolean | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api.emailDraftGrants(slug).then(
      (agents) => {
        if (live) setGranted(agents.includes(agentId));
      },
      () => {
        if (live) setGranted(null);
      },
    );
    return () => {
      live = false;
    };
  }, [slug, agentId]);

  async function change(next: () => Promise<string[]>) {
    setBusy(true);
    setProblem(null);
    try {
      setGranted((await next()).includes(agentId));
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  if (granted === null) return null;
  return (
    <div className="mt-2 flex flex-col gap-1.5">
      <p className="text-[13px] text-body">
        {granted
          ? `${title} may draft email replies. Each one waits for you; nothing is sent.`
          : `${title} may not draft email replies yet. Its job card allows it, but you must say yes.`}
      </p>
      <div>
        {granted ? (
          <button type="button" className={BTN} disabled={busy} onClick={() => void change(() => api.takeEmailDraft(slug, agentId))}>
            <X className="size-4" aria-hidden="true" />
            Stop email drafts
          </button>
        ) : (
          <button
            type="button"
            className={BTN}
            disabled={busy}
            onClick={() =>
              void change(() =>
                withPasskeyIfNeeded(
                  () => api.giveEmailDraft(slug, agentId, undefined),
                  () => api.emailDraftGrantOptions(slug, agentId),
                  (credential) => api.giveEmailDraft(slug, agentId, credential),
                ),
              )
            }
          >
            <Fingerprint className="size-4" aria-hidden="true" />
            Allow email drafts with Windows Hello
          </button>
        )}
      </div>
      {problem !== null && (
        <p role="alert" className="text-[13px] text-alert">
          {problem}
        </p>
      )}
    </div>
  );
}
