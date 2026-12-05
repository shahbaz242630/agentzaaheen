// Light or dark, as the Chairman picked it. The computer's own dark setting is ignored on purpose:
// first visit is light, and the choice is kept in localStorage under "az-theme".
// public/theme-boot.js sets it before first paint (an external file: the CSP blocks inline scripts);
// applyStoredTheme() repeats that from main.tsx in case the boot file did not load.

export type Theme = "light" | "dark";

export const THEME_KEY = "az-theme";

export function storedTheme(): Theme {
  try {
    return localStorage.getItem(THEME_KEY) === "dark" ? "dark" : "light";
  } catch {
    return "light"; // storage blocked: fall back to the default
  }
}

export function currentTheme(): Theme {
  return document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
}

export function applyTheme(theme: Theme, save: boolean): void {
  document.documentElement.setAttribute("data-theme", theme);
  if (!save) return;
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch {
    // storage blocked: the choice lasts until the page is closed
  }
}

export function applyStoredTheme(): void {
  applyTheme(storedTheme(), false);
}
