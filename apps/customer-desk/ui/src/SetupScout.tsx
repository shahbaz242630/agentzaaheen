// Step 2: the scout. It really runs: its state and the names of the files come from the server.
import { Check, CircleCheck, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { NOTE_WARN } from "../../../dashboard/src/components/ui/controlStyles";
import { StateTag } from "../../../dashboard/src/components/ui/StateTag";
import { isLimit, LIMIT_WORDS, type SetupState } from "./setupApi";
import { type Act, Body, Foot } from "./SetupFrame";
import { useCalm } from "./useCalm";

const EACH_MS = 3000; // twice down a page, then the next one
const LONG_MS = 45_000;
const LINES = ["w-11/12", "w-4/5", "w-full", "w-3/5", "w-10/12", "w-2/3"];

interface Props {
  scout: SetupState["scout"];
  documents: readonly string[];
  fresh: boolean; // what the scout found is about what was brought last
  back: boolean;
  busy: boolean;
  lost: boolean; // its state cannot be read right now
  problem: string | null;
  onBack: () => void;
  onStart: () => void;
  onAgain: () => void;
  onReport: () => void;
}

export function Scout({ scout, documents, fresh, back, busy, lost, problem, onBack, onStart, onAgain, onReport }: Props) {
  const state = scout.state === "working" || fresh ? scout.state : "idle";
  const working = state === "working";
  const limit = state === "failed" && isLimit(scout.error);
  const start: Act = { label: busy ? "Starting…" : "Start the scout", busy, onClick: onStart };
  const main: Act = {
    idle: start,
    working: { label: "Reading…", busy: true, off: true, onClick: () => undefined },
    done: { label: "See the report", onClick: onReport },
    failed: { label: busy ? "Starting…" : "Try again", busy, onClick: onAgain },
  }[state];
  const title = {
    idle: "Your sample business is connected",
    working: "The scout is reading",
    done: "The scout has finished",
    failed: "The scout did not finish",
  }[state];

  return (
    <>
      <Body
        title={title}
        lead={
          <span role="status">
            {state === "idle" && "Now the scout reads these files and finds out where agents can help."}
            {working && <Waiting />}
            {state === "done" && "It read every file and wrote its report. Next, you choose the team."}
            {state === "failed" && "Nothing was changed. You can try again, or skip and get a ready team."}
          </span>
        }
        back={back}
        explain={[
          "This step is real: the demo's AI model reads these files, not a recording.",
          "For each thing it says, it must copy the words it rests on. Our code looks them up in the file.",
          "What it cannot show is thrown away, so a guess never becomes advice.",
        ]}
      >
        {state === "idle" && (
          <p className="mb-3 flex flex-wrap items-center gap-2 text-[13.5px] font-medium text-ink">
            Desert Rose Trading
            <StateTag tone="ok" icon={CircleCheck} className="setup-land">
              Sample connected
            </StateTag>
          </p>
        )}
        {state === "failed" && (
          <p className={`${NOTE_WARN} mb-4 flex items-start gap-2`}>
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
            {limit ? LIMIT_WORDS : "The AI model did not give an answer we could check, or it did not answer in time."}
          </p>
        )}
        <Sheets documents={documents} working={working} done={state === "done"} />
        {lost && (
          <p role="status" className="mt-4 text-[13px] text-warn">
            The connection was lost. Trying again by itself; the scout goes on reading.
          </p>
        )}
      </Body>
      <Foot back={onBack} locked={busy} problem={problem} main={main} />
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
  return long ? "Still reading. Now and then this takes a minute or two." : "It goes through all the files. This usually takes about half a minute.";
}

// Each file as a small page. While the scout works, a line goes down one page after the other; the ticks come only
// when the server says that it has finished.
function Sheets({ documents, working, done }: { documents: readonly string[]; working: boolean; done: boolean }) {
  const calm = useCalm();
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
  const at = documents.length === 0 ? 0 : turn % documents.length;
  return (
    <ul aria-label="The files it reads" className="grid grid-cols-2 gap-3 min-[640px]:grid-cols-4">
      {documents.map((name, n) => {
        const read = working && (calm || n === at);
        return (
          <li
            key={name}
            className={`rounded-lg border bg-panel p-3 shadow-panel transition-colors duration-300 ${read ? "border-brand" : "border-line"}`}
          >
            <span className="setup-sheet relative block overflow-hidden rounded-sm bg-well px-2.5 py-2.5" aria-hidden="true">
              {LINES.map((width, line) => (
                <span
                  key={width}
                  className={`mb-[7px] block h-[5px] min-[1280px]:mb-[11px] min-[1280px]:h-1.5 rounded-full transition-colors duration-300 ${LINES[(line + n * 2) % LINES.length] ?? width} ${read ? "bg-brand/35" : "bg-line"}`}
                />
              ))}
              {read && <span className="setup-line absolute inset-x-0 top-1 h-0.5 bg-brand" />}
              {done && (
                <span className="absolute inset-0 grid place-items-center bg-well/70">
                  <span
                    className="setup-land grid size-8 place-items-center rounded-full border border-ok-line bg-panel text-ok"
                    style={{ animationDelay: `${n * 90}ms` }}
                  >
                    <Check className="size-4" strokeWidth={2.4} />
                  </span>
                </span>
              )}
            </span>
            <span className="mt-2.5 block font-mono text-[12px] leading-snug wrap-anywhere text-ink">{name}</span>
          </li>
        );
      })}
    </ul>
  );
}
