// The window on the welcome page. It plays one scene after the other: what comes in, the agent at work, the Board's
// check, and where a person decides, the button. Every scene takes the same time; the line under its tab shows it.
import "./welcome.css";

import { Bot, Check } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";

import { BrandMark } from "../../../dashboard/src/components/ui/BrandMark";
import { useCalm } from "./useCalm";
import { SCENES, type Scene } from "./welcomeScenes";

const EACH_MS = 6000;
const AFTER_YES_MS = 1600;
const TICK_MS = 50;
const SLOW_MS = 200; // a computer that was busy goes on where it was, and no part is jumped over
// When the parts come: the first line, the agent, its words, the second line, the Board, the end.
const PARTS_MS = [450, 600, 1250, 1850, 2000, 2350] as const;
const ALL = PARTS_MS.length;

type Time = "runs" | "waits" | "over"; // it waits while somebody is on the button

export function WelcomeShow() {
  const [at, setAt] = useState(0);
  const [round, setRound] = useState(0); // the same tab again starts it again
  const [time, setTime] = useState<Time>("runs");
  const calm = useCalm();
  const tabs = useRef<HTMLDivElement>(null);

  const go = (next: number) => {
    setAt((next + SCENES.length) % SCENES.length);
    setRound((n) => n + 1);
    setTime("runs");
  };
  const keys = (event: KeyboardEvent) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (step === undefined) return;
    event.preventDefault();
    const next = (at + step + SCENES.length) % SCENES.length;
    go(next);
    tabs.current?.querySelectorAll("button")[next]?.focus();
  };
  // On a phone the tabs are wider than the screen: the present one comes into sight, and nothing else moves.
  useEffect(() => {
    const row = tabs.current;
    const tab = row?.querySelectorAll("button")[at];
    if (row != null && tab !== undefined && row.scrollWidth > row.clientWidth) row.scrollTo({ left: tab.offsetLeft - 16, behavior: calm ? "auto" : "smooth" });
  }, [at, calm]);

  const scene = SCENES[at];
  if (scene === undefined) return null;
  return (
    <div className="w-show">
      <div ref={tabs} role="tablist" aria-label="What the agents look after" className="w-tabs" onKeyDown={keys}>
        {SCENES.map((one, n) => (
          <button key={one.tab} type="button" role="tab" id={`w-tab-${String(n)}`} aria-controls="w-window" aria-selected={n === at} tabIndex={n === at ? 0 : -1} onClick={() => { go(n); }}>
            {one.tab}
          </button>
        ))}
        <Marker row={tabs} at={at}>{!calm && time !== "over" && <i key={round} style={{ animationDuration: `${String(EACH_MS)}ms`, animationPlayState: time === "waits" ? "paused" : "running" }} />}</Marker>
      </div>
      <Play key={round} scene={scene} at={at} calm={calm} time={time} onTime={setTime} onEnd={() => { go(at + 1); }} />
    </div>
  );
}

// The line under the present tab. It slides, so the eye follows to the next one, and fills as the time goes by.
function Marker({ row, at, children }: { row: { current: HTMLDivElement | null }; at: number; children: ReactNode }) {
  const [place, setPlace] = useState({ left: 0, width: 0 });
  useLayoutEffect(() => {
    const box = row.current;
    if (box === null) return;
    const look = () => {
      const tab = box.querySelectorAll("button")[at];
      if (tab !== undefined) setPlace({ left: tab.offsetLeft, width: tab.offsetWidth });
    };
    look();
    const sized = new ResizeObserver(look);
    sized.observe(box);
    for (const tab of box.querySelectorAll("button")) sized.observe(tab); // the font may come later
    return () => {
      sized.disconnect();
    };
  }, [row, at]);
  return <span className="w-mark" aria-hidden="true" style={{ transform: `translateX(${String(place.left)}px) scaleX(${String(place.width / 100)})` }}>{children}</span>;
}

interface PlayProps {
  scene: Scene;
  at: number;
  calm: boolean;
  time: Time;
  onTime: (time: Time) => void;
  onEnd: () => void;
}

function Play({ scene, at, calm, time, onTime, onEnd }: PlayProps) {
  const [part, setPart] = useState(calm ? ALL : 0);
  const [said, setSaid] = useState(false);
  const held = time === "waits";
  const hold = (on: boolean) => {
    if (!said) onTime(on ? "waits" : "runs");
  };
  const spent = useRef(0);
  const ending = useRef(onEnd);
  useEffect(() => {
    ending.current = onEnd;
  });

  useEffect(() => {
    if (calm) return; // then the visitor turns the pages alone
    let last = performance.now();
    const timer = window.setInterval(() => {
      const now = performance.now();
      if (!held && !document.hidden) spent.current += Math.min(now - last, SLOW_MS);
      last = now;
      setPart(PARTS_MS.filter((ms) => spent.current >= ms).length);
      if (spent.current < EACH_MS) return;
      window.clearInterval(timer);
      ending.current();
    }, TICK_MS);
    return () => {
      window.clearInterval(timer);
    };
  }, [calm, held]);

  const { ask, from, agent } = scene;
  const Icon = scene.icon;
  const From = from.icon;
  return (
    <div role="tabpanel" id="w-window" aria-labelledby={`w-tab-${String(at)}`} className="w-window">
      <div className="w-head">
        <Icon aria-hidden="true" />
        <span>{scene.tab}</span>
        <span>{scene.about}</span>
      </div>
      <div className="w-body">
        <Row pic={<From aria-hidden="true" />} who={from.who} note={from.note} shown line={part >= 1}>
          {from.shows(said)}
        </Row>
        <Row pic={<Bot aria-hidden="true" />} kind="agent" who={agent.who} note="agent" shown={part >= 2} line={part >= 4}>
          <div className="w-says" data-busy={part < 3}>
            <p>{agent.says}</p>
            <span aria-hidden="true">
              <i />
              <i />
            </span>
          </div>
        </Row>
        <Row pic={<BrandMark />} kind="board" who="The Board" note={<Check className="w-tick" aria-hidden="true" />} shown={part >= 5}>
          <p>{scene.board}</p>
        </Row>
      </div>
      <div className="w-end" data-shown={part >= 6}>
        <span aria-live={said ? "polite" : "off"}>{said ? ask?.done : scene.end}</span>
        {ask !== undefined && (
          <button
            type="button"
            aria-disabled={said}
            onPointerEnter={(event) => { if (event.pointerType === "mouse") hold(true); }}
            onPointerLeave={() => { hold(false); }}
            onFocus={(event) => { if (event.currentTarget.matches(":focus-visible")) hold(true); }}
            onBlur={() => { hold(false); }}
            onClick={() => {
              if (said) return;
              setSaid(true);
              onTime("over");
              spent.current = EACH_MS - AFTER_YES_MS;
            }}
          >
            {said && <Check aria-hidden="true" />}
            {said ? "Done" : ask.button}
          </button>
        )}
      </div>
    </div>
  );
}

interface RowProps {
  pic: ReactNode;
  kind?: "agent" | "board";
  who: string;
  note: ReactNode;
  shown: boolean;
  line?: boolean; // on to the next one
  children: ReactNode;
}

function Row({ pic, kind, who, note, shown, line = false, children }: RowProps) {
  return (
    <div className="w-row" data-shown={shown} data-line={line}>
      <span className="w-pic" data-kind={kind}>
        {pic}
      </span>
      <div>
        <div className="w-who">
          {who} <small>{note}</small>
        </div>
        <div className="w-text">{children}</div>
      </div>
    </div>
  );
}
