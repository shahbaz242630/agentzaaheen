// Joining with an invite (ADR-042 slice 4). Someone on the team made an invite on the Members page and
// shared its link, `/invite#<token>`. The token is read from the part after "#" (browsers never send that to
// a server or in a Referer) and taken out of the address bar at once. The person picks the name the team
// will see and makes a passkey on this device with Windows Hello; then they are in, and signed in.
import { ScanFace, TriangleAlert, UserPlus } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError } from "../api";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, joinWithInvite, onPasskeyAddress } from "../passkey";
import { BrandMark } from "./ui/BrandMark";
import { BUTTON_PRIMARY, FIELD, LABEL, NOTE_WARN } from "./ui/controlStyles";

const MAX_NAME = 60;
const TOKEN = /^[A-Za-z0-9_-]{43}$/;

const JOIN_PROBLEM: Record<string, string> = {
  "invite.not_valid":
    "This invite can't be used: it may have been used already, revoked, or more than 3 days old. Ask the person who invited you for a new link.",
  "invite.bad_name": "Names are 1 to 60 characters, with nothing hidden in them.",
  "invite.passkey_failed": "Windows Hello did not confirm the new passkey, so you have not joined yet. Please try again.",
  "invite.wait": "Too many tries that didn't work. Joining waits one minute; then try again.",
  "members.read_only": "Invites need the database. Ask the owner to start the dashboard with it.",
  "members.store_unavailable": "Agent Zaaheen's database is not answering, so you can't join right now. Try again soon.",
};

export function joinProblem(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && JOIN_PROBLEM[code]) ?? notDone(code, "Joining did not work. Please try again.");
}

// The token from a link's fragment ("#<token>"), or null if there is none.
export function inviteToken(hash: string): string | null {
  const token = hash.startsWith("#") ? hash.slice(1) : hash;
  return TOKEN.test(token) ? token : null;
}

interface Props {
  onJoined: () => void;
}

export function InviteScreen({ onJoined }: Props) {
  const [token] = useState(() => inviteToken(window.location.hash));
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const onAddress = onPasskeyAddress();

  // The token leaves the address bar at once: it is single use, and only this page needs it.
  useEffect(() => {
    if (window.location.hash) window.history.replaceState(null, "", window.location.pathname);
  }, []);

  const trimmed = name.trim();
  const nameOk = trimmed.length >= 1 && trimmed.length <= MAX_NAME;

  function join() {
    if (token === null || !nameOk) return;
    setBusy(true);
    setError(null);
    joinWithInvite(token, trimmed).then(
      () => {
        window.history.replaceState(null, "", "/");
        onJoined();
      },
      (failure: unknown) => {
        setError(joinProblem(failure));
        setBusy(false);
      },
    );
  }

  return (
    <div className="flex h-full items-center justify-center bg-canvas p-5">
      <main className="w-full max-w-md">
        <section aria-labelledby="invite-title" className="rounded-lg border border-line bg-panel p-6 shadow-panel">
          <div className="flex items-center gap-2.5">
            <BrandMark />
            <h1 id="invite-title" className="text-[19px] font-semibold tracking-[-0.015em] text-ink">
              Join Agent Zaaheen
            </h1>
          </div>
          {token === null ? (
            <p className={`mt-4 flex items-start gap-2 ${NOTE_WARN}`}>
              <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
              <span>This link is not a whole invite. Open the full link you were sent, or ask for a new one.</span>
            </p>
          ) : (
            <form
              className="mt-3 flex flex-col gap-3"
              onSubmit={(event) => {
                event.preventDefault();
                join();
              }}
            >
              <p className="text-[13.5px] text-body">
                You were invited to join. Choose the name your team will see, then make a passkey on this device
                with Windows Hello (your PIN, face or fingerprint). You'll use it each time you sign in.
              </p>
              <label>
                <span className={LABEL}>Your name</span>
                <input
                  value={name}
                  maxLength={MAX_NAME}
                  autoComplete="name"
                  onChange={(event) => {
                    setName(event.target.value);
                  }}
                  className={FIELD}
                />
              </label>
              {onAddress ? (
                <button type="submit" disabled={busy || !nameOk} className={`${BUTTON_PRIMARY} self-start px-4 py-2`}>
                  {busy ? <ScanFace className="size-4" aria-hidden="true" /> : <UserPlus className="size-4" aria-hidden="true" />}
                  {busy ? "Waiting for Windows Hello…" : "Join with Windows Hello"}
                </button>
              ) : (
                <p className={`flex items-start gap-2 ${NOTE_WARN}`}>
                  <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
                  <span>{PASSKEY_PROBLEM.wrong_address}</span>
                </p>
              )}
            </form>
          )}
          {error && (
            <p role="alert" className="mt-3 inline-flex items-start gap-1.5 text-[13px] text-alert">
              <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
              {error}
            </p>
          )}
        </section>
      </main>
    </div>
  );
}
