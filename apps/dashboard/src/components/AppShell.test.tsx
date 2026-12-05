import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ProjectSummary } from "../api";
import { SettingsContext } from "../settings";
import { AppShell, feedOf, type Feed, type Place } from "./AppShell";

const PROJECTS: ProjectSummary[] = [
  { id: "zaaheen", name: "Zaaheen", summary: "", health: "ok", escalations: 2, sample: false, live: false },
  { id: "eva", name: "Eva", summary: "", health: "alert", escalations: 0, sample: false, live: false },
  { id: "sage", name: "Sage", summary: "", health: "unknown", escalations: 0, sample: false, live: false },
];

function shell(over: { place?: Place; feed?: Feed; onSignOut?: (() => void) | null; projects?: ProjectSummary[] | null } = {}) {
  const onGo = vi.fn();
  render(
    <AppShell
      place={over.place ?? { kind: "board" }}
      onGo={onGo}
      projects={over.projects === undefined ? PROJECTS : over.projects}
      projectsNote={<p role="alert">Could not load the workspaces.</p>}
      crumbs={over.place?.kind === "project" ? ["Projects", "Eva", "Overview"] : ["Home"]}
      feed={over.feed === undefined ? "live" : over.feed}
      onSignOut={over.onSignOut === undefined ? vi.fn() : over.onSignOut}
      aside={<p>chat</p>}
    >
      <h1>Page</h1>
    </AppShell>,
  );
  return onGo;
}

