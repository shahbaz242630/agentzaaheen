// Where the visitor is, kept in the browser's own history: its Back goes one place back inside the demo, and a page
// that is loaded again opens where it was. The address stays as it is; nothing about the business stands in it.
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

// ``in``: the set-up or the app. The rest is what that one needs to open the place again.
export type Spot = { in: "setup" | "app" } & Record<string, unknown>;
interface Entry {
  run: string; // of this demo only: a place of an earlier one is never opened
  n: number; // how many places lie before it
  from: Spot | null;
  spot: Spot;
}

const KEY = "az-demo-run";

function begin(): string {
  const made = crypto.randomUUID();
  try {
    sessionStorage.setItem(KEY, made);
  } catch {
    // storage blocked: a page that is loaded again then starts at its first place
  }
  return made;
}
function kept(): string | null {
  try {
    return sessionStorage.getItem(KEY);
  } catch {
    return null;
  }
}
let run = kept() ?? begin();

const same = (a: Spot | null, b: Spot | null) => JSON.stringify(a) === JSON.stringify(b);

function entry(): Entry | null {
  const found = window.history.state as Partial<Entry> | null;
  return found?.run === run && found.spot !== undefined ? (found as Entry) : null;
}
let here = entry(); // what the page shows, also while the browser stands on a place that is not ours

const onPop = new Set<(spot: Spot, back: boolean) => boolean>();
const onMove = new Set<() => void>();
const told = () => {
  for (const listener of onMove) listener();
};

// For a fresh demo: no place of the last one is opened again.
export function forgetPlaces(): void {
  run = begin();
  here = null;
}

export const spotIn = (part: Spot["in"]): Spot | null => (here?.spot.in === part ? here.spot : null);

// The next place. The browser's Back leads from it to the one before.
export function goTo(spot: Spot): void {
  if (same(here?.spot ?? null, spot)) return;
  here = { run, n: (here?.n ?? -1) + 1, from: here?.spot ?? null, spot };
  window.history.pushState(here, "");
  told();
}

// The same place in the history, showing something else.
export function stayAt(spot: Spot): void {
  here = { run, n: here?.n ?? 0, from: here?.from ?? null, spot };
  window.history.replaceState(here, "");
}

// The page's own Back: the browser's, when that leads to this place. False: it leads elsewhere, so show it yourself.
export function backTo(spot: Spot): boolean {
  if (here === null || !same(here.from, spot)) return false;
  window.history.back();
  return true;
}

// The set-up is finished: its steps are no places to go back to.
export function leaveAll(): void {
  const before = here?.n ?? 0;
  here = null;
  if (before > 0) window.history.go(-before);
}

window.addEventListener("popstate", () => {
  const found = entry();
  const was = here;
  if (found !== null) {
    here = found;
    if ([...onPop].some((listener) => listener(found.spot, found.n < (was?.n ?? 0)))) {
      told();
      return;
    }
  }
  // Not a place that can be shown now: what is shown stays.
  here = was;
  if (was !== null) {
    here = { ...was, n: found?.n ?? 0, from: null };
    window.history.replaceState(here, "");
  }
});

// Told when the browser goes to a place. The answer: whether it is shown.
export function useBack(part: Spot["in"], show: (spot: Spot, back: boolean) => boolean): void {
  const newest = useRef(show);
  useEffect(() => {
    newest.current = show;
  });
  useEffect(() => {
    const listener = (spot: Spot, back: boolean) => spot.in === part && newest.current(spot, back);
    onPop.add(listener);
    return () => {
      onPop.delete(listener);
    };
  }, [part]);
}

/* ---- the app */

function toTop(): void {
  for (const box of document.querySelectorAll("#root main, #root .overflow-auto")) box.scrollTop = 0;
}

// What opens a page again: never the errands it was opened for once (asking the scout, a connection's window).
function plain(view: object): object {
  const { kind, slug, tab, agent } = view as Record<string, unknown>;
  if (kind === "workspace") return { kind, slug, tab, agent: agent ?? null };
  return kind === "customize" || kind === "logs" ? { kind } : { kind: "board" };
}

export const startView = <View extends object>(first: View): View => {
  const view = spotIn("app")?.view as View | undefined;
  if (view === undefined) stayAt({ in: "app", view: plain(first), tabs: {} });
  return view ?? first;
};

export function goView(view: object): void {
  goTo({ in: "app", view: plain(view), tabs: {} });
  toTop();
}

export function useBackView<View>(show: (view: View) => void): void {
  useBack("app", (spot) => {
    show(spot.view as View);
    toTop();
    return true;
  });
}

// The project whose page is open, or null.
export const useOpenProject = () =>
  useSyncExternalStore(
    (listener) => {
      onMove.add(listener);
      return () => {
        onMove.delete(listener);
      };
    },
    () => (spotIn("app")?.view as { slug?: string } | undefined)?.slug ?? null,
  );

const tabsOf = () => (spotIn("app")?.tabs ?? {}) as Record<string, unknown>;

// A page's own tab, one of its places too.
export function useKeptTab<Tab>(name: string, first: Tab): [Tab, (tab: Tab) => void] {
  const [start] = useState(first);
  const read = useCallback(() => {
    const tabs = tabsOf();
    return name in tabs ? (tabs[name] as Tab) : start;
  }, [name, start]);
  const [tab, setTab] = useState(read);
  useEffect(() => {
    const listener = () => {
      setTab(() => read());
    };
    onMove.add(listener);
    return () => {
      onMove.delete(listener);
    };
  }, [read]);
  const open = useCallback(
    (next: Tab) => {
      const now = spotIn("app");
      setTab(() => next);
      if (now !== null) goTo({ ...now, tabs: { ...tabsOf(), [name]: next } });
    },
    [name],
  );
  return [tab, open];
}
