// What the guide remembers, how it opens a place in the real app, and how it learns that a step happened.
import { useSyncExternalStore } from "react";

import { STEPS, type Step } from "./guideSteps";

interface Progress {
  open: boolean;
  at: number; // the step shown
  done: readonly number[];
}

const KEY = "az-demo-guide"; // for this browser tab; a fresh demo starts it again
const FRESH: Progress = { open: true, at: 0, done: [] };

function stored(): Progress {
  try {
    const kept = JSON.parse(sessionStorage.getItem(KEY) ?? "null") as Partial<Progress> | null;
    const done = Array.isArray(kept?.done) ? kept.done.filter((n) => n in STEPS) : [];
    return { open: kept?.open !== false, at: kept?.at !== undefined && kept.at in STEPS ? kept.at : 0, done };
  } catch {
    return FRESH; // storage blocked or broken
  }
}

let progress = stored();
const listeners = new Set<() => void>();

function set(next: Partial<Progress>): void {
  progress = { ...progress, ...next };
  try {
    sessionStorage.setItem(KEY, JSON.stringify(progress));
  } catch {
    // storage blocked: kept until the page is closed
  }
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export const useGuide = () => useSyncExternalStore(subscribe, () => progress);
export const restartGuide = () => {
  set(FRESH);
};
export const showGuide = (open: boolean) => {
  set({ open });
};
export const pickStep = (at: number) => {
  set({ at });
};

function tick(step: number): void {
  if (progress.done.includes(step)) return;
  set({ done: [...progress.done, step] }); // its words stay until the judge asks for the next one
}

// Listens to the page's own calls: a step is ticked when the server took it, never on a guess.
export function watchSteps(): void {
  const real = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const answer = await real(input, init);
    if (answer.ok) {
      const address = new URL(input instanceof Request ? input.url : input, window.location.href).pathname;
      const call = `${init?.method ?? "GET"} ${address}`;
      STEPS.forEach((step, n) => {
        if (step.done?.test(call) === true) tick(n);
      });
    }
    return answer;
  };
}

async function find<T extends HTMLElement>(selector: string, name = ""): Promise<T | null> {
  for (let tries = 0; tries < 60; tries += 1) {
    const all = [...document.querySelectorAll<T>(selector)];
    const named = all.filter((one) => (one.textContent ?? "").trim().startsWith(name));
    // A project's page may stand there twice for a moment (WorkspaceView); a phone's menu is there but not seen.
    const found = named.find((one) => one.offsetParent !== null) ?? named[0];
    if (found !== undefined) return found;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  return null;
}

// Opens the step's place the way a person would: through the menu, then the tab. False when it is not there.
export async function openStep(n: number): Promise<boolean> {
  const step: Step | undefined = STEPS[n];
  if (step === undefined) return false;
  const { go } = step;
  (await find("nav button", "ask" in go ? "Home" : go.project))?.click();
  await new Promise((resolve) => setTimeout(resolve, 80)); // the place left behind is gone, its chat box too
  let place: HTMLElement | null;
  if ("ask" in go) {
    const box = await find<HTMLTextAreaElement>('section[aria-label="Ask Agent Zaaheen"] textarea');
    if (box !== null && box.value === "") {
      // React only hears of a value that is set the browser's own way.
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set?.call(box, go.ask);
      box.dispatchEvent(new Event("input", { bubbles: true }));
    }
    place = box;
  } else {
    place = await find(`[role="tablist"][aria-label="${go.project} sections"] [role="tab"]`, go.tab);
    place?.click();
  }
  if (place === null) return false;
  place.scrollIntoView({ block: "nearest" });
  place.focus({ preventScroll: true });
  if (step.done === undefined) tick(n);
  return true;
}
