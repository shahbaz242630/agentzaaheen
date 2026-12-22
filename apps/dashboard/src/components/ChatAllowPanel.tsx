// "Always allowed in the chat" (ADR-SEC-019) on the Customize page's Access tab: every standing "Always allow" in
// the chats you can see. Each is one kind of action on one exact target, in one chat (the Board's or one
// project's), for the person who gave it, for 30 days at most. Revoke takes it away at once (a member's brake,
// no passkey): the next time, the chat asks again. Every text is plain text, never markup.
import { ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type ChatAllowGrant } from "../api";
import { ago } from "../format";
import { notDone } from "../outerSignIn";
import { BUTTON_DANGER } from "./ui/controlStyles";
import { KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

const PROBLEM: Record<string, string> = {
  "chat_allow.not_allowed": "Your role can't revoke this one.",
  "chat_allow.not_found": "That one was already revoked or ran out. The list is up to date now.",
  "workspace.not_found": "That project is no longer yours to see. The list is up to date now.",
  "chat_allow.store_unavailable": "The database did not answer. Is it running?",
};

function problem(failure: unknown): string {
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && PROBLEM[code]) ?? notDone(code);
}

function until(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export function ChatAllowPanel() {
  const [grants, setGrants] = useState<readonly ChatAllowGrant[] | "failed" | "off" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function load(): Promise<void> {
    return api.chatAllowGrants().then(
      (found) => {
        setGrants(found);
      },
      (failure: unknown) => {
        setGrants(failure instanceof ApiError && failure.code === "chat_allow.read_only" ? "off" : "failed");
      },
    );
  }

  useEffect(() => {
    void load();
  }, []);

  if (grants === null || grants === "off") return null;
  if (grants === "failed") {
    return <p className="text-[13px] text-muted">The chat's allowed actions could not be loaded. Reload the page.</p>;
  }

  function revoke(grant: ChatAllowGrant) {
    setBusy(true);
    setError(null);
    void api
      .revokeChatAllow(grant.grant_id, grant.chat)
      .catch((failure: unknown) => {
        setError(problem(failure));
      })
      .then(load)
      .finally(() => {
        setBusy(false);
      });
  }

  return (
    <Panel
      title={<KeyTitle icon={ShieldCheck}>Always allowed in the chat</KeyTitle>}
      meta={String(grants.length)}
      bodyClassName="flex flex-col gap-3 p-4"
    >
      <p className="text-[13px] text-body">
        The chat asks before it does anything. Each action below was given Always allow: it runs without asking, only
        for the person who allowed it, in that chat, for that exact target, for 30 days at most. Revoke it and the chat
        asks again. Sending, spending, keys, deleting and access are never on this list: those ask every time.
      </p>
      {error !== null && (
        <p role="alert" className="text-[13px] text-alert">
          {error}
        </p>
      )}
      {grants.length === 0 ? (
        <p className="text-[13px] text-muted">Nothing is always allowed.</p>
      ) : (
        <ul className="flex flex-col divide-y divide-line" aria-label="Always allowed in the chat">
          {grants.map((grant) => (
            <li key={grant.grant_id} className="flex items-start gap-3 py-2.5">
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span className="text-[13px] break-words text-ink">{grant.says}</span>
                <span className="text-xs text-muted">
                  {grant.chat === null ? "Board chat" : `${grant.chat} chat`} ·{" "}
                  {grant.mine ? "allowed by you" : "allowed by another person"} {ago(grant.granted_at)} · ends{" "}
                  {until(grant.expires_at)}
                </span>
              </div>
              {grant.may_revoke && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    revoke(grant);
                  }}
                  className={BUTTON_DANGER}
                >
                  Revoke
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
