import { RefreshCw, SquareX } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type EmailRetriage } from "../api";
import { notDone } from "../outerSignIn";
import { BTN, BTN_PRIMARY } from "./ui/AgentsKit";
import { Panel } from "./ui/Panel";

// Another look by the project's own private model at emails it never classified: those it failed on, and those
// sorted by rules alone while no private model could read customer data. Asking only marks them (up to 100, newest
// first); the mailbox reader looks at a few after each check, once no new email is waiting. The look can only raise
// an email's class, never lower it. Members see the counts; owners and admins ask.

const REASON: Record<string, string> = {
  "email_retriage.read_only": "This needs the database. Start the dashboard with --switches.",
  "email_retriage.store_unavailable": "The database did not answer. Is it running?",
  "email_retriage.not_allowed": "Only owners and admins can ask for this.",
};

function said(failure: unknown): string {
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code);
}

interface Props {
  slug: string;
  name: string;
  // The Email tab's settings: read the counts at once, and show nothing while no email needs another look.
  onlyWhenNeeded?: boolean;
}

export function EmailRetriagePanel({ slug, name, onlyWhenNeeded = false }: Props) {
  const [page, setPage] = useState<EmailRetriage | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!onlyWhenNeeded) return;
    let live = true;
    api.emailRetriage(slug).then(
      (found) => {
        if (live) setPage(found);
      },
      () => {
        // Nothing to show: the tool stays hidden (it is only for when there is something to look at).
      },
    );
    return () => {
      live = false;
    };
  }, [slug, onlyWhenNeeded]);

  if (onlyWhenNeeded && note === null && (page === null || !page.may_read || page.unread + page.asked === 0)) return null;

  async function load(call: () => Promise<EmailRetriage>, asking: boolean) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      const found = await call();
      setPage(found);
      if (asking) {
        setNote(
          found.marked > 0
            ? `${String(found.marked)} email${found.marked === 1 ? "" : "s"} will be looked at again, a few after each mailbox check.`
            : "No email needs another look.",
        );
      }
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel title="Emails the model missed" meta="Ask the private model to look again" bodyClassName="">
      <div className="flex flex-col gap-3 px-4 py-3">
        <p className="text-[13px] text-body">
          Some emails of {name} were sorted by the rules alone: the private model failed on them, or could not read
          them at the time. Ask it to look again. A second look can only raise an email's class, never lower it. A
          newly severe email that arrived in the last 24 hours alerts your phone; an older one is only shown here.
        </p>
        {page === null && (
          <div>
            <button type="button" className={BTN} disabled={busy} onClick={() => void load(() => api.emailRetriage(slug), false)}>
              Show emails the model missed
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
        {page !== null && !page.may_read && <p className="text-[13px] text-muted">Only members, admins and owners can see this.</p>}
        {page?.may_read === true && (
          <div className="flex flex-col gap-2">
            <p className="text-[13px] text-ink">
              {page.unread} not looked at by the model · {page.asked} waiting for another look
            </p>
            {page.may_ask ? (
              <div>
                <button
                  type="button"
                  className={BTN_PRIMARY}
                  disabled={busy || page.unread === 0}
                  onClick={() => void load(() => api.askEmailRetriage(slug), true)}
                >
                  <RefreshCw className="size-4" aria-hidden="true" />
                  Ask the model to look again
                </button>
              </div>
            ) : (
              <p className="text-[13px] text-muted">Only owners and admins can ask for another look.</p>
            )}
          </div>
        )}
      </div>
    </Panel>
  );
}
