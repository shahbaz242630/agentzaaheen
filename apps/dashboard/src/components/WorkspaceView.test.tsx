import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ProjectDetail, Proposal } from "../api";
import { type Tab, WorkspaceView } from "./WorkspaceView";

const DETAIL: ProjectDetail = {
  project: { id: "shop", name: "Shop", summary: "Online shop", health: "warn", escalations: 2, sample: false, live: false },
  cards: [],
};

function Harness({ start = "overview" }: { start?: Tab }) {
  const [tab, setTab] = useState<Tab>(start);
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

  it("has one job per tab: Overview, Proposals, Daily summary, Tech stack, Agents, Email (with a mailbox), Messages, Folders", () => {
    render(<Harness />);
    const names = screen.getAllByRole("tab").map((tab) => tab.textContent);
    expect(names.filter((name) => name !== "Email")).toEqual([
      "Overview",
      "Proposals",
      "Daily summary",
      "Tech stack",
      "Agents",
      "Messages",
      "Folders",
    ]);
  });

  it("moves between tabs with the arrow keys, Home and End", async () => {
    render(<Harness />);
    const overview = screen.getByRole("tab", { name: "Overview" });
    expect(overview).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("tab", { name: "Agents" })).toHaveAttribute("tabindex", "-1");
    overview.focus();
    await userEvent.keyboard("{ArrowRight}");
    const agents = screen.getByRole("tab", { name: "Proposals" });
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

const WAITING: Proposal = {
  id: "11111111-2222-4333-8444-555555555555",
  run_id: "22222222-2222-4333-8444-555555555555",
  tool: "mcp.example.send",
  server: "example",
  server_tool: "send",
  arguments: { to: "team" },
  status: "proposed",
  held: false,
  tainted: false,
  approved_at: null,
  finished_at: null,
  outcome: null,
  created_at: "2026-12-02T09:00:00Z",
  reached: null,
  agent: null,
};

// One waiting proposal and two reply drafts (a member's view: the count only); everything else fails.
function waitingServer() {
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string) => {
      if (path === "/api/workspaces/shop/proposals") {
        return Promise.resolve(new Response(JSON.stringify({ proposals: [WAITING] }), { status: 200 }));
      }
      if (path === "/api/workspaces/shop/email-drafts") {
        const page = { waiting: 2, may_read: false, sending: "", drafts: [] };
        return Promise.resolve(new Response(JSON.stringify(page), { status: 200 }));
      }
      return Promise.resolve(new Response("{}", { status: 500 }));
    }),
  );
}

describe("the Proposals tab", () => {
  it("shows how many wait on the tab itself: proposals and reply drafts together", async () => {
    waitingServer();
    render(<Harness />);
    const tab = await screen.findByRole("tab", { name: "Proposals, 3 waiting" });
    expect(tab).toHaveTextContent("3");
  });

  it("shows no count when nothing waits, or while it cannot be read", () => {
    render(<Harness />);
    expect(screen.getByRole("tab", { name: "Proposals" })).toHaveTextContent(/^Proposals$/);
  });

  it("holds the agents' proposals and the email reply drafts in one place", async () => {
    waitingServer();
    render(<Harness start="proposals" />);
    expect(await screen.findByRole("region", { name: "Agent proposals" })).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Email reply drafts" })).toBeInTheDocument();
  });

  it("leaves one line on the Email tab that leads to the reply drafts in Proposals", async () => {
    waitingServer();
    render(<Harness start="email" />);
    expect(await screen.findByText("2 reply drafts waiting in Proposals.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Email reply drafts" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Open Proposals" }));
    expect(screen.getByRole("tab", { name: /Proposals/ })).toHaveAttribute("aria-selected", "true");
  });
});
