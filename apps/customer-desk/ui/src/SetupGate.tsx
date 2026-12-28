// Stands where the app would until the set-up is finished. The app is mounted only then, so it opens freshly read.
import { type ReactNode, useCallback, useEffect, useState } from "react";

import { BrandMark } from "../../../dashboard/src/components/ui/BrandMark";
import { BUTTON_PRIMARY } from "../../../dashboard/src/components/ui/controlStyles";
import { endSession, setSettingUp, setSignedIn, useSignedIn } from "./signedIn";
import { isSignedIn, readSetup, type SetupState, SignedOut } from "./setupApi";
import { forgetPlace } from "./setupPlace";
import { SetupFlow } from "./SetupFlow";

type Door =
  | { at: "asking" }
  | { at: "lost" }
  | { at: "signed_out" } // the app shows its sign-in
  | { at: "setup"; setup: SetupState }
  | { at: "app" };

export function SetupGate({ children }: { children: ReactNode }) {
  const signedIn = useSignedIn();
  const [door, setDoor] = useState<Door>({ at: "asking" });

  const ask = useCallback(() => {
    const read = async () => {
      if (!(await isSignedIn())) throw new SignedOut();
      return readSetup();
    };
    read().then(
      (setup) => {
        const open = setup.stage === "workspace";
        setSettingUp(!open);
        setSignedIn(true);
        setDoor(open ? { at: "app" } : { at: "setup", setup });
      },
      (error: unknown) => {
        const out = error instanceof SignedOut;
        if (out) setSignedIn(false);
        setDoor({ at: out ? "signed_out" : "lost" });
      },
    );
  }, []);

  useEffect(ask, [ask]);

  // Signed in at the app's own screen: the set-up is asked for before the dashboard may show.
  const justIn = door.at === "signed_out" && signedIn;
  useEffect(() => {
    if (justIn) ask();
  }, [justIn, ask]);
  // Signed out of the dashboard: the next sign-in is a fresh demo, with its set-up.
  if (door.at === "app" && !signedIn) setDoor({ at: "signed_out" });

  if (door.at === "app" || (door.at === "signed_out" && !signedIn)) return children;
  if (door.at === "setup") {
    return (
      <SetupFlow
        first={door.setup}
        onDone={() => {
          forgetPlace();
          setSettingUp(false);
          setDoor({ at: "app" });
        }}
        onSignedOut={() => {
          endSession();
          setDoor({ at: "signed_out" });
        }}
      />
    );
  }
  return (
    <main className="grid min-h-0 flex-1 place-items-center p-5 text-center">
      {door.at === "lost" ? (
        <div>
          <p role="alert" className="text-[14px] text-body">
            The demo could not be reached. Please check your connection.
          </p>
          <button
            type="button"
            className={`${BUTTON_PRIMARY} mt-4 min-h-10`}
            onClick={() => {
              setDoor({ at: "asking" });
              ask();
            }}
          >
            Try again
          </button>
        </div>
      ) : (
        // Painted at once, not after a pause: a preview tool takes its picture here, before the server has answered.
        <div>
          <p className="flex items-center justify-center gap-3 text-[30px] font-semibold tracking-[-0.02em] text-ink">
            <BrandMark className="size-12" />
            Agent Zaaheen
          </p>
          <p className="mt-3 text-[15px] text-body">A team of AI agents for your business.</p>
          <p className="mt-1 text-[15px] text-body">Nothing goes out without your approval.</p>
          <p role="status" className="setup-late mt-5 text-[13px] text-muted">
            Opening your demo…
          </p>
        </div>
      )}
    </main>
  );
}
