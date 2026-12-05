import { useSyncExternalStore } from "react";

// Below 860px wide the sidebar gives way to the phone header (design A2).
const NARROW = "(max-width: 859.98px)";

function query(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(NARROW) : null;
}

function subscribe(change: () => void): () => void {
  const list = query();
  if (list === null) return () => undefined;
  list.addEventListener("change", change);
  return () => {
    list.removeEventListener("change", change);
  };
}

// True on a phone-width screen. Where the browser can't tell (tests), the wide layout.
export function useNarrow(): boolean {
  return useSyncExternalStore(subscribe, () => query()?.matches ?? false);
}
