import { Check, Fingerprint, RotateCcw, X } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type Decided, type Proposal } from "../api";
import { PasskeyProblem, approveProposalWithPasskey } from "../passkey";

// What agents proposed in this workspace (F20 3b-2a/3c). Nothing an agent proposes goes out until the
// Chairman approves it with Windows Hello; then its exact arguments are sent once. The arguments were
// written by an agent: shown as plain text, never as markup.

const BUTTON = [
  "inline-flex min-h-11 items-center gap-2 rounded-lg border border-line bg-panel px-4 text-sm font-medium text-ink",
  "hover:bg-raised focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:opacity-50",
].join(" ");

const REASON: Record<string, string> = {
  "proposals.read_only": "Proposals need the laptop database. Start the dashboard with --switches.",
  "proposals.store_unavailable": "The laptop database did not answer. Is it running?",
  "proposal.unknown": "That proposal is not in this project.",
  "proposal.already_decided": "That proposal was already decided.",
  "proposal.held": "This proposal would carry something that must not leave, so it can never be approved.",
  "proposal.cannot_send": "Agent Zaaheen cannot send this kind of proposal yet.",
  "proposal.not_given": "The agent no longer has this tool (taken away, or its server changed). Nothing was sent.",
  "proposal.needs_passkey": "This needs Windows Hello.",
  "proposal.passkey_failed": "Windows Hello did not confirm it, so nothing was sent. Please try again.",
  "proposal.not_allowed": "Approving needs the laptop database and your passkey.",
  "proposal.not_failed": "Only a proposal whose send failed can be proposed again.",
  "passkey.no_passkey": "Set up your passkey first (start the dashboard with --enrol-passkey).",
};
const PROBLEM: Record<PasskeyProblem["reason"], string> = {
  unsupported: "This browser can't use Windows Hello here. Use Edge or Chrome.",
  wrong_address: "Open the dashboard at http://localhost to use Windows Hello.",
  cancelled: "Windows Hello was closed, so nothing was sent.",
};

// Why a send did not go through, in plain words (the call's own verdict).
const OUTCOME: Record<string, string> = {
  "mcp_call.done": "Sent.",
  "mcp_call.error_answer": "The server answered that it failed.",
  "mcp_call.maybe_sent": "It went out, then the connection failed: the server may have acted on it.",
  "mcp_call.changed": "The server's tools had changed, so it was switched off and nothing was sent.",
  "mcp_call.customer_data": "It held customer data, so nothing was sent.",
  "mcp_call.secret": "It held a key or password, so nothing was sent.",
  "mcp_call.day_limit": "The server's daily limit was reached, so nothing was sent.",
  "mcp_call.paused": "The server is paused after failing several times, so nothing was sent.",
  "mcp_call.bad_arguments": "Its arguments no longer fit the tool, so nothing was sent.",
  "mcp_call.not_approved": "The server is no longer approved, so nothing was sent.",
};

const REACHED: Record<NonNullable<Proposal["reached"]>, string> = {
  yes: "It reached the server.",
  maybe: "It may have reached the server.",
  no: "It never left Agent Zaaheen.",
};

const STATUS: Record<Proposal["status"], string> = {
  proposed: "Waiting for you",
  approved: "Approved; the send did not finish",
  sent: "Sent",
  failed: "Not sent",
  rejected: "Rejected",
  expired: "Expired",
};

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? "That did not work. Please try again.";
}

function when(iso: string | null): string {
  return iso === null ? "" : new Date(iso).toLocaleString();
}

interface Props {
  slug: string;
  name: string;
}

