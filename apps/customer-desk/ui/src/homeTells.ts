// Whether Home itself tells about the round now, so the strip over the app does not say it a second time.
import { useEffect, useSyncExternalStore } from "react";

let telling = 0;
const listeners = new Set<() => void>();

function move(by: number): void {
  telling += by;
  for (const listener of listeners) listener();
}

export function useTell(tells: boolean): void {
  useEffect(() => {
    if (!tells) return;
    move(1);
    return () => {
      move(-1);
    };
  }, [tells]);
}

export const useHomeTells = () =>
  useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    () => telling > 0,
  );
