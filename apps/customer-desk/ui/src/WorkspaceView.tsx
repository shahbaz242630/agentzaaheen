// One project's page, read again when an agent got further (./live). The new copy loads out of sight and takes the
// old one's place once it stands, so nothing flickers. While somebody writes or answers a question it waits.
import { type ComponentProps, useEffect, useRef, useState } from "react";

import { api, type ProjectDetail } from "../../../dashboard/src/api";
import { WorkspaceView as RealWorkspaceView } from "../../../dashboard/src/components/WorkspaceView";
import { useRound } from "./live";

export * from "../../../dashboard/src/components/WorkspaceView";

const LOADS_MS = 900; // the new copy's own reads
const AGAIN_MS = 1500;

interface Copy {
  id: number;
  detail: ProjectDetail;
}

// Whether a new copy would take something away: words being typed, or an open question.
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
  const round = useRound();
  const box = useRef<HTMLDivElement>(null);
  const [shown, setShown] = useState<Copy>({ id: 0, detail });
  const [next, setNext] = useState<Copy | null>(null);
  const seen = useRef(round);

  useEffect(() => {
    if (seen.current === round) return;
    let live = true;
    let timer = 0;
    const swap = (copy: Copy) => {
      if (!live) return;
      if (inUse(box.current)) {
        timer = window.setTimeout(() => {
          swap(copy);
        }, AGAIN_MS);
        return;
      }
      const old = box.current?.querySelector(`[data-copy="${String(copy.id - 1)}"]`) ?? null;
      const fresh = box.current?.querySelector(`[data-copy="${String(copy.id)}"]`) ?? null;
      keepOpen(old, fresh);
      seen.current = round;
      setShown(copy);
      setNext(null);
    };
    const start = () => {
      if (!live) return;
      if (inUse(box.current)) {
        timer = window.setTimeout(start, AGAIN_MS);
        return;
      }
      api.project(slug).then(
        (found) => {
          if (!live) return;
          const copy = { id: shown.id + 1, detail: found };
          setNext(copy);
          timer = window.setTimeout(() => {
            swap(copy);
          }, LOADS_MS);
        },
        () => undefined, // what is shown stays; the next change looks again
      );
    };
    start();
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
    // A copy on its way is dropped when something newer comes, or another tab or project is opened.
  }, [round, slug, tab, shown.id]);

  const copies = next === null || next.id !== shown.id + 1 ? [shown] : [shown, next];
  return (
    <div ref={box}>
      {copies.map((copy) => (
        <div key={copy.id} data-copy={copy.id} hidden={copy.id !== shown.id}>
          <RealWorkspaceView {...props} detail={copy.id === 0 ? detail : copy.detail} />
        </div>
      ))}
    </div>
  );
}
