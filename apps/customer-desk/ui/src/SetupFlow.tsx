// The set-up a judge walks through: one page, and each step replaces the last inside it.
import "./setup.css";

import { useCallback, useEffect, useRef, useState } from "react";

import { type Choice, problemOf, readSetup, Refused, type SetupState, SignedOut, steps } from "./setupApi";
import { Bring } from "./SetupBring";
import { Line, Top } from "./SetupFrame";
import { Pillars } from "./SetupPillars";
import { type At, keepPlace, placeOf } from "./setupPlace";
import { Scout } from "./SetupScout";
import { Team } from "./SetupTeam";
import { Welcome } from "./SetupWelcome";

const LOOK_MS = 1000;

interface Props {
  first: SetupState;
  onDone: () => void;
  onSignedOut: () => void;
}

export function SetupFlow({ first, onDone, onSignedOut }: Props) {
  const [setup, setSetup] = useState(first);
  const [place, setPlace] = useState(() => placeOf(first));
  const [back, setBack] = useState(false);
  const [part, setPart] = useState(0); // of the pretend upload
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [lost, setLost] = useState(false);
  const locked = useRef(false); // the second of two quick clicks comes before the page has drawn again

  const { at, choice } = place;
  const change = useCallback((next: { at?: At; choice?: Choice }, backwards = false) => {
    setProblem(null);
    setBack(backwards);
    setPart(0);
    setPlace((before) => ({ ...before, ...next }));
  }, []);
  useEffect(() => {
    keepPlace(place);
  }, [place]);

  // While the scout works its state is read again and again; a lost connection comes back by itself.
  const working = setup.scout.state === "working";
  useEffect(() => {
    if (!working) return;
    let timer: number | undefined;
    let live = true;
    const look = async () => {
      try {
        const next = await readSetup();
        if (!live) return;
        setLost(false);
        setSetup(next);
      } catch (error) {
        if (!live) return;
        if (error instanceof SignedOut) {
          onSignedOut();
          return;
        }
        setLost(true);
      }
      timer = window.setTimeout(() => void look(), LOOK_MS);
    };
    timer = window.setTimeout(() => void look(), LOOK_MS);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [working, onSignedOut]);

  // One step at the server, then the set-up as it is now. False when it did not happen.
  async function act(name: string, work: () => Promise<void>, last = false): Promise<boolean> {
    if (locked.current) return false;
    locked.current = true;
    setBusy(name);
    setProblem(null);
    try {
      await work();
      if (last) onDone();
      else setSetup(await readSetup());
      return true;
    } catch (error) {
      if (error instanceof SignedOut) onSignedOut();
      else setProblem(problemOf(error));
      return false;
    } finally {
      locked.current = false;
      setBusy(null);
    }
  }

  const begin = async () => {
    try {
      await steps.start(choice);
    } catch (error) {
      if (!(error instanceof Refused && error.code === "run.busy")) throw error; // it reads already: watch it
    }
  };
  const { brought, scout, pillars } = setup;
  const fresh = brought !== null && brought.what === choice.what && brought.how === choice.how;
  const connected = pillars.filter((one) => one.connected !== null).length;
  const parts: Record<At, number> = {
    welcome: 0,
    bring: part,
    scout: scout.state === "done" && fresh ? 1 : working ? 0.5 : 0,
    team: 0.5,
    connect: pillars.length === 0 ? 1 : connected / pillars.length,
  };
  const brings = useCallback(() => {
    change({ at: "scout" });
  }, [change]);

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-canvas">
      {at !== "welcome" && <Top busy={busy === "skip"} off={busy !== null} onSkip={at === "connect" && connected === pillars.length ? null : () => void act("skip", steps.skip, true)} />}
      {at !== "welcome" && <Line at={at} part={parts[at]} />}
      {at === "welcome" && (
        <Welcome
          busy={busy !== null}
          skipping={busy === "skip"}
          problem={problem}
          onSkip={() => void act("skip", steps.skip, true)}
          onStart={() => {
            if (busy === null) change({ at: "bring" });
          }}
        />
      )}
      {at !== "welcome" && (
        // One window for all steps: it stays, and what is in it changes.
        <main className="setup-window">
          {at === "bring" && (
            <Bring
              choice={choice}
              documents={setup.documents}
              back={back}
              onPart={setPart}
              onPick={(next) => {
                change({ choice: next });
              }}
              onBack={() => {
                change({ at: "welcome" }, true);
              }}
              onBrought={brings}
            />
          )}
          {at === "scout" && (
            <Scout
              key={working ? "working" : scout.state}
              scout={scout}
              documents={setup.documents}
              fresh={fresh}
              back={back}
              busy={busy === "scout"}
              lost={lost && working}
              problem={problem}
              onBack={() => {
                change({ at: "bring" }, true);
              }}
              onStart={() => void act("scout", begin)}
              onAgain={() => void act("scout", steps.lookAgain)}
              onReport={() => {
                change({ at: "team" });
              }}
            />
          )}
          {at === "team" && (
            <Team
              setup={setup}
              back={back}
              busy={busy === "team"}
              problem={problem}
              onBack={() => {
                change({ at: "scout" }, true);
              }}
              onApprove={(areas) => {
                void act("team", () => steps.team(areas)).then((done) => {
                  if (done) change({ at: "connect" });
                });
              }}
            />
          )}
          {at === "connect" && (
            <Pillars
              pillars={pillars}
              back={back}
              busy={busy}
              problem={problem}
              onOpen={() => {
                setProblem(null);
              }}
              onBack={() => {
                change({ at: "team" }, true);
              }}
              onConnect={(pillar, option) => act("connect", () => steps.connect(pillar, option))}
              onRest={() => void act("rest", steps.connectRest)}
              onFinish={() => void act("finish", steps.finish, true)}
            />
          )}
        </main>
      )}
      {at !== "welcome" && <div className="h-5 shrink-0 max-[859.98px]:h-3" />}
    </div>
  );
}
