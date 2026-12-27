// Whether this demo answers with scripted words instead of a real AI model. Asked once, when the page opens.
import { useSyncExternalStore } from "react";

let scripted = false;
const listeners = new Set<() => void>();

void fetch("/api/demo")
  .then((answer) => answer.json())
  .then(
    (told: { scripted?: boolean }) => {
      scripted = told.scripted === true;
      for (const listener of listeners) listener();
    },
    () => undefined, // the page itself says when the demo cannot be reached
  );

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export const useScripted = () => useSyncExternalStore(subscribe, () => scripted);