function narrow(on: boolean) {
  vi.stubGlobal("matchMedia", (q: string) => ({
    matches: on,
    media: q,
    addEventListener() {},
    removeEventListener() {},
  }));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the wide frame", () => {
  it("has Home, the projects with their health in words, and the oversight pages", async () => {
    const onGo = shell();
    expect(screen.getByRole("button", { name: "Home" })).toHaveAttribute("aria-current", "page");
    const projects = screen.getByRole("navigation", { name: "Projects" });
    const zaaheen = within(projects).getByRole("button", { name: /Zaaheen/ });
    expect(zaaheen).toHaveTextContent("All good");
    expect(zaaheen).toHaveTextContent("2 escalated to you");
    expect(within(projects).getByRole("button", { name: /Eva/ })).toHaveTextContent("Urgent");
    expect(within(projects).getByRole("button", { name: /Sage/ })).toHaveTextContent("Unknown");
    const oversight = screen.getByRole("navigation", { name: "Oversight" });
    expect(within(oversight).getAllByRole("button").map((b) => b.textContent)).toEqual(["Logs", "Customize"]);

    await userEvent.click(within(projects).getByRole("button", { name: /Eva/ }));
    expect(onGo).toHaveBeenLastCalledWith({ kind: "project", slug: "eva" });
    await userEvent.click(within(oversight).getByRole("button", { name: "Logs" }));
    expect(onGo).toHaveBeenLastCalledWith({ kind: "logs" });
  });

  it("marks the open project and shows where you are", () => {
    shell({ place: { kind: "project", slug: "eva" } });
    const projects = screen.getByRole("navigation", { name: "Projects" });
    expect(within(projects).getByRole("button", { name: /Eva/ })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("button", { name: "Home" })).not.toHaveAttribute("aria-current");
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Projects", "Eva", "Overview"]);
  });

  it("shows the Dubai time, LIVE and the theme switch in the top bar", () => {
    shell();
    const bar = screen.getByRole("banner");
    expect(within(bar).getByText(/Dubai$/)).toBeInTheDocument();
    expect(within(bar).getByText("LIVE")).toBeInTheDocument();
    expect(within(bar).getByRole("group", { name: "Colour theme" })).toBeInTheDocument();
  });

  it("says sample, never LIVE, when every project shows sample data", () => {
    shell({ feed: "sample" });
    expect(screen.queryByText("LIVE")).not.toBeInTheDocument();
    expect(screen.getByText("SAMPLE DATA")).toBeInTheDocument();
  });

  it("never guesses LIVE from the projects list, and says SAMPLE only when every project is sample", () => {
    const sample = (id: string): ProjectSummary => ({ id, name: id, summary: "", health: "ok", escalations: 0, sample: true, live: false });
    const noData: ProjectSummary = {
      id: "nearby",
      name: "Nearby",
      summary: "No data yet",
      health: "unknown",
      escalations: 0,
      sample: false,
      live: false,
    };
    expect(feedOf([sample("eva"), sample("sage")])).toBe("sample");
    // A project with no cards yet is also ``sample: false``: that must not turn into LIVE.
    expect(feedOf([sample("eva"), noData])).toBeNull();
    expect(feedOf([noData])).toBeNull();
    expect(feedOf(PROJECTS)).toBeNull();
    expect(feedOf([])).toBeNull();
    expect(feedOf(null)).toBeNull();
  });

  it("says LIVE exactly when a project has a fresh real card, even beside sample and empty projects", () => {
    const project = (id: string, flags: { sample: boolean; live: boolean }): ProjectSummary => ({
      id,
      name: id,
      summary: "",
      health: "ok",
      escalations: 0,
      ...flags,
    });
    const live = project("zaaheen", { sample: false, live: true });
    const partlyLive = project("eva", { sample: true, live: true }); // a real card beside sample ones
    const noData = project("nearby", { sample: false, live: false });
    const sample = project("sage", { sample: true, live: false });
    expect(feedOf([live])).toBe("live");
    expect(feedOf([sample, noData, live])).toBe("live");
    expect(feedOf([partlyLive, sample])).toBe("live");
    expect(feedOf([noData, sample])).toBeNull();
    expect(feedOf([sample])).toBe("sample");
  });

  it("says nothing about live data while the projects are unknown", () => {
    shell({ feed: null, projects: null });
    expect(screen.queryByText("LIVE")).not.toBeInTheDocument();
    expect(screen.queryByText("SAMPLE DATA")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load the workspaces.");
  });

  it("names Windows Hello and offers Sign out only when signed in", async () => {
    const out = vi.fn();
    shell({ onSignOut: out });
    expect(screen.getByText(/signed in with Windows Hello/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(out).toHaveBeenCalledOnce();
  });

  it("claims no sign-in where none was asked", () => {
    shell({ onSignOut: null });
    expect(screen.queryByText(/Windows Hello/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sign out" })).not.toBeInTheDocument();
  });
});

describe("the phone frame (under 860px)", () => {
  it("swaps the sidebar for a header with pill links, one Sign out and the theme switch", async () => {
    narrow(true);
    const onGo = shell({ place: { kind: "project", slug: "zaaheen" } });
    expect(screen.queryByRole("complementary", { name: "Main navigation" })).not.toBeInTheDocument();
    const pills = screen.getByRole("navigation", { name: "Sections" });
    expect(within(pills).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "Home",
      "Zaaheen",
      "Eva",
      "Sage",
      "Logs",
      "Customize",
    ]);
    expect(within(pills).getByRole("button", { name: "Zaaheen" })).toHaveAttribute("aria-current", "page");
    expect(screen.getAllByRole("button", { name: "Sign out" })).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Dark" })).toBeInTheDocument();
    await userEvent.click(within(pills).getByRole("button", { name: "Customize" }));
    expect(onGo).toHaveBeenLastCalledWith({ kind: "customize" });
  });
});

describe("the frame follows the tenant's settings (white label A3)", () => {
  const OTHER = {
  time_zone: "America/New_York",
  briefing_gather_time: "06:30",
  briefing_send_time: "08:15",
  weekly_meeting_day: "friday" as const,
  owner_display_name: "Founder",
  product_name: "Acme Ops",
};

  function branded() {
    render(
      <SettingsContext value={OTHER}>
        <AppShell
          place={{ kind: "board" }}
          onGo={vi.fn()}
          projects={PROJECTS}
          projectsNote={null}
          crumbs={["Home"]}
          feed="live"
          onSignOut={vi.fn()}
          aside={<p>chat</p>}
        >
          <h1>Page</h1>
        </AppShell>
      </SettingsContext>,
    );
  }

  it("says Agent Zaaheen, Chairman and Dubai when nothing was saved", () => {
    shell();
    const nav = screen.getByRole("complementary", { name: "Main navigation" });
    expect(within(nav).getByText("Agent Zaaheen")).toBeInTheDocument();
    expect(within(nav).getByText("Chairman")).toBeInTheDocument();
    expect(within(screen.getByRole("banner")).getByText(/Dubai$/)).toBeInTheDocument();
  });

  it("shows the saved product name, the owner's name and the clock in the saved zone", () => {
    branded();
    const nav = screen.getByRole("complementary", { name: "Main navigation" });
    expect(within(nav).getByText("Acme Ops")).toBeInTheDocument();
    expect(within(nav).getByText("Founder")).toBeInTheDocument();
    expect(within(nav).queryByText("Agent Zaaheen")).not.toBeInTheDocument();
    expect(within(nav).queryByText("Chairman")).not.toBeInTheDocument();
    expect(within(screen.getByRole("banner")).getByText(/New York$/)).toBeInTheDocument();
  });

  it("uses them on a phone too", () => {
    narrow(true);
    branded();
    const header = screen.getByRole("banner");
    expect(within(header).getByText("Acme Ops")).toBeInTheDocument();
    expect(within(header).getByText("Founder · signed in with Windows Hello")).toBeInTheDocument();
  });
});
