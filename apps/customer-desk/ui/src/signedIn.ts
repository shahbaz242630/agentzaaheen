// Whether the dashboard is open, so the bar offers its buttons only then. The sign-in screen says so itself.
// Also whether the set-up stands in the dashboard's place, and whether a demo ended during it.
import { useSyncExternalStore } from "react";

let open = false;
let settingUp = false;
let ended = false;
const listeners = new Set<() => void>();

function tell(): void {
  for (const listener of listeners) listener();
}

export function setSignedIn(now: boolean): void {
  open = now;
  if (now) ended = false;
  tell();
}

export function setSettingUp(now: boolean): void {
  settingUp = now;
  tell();
}

// The demo ended during the set-up: the sign-in screen comes back and says so.
export function endSession(): void {
  ended = true;
  open = false;
  settingUp = false;
  tell();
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

export function useSettingUp(): boolean {
  return useSyncExternalStore(subscribe, () => settingUp);
}

export function useEnded(): boolean {
  return useSyncExternalStore(subscribe, () => ended);
}
