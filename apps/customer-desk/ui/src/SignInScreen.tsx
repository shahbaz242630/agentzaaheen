// The demo's sign-in: the user name and password a judge was given, instead of a passkey.
import { TriangleAlert } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";

import { BrandMark } from "../../../dashboard/src/components/ui/BrandMark";
import { BUTTON_PRIMARY, FIELD } from "../../../dashboard/src/components/ui/controlStyles";
import { restartGuide } from "./guideState";
import { forgetPlaces } from "./places";
import { forgetPlace } from "./setupPlace";
import { setSignedIn, useEnded } from "./signedIn";

const PROBLEM: Record<string, string> = {
  "login.wrong": "That user name or password is not right. Please check both.",
  "login.wait": "Too many tries. Please wait ten minutes, then try again.",
  "login.many": "This network has opened many demos today. Please try again tomorrow.",
  "login.full": "The demo is full right now. Please try again in a few minutes.",
};
const BOX = `${FIELD} mt-1.5 min-h-11`;

interface Props {
  ended: boolean;
  onSignedIn: () => void;
}

export function SignInScreen({ ended, onSignedIn }: Props) {
  const endedInSetup = useEnded();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setSignedIn(false);
  }, []);

  async function signIn(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const ask = () =>
        fetch("/api/session", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AgentZaaheen-Request": "1" },
          body: JSON.stringify({ username: username.trim(), password }),
        });
      let response = await ask();
      // 503: many people of one office signed in at the same moment. A little later there is room.
      for (let again = 0; response.status === 503 && again < 3; again += 1) {
        await new Promise((resolve) => setTimeout(resolve, 400 + Math.random() * 1200));
        response = await ask();
      }
      if (response.ok) {
        restartGuide(); // a fresh demo
        forgetPlace();
        forgetPlaces();
        setSignedIn(true);
        onSignedIn();
        return;
      }
      const { detail } = (await response.json()) as { detail?: string };
      setError(PROBLEM[detail ?? ""] ?? "Sign-in did not work. Please try again.");
    } catch {
      setError("The demo could not be reached. Please check your connection and try again.");
    }
    setBusy(false);
  }

  return (
    <div className="flex min-h-full items-center justify-center bg-canvas p-5">
      <main className="w-full max-w-md rounded-lg border border-line bg-panel p-6 shadow-panel">
        <div className="flex items-center gap-2.5">
          <BrandMark />
          <h1 className="text-[19px] font-semibold tracking-[-0.015em] text-ink">Sign in to Agent Zaaheen</h1>
        </div>
        <p className="mt-2.5 text-[13.5px] text-body">
          {ended || endedInSetup
            ? "Your demo has ended. Sign in again for a fresh one."
            : "Set up a made-up business in a few clicks and give it a team of AI agents. Use the user name and password you were given: you get a demo of your own, also when others are signed in."}
        </p>
        <form
          className="mt-4 space-y-3"
          onSubmit={(event) => {
            void signIn(event);
          }}
        >
          <label className="block text-[13px] font-medium text-ink">
            User name
            <input className={BOX} autoComplete="username" required value={username} onChange={(e) => { setUsername(e.target.value); }} />
          </label>
          <label className="block text-[13px] font-medium text-ink">
            Password
            <input className={BOX} type="password" autoComplete="current-password" required value={password} onChange={(e) => { setPassword(e.target.value); }} />
          </label>
          <button type="submit" disabled={busy} className={`${BUTTON_PRIMARY} min-h-11 w-full`}>
            {busy ? "Opening your demo…" : "Sign in"}
          </button>
        </form>
        {error !== null && (
          <p role="alert" className="mt-3 flex items-start gap-1.5 text-[13px] text-alert">
            <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
            {error}
          </p>
        )}
      </main>
    </div>
  );
}