export function ProposalsPanel({ slug, name }: Props) {
  const [items, setItems] = useState<Proposal[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api.proposals(slug).then(
      (data) => {
        if (live) setItems(data);
      },
      (failure: unknown) => {
        if (live) {
          setItems([]);
          setProblem(said(failure));
        }
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  async function decide(change: () => Promise<Decided>) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      const done = await change();
      setItems(done.proposals);
      if (done.verdict === "proposal.sent") setNote("Sent once, exactly as proposed.");
      if (done.verdict === "proposal.send_failed")
        setNote(`Approved, but not sent. ${(done.outcome && OUTCOME[done.outcome]) ?? ""}`.trim());
      if (done.verdict === "proposal.rejected") setNote("Rejected. Nothing was sent.");
      if (done.verdict === "proposal.proposed_again") setNote("Proposed again. Approve it below when you are ready.");
    } catch (failure) {
      setProblem(said(failure));
    } finally {
      setBusy(false);
    }
  }

  if (items === null) return <p className="text-sm text-muted">Loading proposals…</p>;

  return (
    <section aria-labelledby="proposals" className="flex flex-col gap-3">
      <h2 id="proposals" className="font-semibold text-ink">
        Proposals
      </h2>
      <p className="text-sm text-muted">
        What {name}'s agents would do. Nothing goes out until you approve it with Windows Hello; then it is sent
        once, exactly as shown.
      </p>
      {problem !== null && (
        <p role="alert" className="rounded-xl border border-alert bg-alert-soft px-4 py-2.5 text-sm text-ink">
          {problem}
        </p>
      )}
      {note !== null && (
        <p role="status" className="rounded-xl border border-line bg-raised px-4 py-2.5 text-sm text-ink">
          {note}
        </p>
      )}
      {items.length === 0 ? (
        <p className="text-sm text-muted">No proposals yet.</p>
      ) : (
        <ul className="flex flex-col divide-y divide-line rounded-2xl border border-line bg-panel">
          {items.map((p) => (
            <li key={p.id} className="flex flex-col gap-2 px-5 py-4">
              <div className="flex flex-wrap items-center gap-2">
                <p className="font-medium text-ink">
                  {p.server !== null && p.server_tool !== null ? `${p.server_tool} on ${p.server}` : p.tool}
                </p>
                <span className="rounded-full bg-raised px-2 py-0.5 text-xs text-muted">{STATUS[p.status]}</span>
                {p.tainted && (
                  <span className="rounded-full bg-warn-soft px-2 py-0.5 text-xs text-ink">
                    Made after reading outside text
                  </span>
                )}
                {p.held && (
                  <span className="rounded-full bg-alert-soft px-2 py-0.5 text-xs text-ink">Held: can never go</span>
                )}
              </div>
              <p className="text-xs text-muted">Proposed {when(p.created_at)}</p>
              <pre className="overflow-x-auto rounded-lg bg-raised p-3 text-xs whitespace-pre-wrap text-ink">
                {JSON.stringify(p.arguments, null, 2)}
              </pre>
              {(p.status === "sent" || p.status === "failed") && (
                <p className="text-sm text-muted">
                  {p.outcome !== null && p.status === "failed" ? `${OUTCOME[p.outcome] ?? p.outcome} ` : ""}
                  {p.reached !== null ? REACHED[p.reached] : ""}
                </p>
              )}
              <div className="flex flex-wrap gap-2">
                {p.status === "proposed" && !p.held && (
                  <button
                    type="button"
                    className={BUTTON}
                    disabled={busy}
                    onClick={() => void decide(() => approveProposalWithPasskey(slug, p.id))}
                  >
                    <Fingerprint className="size-4" aria-hidden="true" />
                    Approve and send with Windows Hello
                  </button>
                )}
                {p.status === "proposed" && (
                  <button
                    type="button"
                    className={BUTTON}
                    disabled={busy}
                    onClick={() => void decide(() => api.rejectProposal(slug, p.id))}
                  >
                    <X className="size-4" aria-hidden="true" />
                    Reject
                  </button>
                )}
                {p.status === "failed" && (
                  <button
                    type="button"
                    className={BUTTON}
                    disabled={busy}
                    onClick={() => void decide(() => api.proposeAgain(slug, p.id))}
                  >
                    <RotateCcw className="size-4" aria-hidden="true" />
                    Propose again
                  </button>
                )}
                {p.status === "sent" && (
                  <span className="inline-flex items-center gap-1 text-sm text-ok">
                    <Check className="size-4" aria-hidden="true" />
                    Sent {when(p.finished_at)}
                  </span>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
