// The sign-in screen (ADR-SEC-010): one Windows Hello touch opens the dashboard. Shown when the
// dashboard asks for sign-in and this browser has none (never signed in, signed out, 3 hours idle,
// 12 hours reached, or the dashboard restarted). On a fresh install, with no passkey yet, "Set up
// Windows Hello" makes the first one here with no code (ADR-SEC-015); a lost one is replaced with the
// start-up code. Either way the new passkey signs in too.
import { ScanFace, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type PasskeyStatus } from "../api";
import { notDone } from "../outerSignIn";
import {
  PASSKEY_PROBLEM,
  PasskeyProblem,
  atSiteAddress,
  onPasskeyAddress,
  setUpFirstPasskey,
  setUpPasskey,
  signInWithPasskey,
} from "../passkey";
import { PasskeyPanel, SetUpNotice, setUpWithinADay } from "./PasskeyPanel";
import { BrandMark } from "./ui/BrandMark";
import { BUTTON_PRIMARY, NOTE_WARN } from "./ui/controlStyles";

const SIGN_IN_PROBLEM: Record<string, string> = {
  "session.sign_in_failed": "That passkey was not accepted, so you are not signed in. Try again.",
  "session.wait": "Too many tries that failed. Sign-in waits one minute; then try again.",
  "registry.no_passkey": "There is no passkey on this computer yet. Set up Windows Hello first.",
  "passkey.first_run_closed":
    "A passkey is already set up for Agent Zaaheen on this computer, so a new one can't be added here. Sign in with it instead.",
  "passkey.first_run_wait": "Too many tries that didn't work. Setting up waits one minute; then try again.",
  "passkey.not_local": "Windows Hello can only be set up from this computer, with the dashboard open at localhost.",
  "passkey.first_at_localhost":
    "The first passkey is set up on the computer the dashboard runs on, at localhost. Set it up there first.",
  "passkey.not_verified": "Windows Hello did not confirm it, so nothing was set up. Please try again.",
  "registry.store_unavailable": "Agent Zaaheen's database is not answering, so nothing could be set up. Is it running?",
  "session.store_unavailable": "The database is not answering, so sign-in can't be checked. Is it running?",
};

function explain(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && SIGN_IN_PROBLEM[code]) ?? notDone(code, "Sign-in did not work. Try again.");
}

interface Props {
  // Why the screen is showing: a sign-in that ended says so, a first visit does not.
  ended: boolean;
  onSignedIn: () => void;
}

export function SignInScreen({ ended, onSignedIn }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [passkey, setPasskey] = useState<PasskeyStatus | null>(null);
  // A passkey set up in the last day is named here too, so one nobody here made is seen (ADR-SEC-015).
  const [recent, setRecent] = useState(false);
  const onAddress = onPasskeyAddress();

  useEffect(() => {
    let live = true;
    api.passkey().then(
      (status) => {
        if (!live) return;
        setPasskey(status);
        setRecent(status.enrolled && setUpWithinADay(status));
      },
      () => {
        if (live) setPasskey(null);
      },
    );
    return () => {
      live = false;
    };
  }, []);

  function signIn() {
    setBusy(true);
    setError(null);
    signInWithPasskey().then(onSignedIn, (failure: unknown) => {
      setError(explain(failure));
      setBusy(false);
    });
  }

  function setUp(code: string) {
    setBusy(true);
    setError(null);
    setUpPasskey(code).then(onSignedIn, (failure: unknown) => {
      setError(explain(failure));
      setBusy(false);
    });
  }

  function setUpFirst() {
    setBusy(true);
    setError(null);
    setUpFirstPasskey().then(onSignedIn, (failure: unknown) => {
      setError(explain(failure));
      setBusy(false);
    });
  }

  // A fresh install: no passkey yet, so the first one is set up here with no code.
  const firstRun = passkey?.enrolled === false && passkey.first_run_open === true;

  const port = window.location.port ? `:${window.location.port}` : "";
  return (
    <div className="flex h-full items-center justify-center bg-canvas p-5">
      <main className="w-full max-w-md space-y-3">
        <section aria-labelledby="sign-in-title" className="rounded-lg border border-line bg-panel p-6 shadow-panel">
          <div className="flex items-center gap-2.5">
            <BrandMark />
            <h1 id="sign-in-title" className="text-[19px] font-semibold tracking-[-0.015em] text-ink">
              Sign in to Agent Zaaheen
            </h1>
          </div>
          <p className="mt-2.5 text-[13.5px] text-body">
            {firstRun
              ? "Welcome. Set up Windows Hello (your PIN, face or fingerprint) to keep Agent Zaaheen yours. You'll use it each time you sign in."
              : ended
                ? "You were signed out: after 3 hours with nothing done, after 12 hours, by Sign out, or because the dashboard restarted."
                : "Confirm it's you with Windows Hello to open the dashboard."}
          </p>
          {atSiteAddress() && (
            <p className="mt-2 text-[13px] text-muted">
              Sign in at {window.location.hostname} with a passkey made here. A passkey made at localhost doesn&apos;t
              work at this address.
            </p>
          )}
          {onAddress && firstRun ? (
            <button type="button" onClick={setUpFirst} disabled={busy} className={`${BUTTON_PRIMARY} mt-4 px-4 py-2`}>
              <ScanFace className="size-4" aria-hidden="true" />
              {busy ? "Waiting for Windows Hello…" : "Set up Windows Hello"}
            </button>
          ) : onAddress ? (
            <button
              type="button"
              onClick={signIn}
              disabled={busy || passkey?.enrolled === false}
              className={`${BUTTON_PRIMARY} mt-4 px-4 py-2`}
            >
              <ScanFace className="size-4" aria-hidden="true" />
              {busy ? "Waiting for Windows Hello…" : "Sign in with Windows Hello"}
            </button>
          ) : (
            <p className={`mt-4 flex items-start gap-2 ${NOTE_WARN}`}>
              <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
              <span>
                Sign-in only works at{" "}
                <a className="font-medium text-brand-ink underline underline-offset-3" href={`http://localhost${port}/`}>
                  http://localhost{port}
                </a>
                . Open the dashboard there.
              </span>
            </p>
          )}
          {recent && passkey?.set_up_at && (
            <div className="mt-3">
              <SetUpNotice at={passkey.set_up_at} />
            </div>
          )}
          {error && (
            <p role="alert" className="mt-3 inline-flex items-start gap-1.5 text-[13px] text-alert">
              <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
              {error}
            </p>
          )}
        </section>
        {onAddress && passkey && !firstRun && (passkey.enrolment_open || !passkey.enrolled) && (
          <PasskeyPanel status={passkey} onAddress busy={busy} onSetUp={setUp} />
        )}
      </main>
    </div>
  );
}
