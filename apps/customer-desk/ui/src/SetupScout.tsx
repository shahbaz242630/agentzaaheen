// Step 2: the scout. It really runs: its state and the names of the files come from the server.
import { Building2, Compass, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { NOTE_WARN } from "../../../dashboard/src/components/ui/controlStyles";
import { isLimit, LIMIT_WORDS, type SetupState } from "./setupApi";
import { type Act, Body, Foot } from "./SetupFrame";
import { Connected, Files, Going, Thin, Thing } from "./SetupParts";
import { useScripted } from "./scripted";
import { useCalm } from "./useCalm";

const EACH_MS = 1800; // a file, then the next one
const LONG_MS = 45_000;

interface Props {
  scout: SetupState["scout"];
  documents: readonly string[];
  fresh: boolean; // what the scout found is about what was brought last
  back: boolean;
  busy: string | null; // the step being done
  lost: boolean; // its state cannot be read right now
  problem: string | null;
  onBack: () => void;
  onStart: () => void;
  onAgain: () => void;
  onReport: () => void;
  onByHand: () => void; // the way on when the scout cannot finish
}

export function Scout({ scout, documents, fresh, back, busy, lost, problem, onBack, onStart, onAgain, onReport, onByHand }: Props) {
  const state = scout.state === "working" || fresh ? scout.state : "idle";
  const working = state === "working";
  const limit = state === "failed" && isLimit(scout.error);
  const starting = busy === "scout";
  const stopped = state === "failed" || (state === "idle" && problem === LIMIT_WORDS);
  const start: Act = { label: starting ? "Starting…" : "Start the scout", busy: starting, onClick: onStart };
  const main: Act = {
    idle: start,
    working: { label: "Reading…", busy: true, off: true, onClick: () => undefined },
    done: { label: "See the report", onClick: onReport },
    failed: { label: starting ? "Starting…" : "Try again", busy: starting, onClick: onAgain },
  }[state];
  const title = {
    idle: "Your sample business is connected",
    working: "The scout is reading",
    done: "The scout has finished",
    failed: "The scout did not finish",
  }[state];

  const scripted = useScripted(); // then the bar over the page says so, and this step too
  const calm = useCalm();
  const [begun] = useState(state); // what was so when the judge came needs no movement
  const at = useTurn(working, documents.length);
  return (
    <>
      <Body
        icon={Compass}
        title={title}
        note={scripted ? "Scripted answers" : "This step is real"}
        lead={
          <span role="status">
            {state === "idle" && "Now the scout reads these files and finds out where agents can help."}
            {working && <Waiting />}
            {state === "done" && "It read every file and wrote its report. Next, you choose the team."}
            {state === "failed" && "Nothing was changed. You can try again, or choose the team yourself."}
          </span>
        }
        from={back ? "back" : "here"}
        explain={[
          scripted
            ? "Here the scout's answer is scripted. In the judges' demo a real AI model reads these files."
            : "This step is real: the demo's AI model reads these files, not a recording.",
          "For each thing it says, it must copy the words it rests on. Our code looks them up in the file.",
          "What it cannot show is thrown away, so a guess never becomes advice.",
        ]}
      >
        {state === "failed" && (
          <p className={`${NOTE_WARN} mb-4 flex items-start gap-2`}>
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
            {limit ? LIMIT_WORDS : "The AI model did not give an answer we could check, or it did not answer in time."}
          </p>
        )}
        <Thing
          icon={Building2}
          name="Desert Rose Trading"
          text={documents.length === 1 ? "1 file" : `${documents.length} files`}
          state={<Connected still={begun !== "idle" || back} />}
          line={working ? <Going /> : <Thin done={state === "done" ? 1 : 0} className="duration-300 ease-out-soft" />}
        >
          <Files
            label="The files it reads"
            documents={documents}
            stateOf={(n) => (state === "done" ? "here" : !working ? "waits" : calm || n === at ? "reading" : "next")}
            drawn={begun === "done" ? "still" : "turns"}
          />
        </Thing>
        {lost && (
          <p role="status" className="mt-4 text-[13px] text-warn">
            The connection was lost. Trying again by itself; the scout goes on reading.
          </p>
        )}
      </Body>
      <Foot
        back={onBack}
        locked={busy !== null}
        problem={problem}
        main={main}
        other={stopped ? { label: busy === "hand" ? "One moment…" : "Choose the team myself", busy: busy === "hand", onClick: onByHand } : undefined}
      />
    </>
  );
}

function Waiting() {
  const [long, setLong] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => {
      setLong(true);
    }, LONG_MS);
    return () => {
      clearTimeout(timer);
    };
  }, []);
  return long ? "Still reading. Now and then this takes a minute or two." : "It goes through all the files. This usually takes about ten seconds.";
}

// Which file's lines are lit while the scout works. The ticks come only when the server says that it has finished.
function useTurn(working: boolean, files: number): number {
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => {
      setTurn((before) => before + 1);
    }, EACH_MS);
    return () => {
      clearInterval(timer);
    };
  }, [working]);
  return files === 0 ? 0 : turn % files;
}
