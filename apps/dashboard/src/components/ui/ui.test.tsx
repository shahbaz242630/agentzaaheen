import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { applyStoredTheme, storedTheme, THEME_KEY } from "../../theme";
import { LiveBadge } from "./LiveBadge";
import { Panel } from "./Panel";
import { SAMPLE_HATCH, SampleBadge } from "./SampleBadge";
import { StatusChip } from "./StatusChip";
import { ThemeToggle } from "./ThemeToggle";
import { ZoneClock, zoneWords } from "./ZoneClock";

afterEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
  vi.useRealTimers();
});

describe("StatusChip", () => {
  it("shows a word with every status, never colour alone", () => {
    const { container } = render(
      <>
        <StatusChip status="up" />
        <StatusChip status="degraded" />
        <StatusChip status="down" />
        <StatusChip status="unknown" />
      </>,
    );
    for (const word of ["Up", "Degraded", "Down", "Unknown"]) expect(screen.getByText(word)).toBeInTheDocument();
    expect(container.querySelectorAll("svg")).toHaveLength(4);
  });

  it("takes the screen's own word, and keeps it for screen readers when only the icon shows", () => {
    render(<StatusChip status="up" label="All good" show="icon" />);
    const word = screen.getByText("All good");
    expect(word).toHaveClass("sr-only");
    expect(word.parentElement).toHaveAttribute("title", "All good");
  });
});

describe("badges", () => {
  it("LIVE says what live means", () => {
    render(<LiveBadge title="Reading live data" />);
    expect(screen.getByText("LIVE").closest("span")).toHaveTextContent("LIVE: Reading live data");
  });

  it("a card's live tag is small and lower case", () => {
    render(<LiveBadge variant="tag" />);
    expect(screen.getByText("live")).toBeInTheDocument();
  });

  it("sample data is marked as made up", () => {
    render(<SampleBadge />);
    expect(screen.getByText("SAMPLE DATA").closest("span")).toHaveTextContent(/not real data/);
  });
});

describe("Panel", () => {
  it("is a section named by its title, with its meta", () => {
    render(
      <Panel title="Last 24 hours" meta="one cell per hour">
        body
      </Panel>,
    );
    const panel = screen.getByRole("region", { name: "Last 24 hours" });
    expect(panel).toHaveTextContent("one cell per hour");
    expect(panel).toHaveTextContent("body");
    expect(panel).toHaveClass("bg-panel");
  });

  it("wears the hatch when its numbers are made up", () => {
    render(
      <Panel title="Reviews" sample>
        4.6
      </Panel>,
    );
    const panel = screen.getByRole("region", { name: "Reviews" });
    expect(panel).toHaveClass(SAMPLE_HATCH);
    expect(panel).not.toHaveClass("bg-panel");
  });
});

describe("the theme", () => {
  it("is light on a first visit, whatever the computer prefers", () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("dark"), addEventListener() {}, removeEventListener() {} }));
    expect(storedTheme()).toBe("light");
    applyStoredTheme();
    expect(document.documentElement).toHaveAttribute("data-theme", "light");
    vi.unstubAllGlobals();
  });

  it("is dark when the Chairman chose dark before", () => {
    localStorage.setItem(THEME_KEY, "dark");
    applyStoredTheme();
    expect(document.documentElement).toHaveAttribute("data-theme", "dark");
  });

  it("switches with the keyboard, says which is on, and remembers it", async () => {
    document.documentElement.setAttribute("data-theme", "light");
    render(<ThemeToggle />);
    const light = screen.getByRole("button", { name: "Light" });
    const dark = screen.getByRole("button", { name: "Dark" });
    expect(screen.getByRole("group", { name: "Colour theme" })).toBeInTheDocument();
    expect(light).toHaveAttribute("aria-pressed", "true");
    expect(dark).toHaveAttribute("aria-pressed", "false");

    await userEvent.tab();
    await userEvent.tab();
    expect(dark).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(dark).toHaveAttribute("aria-pressed", "true");
    expect(light).toHaveAttribute("aria-pressed", "false");
    expect(document.documentElement).toHaveAttribute("data-theme", "dark");
    expect(localStorage.getItem(THEME_KEY)).toBe("dark");

    await userEvent.click(light);
    expect(document.documentElement).toHaveAttribute("data-theme", "light");
    expect(localStorage.getItem(THEME_KEY)).toBe("light");
  });

  it("keeps the words for screen readers when compact", () => {
    render(<ThemeToggle compact />);
    expect(screen.getByText("Dark")).toHaveClass("sr-only");
    expect(screen.getByRole("button", { name: "Dark" })).toBeInTheDocument();
  });
});

describe("the clock in the settings' time zone", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  it("tells Dubai's time by default, not the computer's (UTC+4, no daylight saving)", () => {
    expect(zoneWords(new Date("2026-12-05T03:00:00Z"), "Asia/Dubai")).toEqual({ day: "Sat 5 Dec", time: "07:00" });
    expect(zoneWords(new Date("2026-12-04T20:30:00Z"), "Asia/Dubai")).toEqual({ day: "Sat 5 Dec", time: "00:30" });
  });

  it("tells another zone's time and names its place", () => {
    expect(zoneWords(new Date("2026-12-05T03:00:00Z"), "America/New_York")).toEqual({ day: "Fri 4 Dec", time: "22:00" });
    render(<ZoneClock zone="America/New_York" now={() => new Date("2026-12-05T03:00:00Z")} />);
    expect(screen.getByText("22:00 New York")).toBeInTheDocument();
  });

  it("falls back to Dubai for a zone the browser does not know", () => {
    render(<ZoneClock zone="Mars/Olympus" now={() => new Date("2026-12-05T03:00:00Z")} />);
    expect(screen.getByText("07:00 Dubai")).toBeInTheDocument();
  });

  it("ticks", () => {
    let at = new Date("2026-12-05T03:00:00Z");
    render(<ZoneClock zone="Asia/Dubai" now={() => at} />);
    expect(screen.getByText("07:00 Dubai")).toBeInTheDocument();
    at = new Date("2026-12-05T03:01:00Z");
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(screen.getByText("07:01 Dubai")).toBeInTheDocument();
  });
});
