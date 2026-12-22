// Standby (ADR-047): a restored or practice copy shows its dashboard and checks, but reads no mailbox, sends
// nothing and runs no timed job, so it can run next to the live copy. This banner says so at the top of every
// page; the owner presses Go live and confirms with their own passkey, and it goes live at once (no restart).
// Nothing shows on a live copy.
import { CircleCheck, CirclePause, Rocket, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type Standby } from "../api";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { BUTTON_PRIMARY, NOTE_PLAIN, NOTE_WARN } from "./ui/controlStyles";

// What each refusal means, in plain words.
const PROBLEM: Record<string, string> = {
  "standby.not_allowed": "Only the owner can take this copy out of standby, with their own passkey.",
  "standby.passkey_failed": "Your passkey did not confirm it, so this copy stays in standby. Please try again.",
  "standby.already_live": "This copy is already live.",
  "standby.store_unavailable": "The database did not answer. Try again in a moment.",
};

function explain(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code !== null ? PROBLEM[code] : undefined) ?? notDone(code);
}

export function StandbyBanner() {
  const [found, setFound] = useState<Standby | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [wentLive, setWentLive] = useState(false);

  useEffect(() => {
    let live = true;
    api.standby().then(
      (now) => {
        if (live) setFound(now);
      },
      () => {
        // No banner: a copy that cannot say is treated as it says on its own start-up line.
      },
    );
    return () => {
      live = false;
    };
  }, []);

  if (wentLive) {
    return (
      <p role="status" className={`mb-4 flex items-start gap-2 ${NOTE_PLAIN}`}>
        <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
        This copy is live now: it reads the mailboxes, sends alerts and runs its timed jobs.
      </p>
    );
  }
  if (found?.standby !== true) return null;

  function goLive() {
    setBusy(true);
    setProblem(null);
    withPasskeyIfNeeded(
      () => api.goLive(),
      () => api.goLiveOptions(),
      (credential) => api.goLive(credential),
    ).then(
      (now) => {
        setFound(now);
        setWentLive(!now.standby);
        setBusy(false);
      },
      (failure: unknown) => {
        setProblem(explain(failure));
        setBusy(false);
      },
    );
  }

  return (
    <section aria-label="Standby" className={`mb-4 flex flex-col gap-2 ${NOTE_WARN}`}>
      <div className="flex flex-wrap items-center gap-3">
        <CirclePause className="size-5 shrink-0 text-warn" aria-hidden="true" />
        <p className="min-w-0 flex-1">
          <strong>This copy is in standby:</strong> it reads no mail and sends nothing.
        </p>
        {found.may_go_live && (
          <button type="button" disabled={busy} onClick={goLive} className={BUTTON_PRIMARY}>
            <Rocket className="size-4" aria-hidden="true" />
            Go live
          </button>
        )}
      </div>
      <p className="text-[12.5px] text-body">
        Its pages and checks work, but no timed job runs. Switch any other copy off first, so only one reads your
        mail.{" "}
        {found.may_go_live
          ? "Go live asks for your passkey, then this copy takes over at once."
          : "Only the owner can take it out of standby."}
      </p>
      {problem !== null && (
        <p role="alert" className="flex items-start gap-2 text-[13px] text-ink">
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
          {problem}
        </p>
      )}
    </section>
  );
}
