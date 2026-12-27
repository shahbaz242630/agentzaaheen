// What the guide remembers, how it opens a place in the real app, and how it learns that a step happened.
import { useSyncExternalStore } from "react";

import { STEPS, type Step } from "./guideSteps";
import { type Setup, useSetup } from "./setupState";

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

// The steps this team can do, by their place in STEPS.
const fits = (setup: Setup | null | undefined) => {
  const team = setup?.team.filter((one) => one.on).map((one) => one.area);
  return STEPS.flatMap((step, n) => (team === undefined || step.needs?.some((area) => team.includes(area)) !== false ? [n] : []));
};
export const useSteps = () => fits(useSetup());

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

const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const shown = (selector: string) =>
  [...document.querySelectorAll<HTMLElement>(selector)].find((one) => one.offsetParent !== null) ?? null;

// The first of these parts that is there, once the page above it has stopped growing.
async function settled(parts: readonly string[]): Promise<HTMLElement | null> {
  let before: HTMLElement | null = null;
  let top = 0;
  let calm = 0;
  for (let tries = 0; tries < 40; tries += 1) {
    const now = parts.map(shown).find((one) => one !== null) ?? null;
    const at = now?.getBoundingClientRect().top ?? 0;
    calm = now !== null && now === before && Math.abs(at - top) < 1 ? calm + 1 : 0;
    if (calm === 4) return now;
    [before, top] = [now, at];
    await pause(100);
  }
  return before;
}

// Brings a part of the page into sight, marks it for a moment and gives it the focus.
function point(part: HTMLElement): void {
  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const tall = part.offsetHeight > window.innerHeight / 3;
  part.scrollIntoView({ block: tall ? "start" : "center", behavior: still ? "auto" : "smooth" });
  if (!part.matches("button, a, input, textarea, [tabindex]")) part.tabIndex = -1;
  part.focus({ preventScroll: true });
  part.dataset.pointed = "";
  setTimeout(() => {
    delete part.dataset.pointed;
  }, 2600);
}

// Shows a part of the page once it is there.
export async function pointAt(selector: string): Promise<void> {
  const part = await settled([selector]);
  if (part !== null) point(part);
}

// Opens a place the way a person would: through the menu, then the tab. Null when it is not there.
export async function openPlace(go: "Home" | { project: string; tab: string }): Promise<HTMLElement | null> {
  const menu = await find("nav button", go === "Home" ? go : go.project);
  menu?.click();
  await pause(80); // the place left behind is gone, its chat box too
  for (const box of document.querySelectorAll("#root main, #root .overflow-auto")) box.scrollTop = 0;
  if (go === "Home") return menu;
  const tab = await find(`[role="tablist"][aria-label="${go.project} sections"] [role="tab"]`, go.tab);
  tab?.click();
  tab?.scrollIntoView({ block: "nearest" });
  tab?.focus({ preventScroll: true });
  return tab;
}

// Puts a question in Home's chat box, unless something is typed there already; the judge sends it.
export async function askOnHome(question: string): Promise<boolean> {
  await openPlace("Home");
  const box = await find<HTMLTextAreaElement>('section[aria-label="Ask Agent Zaaheen"] textarea');
  if (box === null) return false;
  if (box.value === "") {
    // React only hears of a value that is set the browser's own way.
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set?.call(box, question);
    box.dispatchEvent(new Event("input", { bubbles: true }));
  }
  point(box);
  return true;
}

// What became of "Show me": seen, the place did not open, or its part is not there (yet).
export type Shown = "seen" | "lost" | "empty";

// Opens the step's place, and there the part it is about.
export async function openStep(n: number): Promise<Shown> {
  const step: Step | undefined = STEPS[n];
  if (step === undefined) return "lost";
  const { go } = step;
  if ("ask" in go) {
    if (!(await askOnHome(go.ask))) return "lost";
  } else if ("home" in go) {
    if ((await openPlace("Home")) === null) return "lost";
    const part = await settled(go.home);
    if (part !== null) point(part);
  } else {
    if ((await openPlace(go)) === null) return "lost";
    const part = go.part === undefined ? null : await settled(go.part);
    if (part === null) return "empty";
    point(part);
  }
  if (step.done === undefined) tick(n);
  return "seen";
}
