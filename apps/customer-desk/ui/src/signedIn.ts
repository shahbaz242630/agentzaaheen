// Whether the dashboard is open, so the bar offers its buttons only then. The sign-in screen says so itself.
import { useSyncExternalStore } from "react";

let open = false;
const listeners = new Set<() => void>();

export function setSignedIn(now: boolean): void {
  open = now;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useSignedIn(): boolean {
  return useSyncExternalStore(subscribe, () => open);
}
