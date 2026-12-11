import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ProjectDetail } from "../api";
import { type Tab, WorkspaceView } from "./WorkspaceView";

const DETAIL: ProjectDetail = {
  project: { id: "shop", name: "Shop", summary: "Online shop", health: "warn", escalations: 2, sample: false, live: false },
  cards: [],
};

function Harness() {
  const [tab, setTab] = useState<Tab>("overview");
  return <WorkspaceView detail={DETAIL} registry={null} tab={tab} onTab={setTab} onRemoved={() => undefined} />;
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() => Promise.resolve(new Response("{}", { status: 500 }))),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("a project's header and tabs", () => {
  it("says how the project is, in an icon and words, and what is waiting", () => {
    render(<Harness />);
    expect(screen.getByRole("heading", { level: 1, name: "Shop" })).toBeInTheDocument();
    expect(screen.getByText("Needs a look")).toBeInTheDocument();
    expect(screen.getByText("Online shop · 2 waiting for you")).toBeInTheDocument();
  });

  it("has one job per tab: Overview, Daily summary, Tech stack, Agents, Email (with a mailbox), Messages, Folders", () => {
    render(<Harness />);
    const names = screen.getAllByRole("tab").map((tab) => tab.textContent);
    expect(names.filter((name) => name !== "Email")).toEqual(["Overview", "Daily summary", "Tech stack", "Agents", "Messages", "Folders"]);
  });

  it("moves between tabs with the arrow keys, Home and End", async () => {
    render(<Harness />);
    const overview = screen.getByRole("tab", { name: "Overview" });
    expect(overview).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("tab", { name: "Agents" })).toHaveAttribute("tabindex", "-1");
    overview.focus();
    await userEvent.keyboard("{ArrowRight}");
    const agents = screen.getByRole("tab", { name: "Daily summary" });
    expect(agents).toHaveAttribute("aria-selected", "true");
    expect(agents).toHaveFocus();
    await userEvent.keyboard("{End}");
    expect(screen.getByRole("tab", { name: "Folders" })).toHaveFocus();
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "Overview" })).toHaveFocus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(screen.getByRole("tab", { name: "Folders" })).toHaveAttribute("aria-selected", "true");
    await userEvent.keyboard("{Home}");
    expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
  });
});
