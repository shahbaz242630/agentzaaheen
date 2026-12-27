// One project's page, read again when an agent got further or the owner did something (./live). A new copy loads out
// of sight. Then its head (the counts) takes over at once; its panel does too, but after a step of the owner a
// moment later, so what the page said about that step can be read (on the Email tab, where it offers Undo, when
// another tab is opened). While somebody writes or answers a question the panel waits. The Proposals tab needs no
// new panel at all: its parts read again in place (useFresh, words.mjs), so a lesson shows at once and the message stays.
// A copy that was read before the owner's newest change never takes over: it is thrown away and another one loads.
import { type ComponentProps, useEffect, useRef, useState } from "react";

import { api, type ProjectDetail } from "../../../dashboard/src/api";
import { WorkspaceView as RealWorkspaceView } from "../../../dashboard/src/components/WorkspaceView";
import { changing, ownChanges, type Rounds, useRounds } from "./live";

export * from "../../../dashboard/src/components/WorkspaceView";

const LOADS_MS = 900; // the new copy's own reads
const AGAIN_MS = 1500;
const CHANGE_MS = 300; // the owner's change is on its way: look again when it is done
const TO_READ_MS = 5000;

interface Copy {
  id: number;
  detail: ProjectDetail;
  asOf: number; // the owner's changes when it was read
}

// Whether a new panel would take something away: words being typed, or an open question.
function inUse(box: HTMLElement | null): boolean {
  if (document.querySelector("dialog[open]") !== null) return true;
  if (box === null) return false;
  if (box.contains(document.activeElement) && document.activeElement?.matches("input, textarea, select")) return true;
  return [...box.querySelectorAll("textarea")].some((field) => field.offsetParent !== null && field.value !== "");
}

// The folded parts that are open stay open in the new copy.
function keepOpen(from: Element | null, to: Element | null): void {
  if (from === null || to === null) return;
  const name = (fold: HTMLDetailsElement) => fold.querySelector("summary")?.textContent;
  const open = new Set([...from.querySelectorAll<HTMLDetailsElement>("details[open]")].map(name));
  for (const fold of to.querySelectorAll("details")) if (open.has(name(fold))) fold.open = true;
}

export function WorkspaceView(props: ComponentProps<typeof RealWorkspaceView>) {
  const { detail, tab } = props;
  const slug = detail.project.id;
  const rounds = useRounds();
  const box = useRef<HTMLDivElement>(null);
  const [head, setHead] = useState<Copy>(() => ({ id: 0, detail, asOf: ownChanges() }));
  const [again, setAgain] = useState(0); // moves when a copy came too early
  const [panel, setPanel] = useState<Copy>(head);
  const [next, setNext] = useState<Copy | null>(null);
  const seen = useRef<Rounds>(rounds);
  const made = useRef(0);
  const early = useRef(false);
  const byAgents = useRef(false); // the newest copy came because an agent got further

  // Load a new copy, then let its head take over.
  useEffect(() => {
    if (seen.current === rounds && !early.current) return;
    let live = true;
    let timer = 0;
    const load = () => {
      setAgain((n) => n + 1);
    };
    if (changing()) {
      timer = window.setTimeout(load, CHANGE_MS);
      return () => {
        window.clearTimeout(timer);
      };
    }
    const asOf = ownChanges();
    api.project(slug).then(
      (found) => {
        if (!live) return;
        made.current += 1;
        const copy = { id: made.current, detail: found, asOf };
        setNext(copy);
        timer = window.setTimeout(() => {
          if (ownChanges() !== asOf) {
            setNext(null);
            load();
            return;
          }
          early.current = false;
          byAgents.current ||= rounds.agents !== seen.current.agents;
          seen.current = rounds;
          setHead(copy);
          setNext(null);
        }, LOADS_MS);
      },
      () => undefined, // what is shown stays; the next change looks again
    );
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [rounds, slug, again]);

  // Then its panel.
  const shownTab = useRef(tab);
  useEffect(() => {
    if (head.id === panel.id) {
      shownTab.current = tab;
      return;
    }
    const swap = () => {
      if (ownChanges() !== head.asOf) {
        early.current = true;
        setAgain((n) => n + 1);
        return;
      }
      const part = (id: number) => box.current?.querySelector(`[data-copy="${String(id)}"]`) ?? null;
      keepOpen(part(panel.id), part(head.id));
      byAgents.current = false;
      shownTab.current = tab;
      setPanel(head);
    };
    const moved = tab !== shownTab.current;
    if (!moved && (tab === "proposals" || (tab === "email" && !byAgents.current))) return;
    const wait = () => {
      if (inUse(box.current)) timer = window.setTimeout(wait, AGAIN_MS);
      else swap();
    };
    let timer = window.setTimeout(moved ? swap : wait, moved || byAgents.current ? 0 : TO_READ_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [head, panel.id, tab]);

  const copies = new Map([panel, head, ...(next === null ? [] : [next])].map((copy) => [copy.id, copy]));
  return (
    <div ref={box} className="flex flex-col">
      {[...copies.values()].map((copy) => {
        const isHead = copy.id === head.id;
        const isPanel = copy.id === panel.id;
        return (
          <div
            key={copy.id}
            data-copy={copy.id}
            data-part={isHead && isPanel ? "all" : isHead ? "head" : "panel"}
            hidden={!isHead && !isPanel}
          >
            <RealWorkspaceView {...props} detail={copy.id === 0 ? detail : copy.detail} />
          </div>
        );
      })}
    </div>
  );
}
