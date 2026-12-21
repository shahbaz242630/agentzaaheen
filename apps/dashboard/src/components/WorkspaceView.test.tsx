import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Card, Lesson, ProjectDetail, Proposal } from "../api";
import { type Tab, WorkspaceView, waitingLine } from "./WorkspaceView";

const DETAIL: ProjectDetail = {
  project: { id: "shop", name: "Shop", summary: "Online shop", health: "warn", escalations: 2, sample: false, live: false },
  cards: [],
};

function Harness({ start = "overview", detail = DETAIL }: { start?: Tab; detail?: ProjectDetail }) {
  const [tab, setTab] = useState<Tab>(start);
  return <WorkspaceView detail={detail} registry={null} tab={tab} onTab={setTab} onRemoved={() => undefined} />;
}

function card(id: string, title: string, connected: boolean): Card {
  return {
    id, title, source: title, freshness: connected ? "fresh" : "never", last_success_at: null, sample: false,
    connected, metrics: [], entries: [],
  };  // prettier-ignore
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

  it("folds services never connected into one line under the connected cards", () => {
    const cards = [card("pay", "Paddle", false), card("code", "GitHub", true), card("up", "Uptime", false)];
    render(<Harness detail={{ ...DETAIL, cards }} />);
    expect(screen.getByRole("article", { name: "GitHub" })).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "Paddle" })).not.toBeInTheDocument();
    expect(
      screen.getByText(/^Not connected yet: Paddle, Uptime\. Connect them on the Customize page/),
    ).toBeInTheDocument();
  });

  it.each([
    [3, true],
    [0, false],
  ])("shows Email without a mailbox only while the project keeps emails (%i kept)", async (total, shown) => {
    const fetchMock = vi.fn((url: string) => {
      if (url === "/api/connections")
        return Promise.resolve(
          Response.json({ available: true, projects: [{ slug: "shop", name: "Shop", services: [] }] }),
        );
      if (url === "/api/workspaces/shop/emails/recent/read")
        return Promise.resolve(Response.json({ may_read: true, may_write: true, window_days: 7, total, rows: [] }));
      return Promise.resolve(new Response("{}", { status: 500 }));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<Harness />);
    await vi.waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith("/api/workspaces/shop/emails/recent/read", expect.anything());
    });
    await new Promise((settle) => setTimeout(settle, 20)); // the answer lands before the tabs are read
    await vi.waitFor(() => {
      expect(screen.queryByRole("tab", { name: "Email" }) !== null).toBe(shown);
    });
  });

  it.each([
    [0, 0, "Nothing waiting for you"],
    [4, 0, "4 waiting for you"],
    [5, 1, "5 waiting for you (1 severe)"],
  ])("says how much waits: %i with %i severe", (total, severe, said) => {
    expect(waitingLine(total, severe)).toBe(said);
  });

  it("counts the emails waiting for a person in the header", async () => {
    const fetchMock = vi.fn((url: string) => {
      if (url === "/api/workspaces/shop/emails-waiting")
        return Promise.resolve(Response.json({ waiting: 5, severe: 1 }));
      return Promise.resolve(new Response("{}", { status: 500 }));
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<Harness />);
    // The 5 emails, added to the 2 things the sample project already has escalated.
    expect(await screen.findByText(/7 waiting for you \(1 severe\)/)).toBeInTheDocument();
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

// A made-up lesson waiting for a yes or no (example.com only).
const CANDIDATE: Lesson = {
  id: "33333333-2222-4333-8444-555555555555",
  kind: "email.not_important",
  text: "Emails sorted as Newsletter, from the same sender domain and mailing list, were marked Not important 3 times on 2 days.",
  status: "candidate",
  trust: "trusted",
  evidence: 3,
  days: 2,
  emails: 3,
  used: 0,
  helped: 0,
  contradicted: 0,
  retire_suggested: false,
  category: "Newsletter",
  rule_ids: [],
  sender_domain: "news.example.com",
  list_id: null,
  proposed_at: "2026-12-19T08:00:00Z",
  decided_by: null,
  decided_at: null,
  applies_to: null,
  applies_label: null,
  runs: 0,
};

// One waiting proposal, two reply drafts (a member's view: the count only) and one chain result waiting for a
// decision; the lessons answer ``lessons`` (a 500 when not given); everything else fails.
function waitingServer(lessons?: [status: number, body: unknown]) {
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string) => {
      if (path === "/api/workspaces/shop/lessons/read" && lessons !== undefined) {
        return Promise.resolve(new Response(JSON.stringify(lessons[1]), { status: lessons[0] }));
      }
      if (path === "/api/workspaces/shop/proposals") {
        return Promise.resolve(new Response(JSON.stringify({ proposals: [WAITING] }), { status: 200 }));
      }
      if (path === "/api/workspaces/shop/email-drafts") {
        const page = { waiting: 2, may_read: false, sending: "", drafts: [] };
        return Promise.resolve(new Response(JSON.stringify(page), { status: 200 }));
      }
      if (path === "/api/workspaces/shop/chain-results") {
        return Promise.resolve(new Response(JSON.stringify({ connected: true, undecided: 1, results: [] }), { status: 200 }));
      }
      return Promise.resolve(new Response("{}", { status: 500 }));
    }),
  );
}

describe("the Proposals tab", () => {
  it("shows how many wait on the tab itself: proposals, reply drafts and chain results together", async () => {
    waitingServer();
    render(<Harness />);
    const tab = await screen.findByRole("tab", { name: "Proposals, 4 waiting" });
    expect(tab).toHaveTextContent("4");
  });

  it("adds the candidate lessons for an owner or admin, never the accepted ones", async () => {
    const active: Lesson = { ...CANDIDATE, id: "44444444-2222-4333-8444-555555555555", status: "active" };
    waitingServer([200, { may_decide: true, lessons: [CANDIDATE, active] }]);
    render(<Harness />);
    expect(await screen.findByRole("tab", { name: "Proposals, 5 waiting" })).toHaveTextContent("5");
  });

  it("adds no lessons for a member, who may not read them", async () => {
    waitingServer([403, { detail: "lesson.not_allowed" }]);
    render(<Harness />);
    expect(await screen.findByRole("tab", { name: "Proposals, 4 waiting" })).toBeInTheDocument();
  });

  it("follows the Lessons section: accepting the last candidate takes it off the count", async () => {
    const accepted: Lesson = { ...CANDIDATE, status: "active" };
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string) => {
        if (path === "/api/workspaces/shop/lessons/read") {
          return Promise.resolve(new Response(JSON.stringify({ may_decide: true, lessons: [CANDIDATE] }), { status: 200 }));
        }
        if (path === `/api/workspaces/shop/lessons/${CANDIDATE.id}/accept`) {
          return Promise.resolve(new Response(JSON.stringify(accepted), { status: 200 }));
        }
        return Promise.resolve(new Response("{}", { status: 500 }));
      }),
    );
    render(<Harness start="proposals" />);
    expect(await screen.findByRole("tab", { name: "Proposals, 1 waiting" })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: /^Accept/ }));
    expect(await screen.findByRole("tab", { name: "Proposals" })).toHaveTextContent(/^Proposals$/);
  });

  it("shows no count when nothing waits, or while it cannot be read", () => {
    render(<Harness />);
    expect(screen.getByRole("tab", { name: "Proposals" })).toHaveTextContent(/^Proposals$/);
  });

  it("holds the agents' proposals, the email reply drafts and the chain results in one place", async () => {
    waitingServer();
    render(<Harness start="proposals" />);
    expect(await screen.findByRole("region", { name: "Agent proposals" })).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Email reply drafts" })).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Chain results" })).toBeInTheDocument();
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

// One agent asking where the Chairman reads (Project), one already answered; everything else fails.
const ASKS = {
  id: "11111111-2222-4333-8444-555555555555",
  author: "agent",
  role: "writer",
  kind: "request",
  body: "Which headline do you prefer?",
  posted_at: "2026-12-03T09:00:00Z",
  channel: "project",
  thread_id: "11111111-2222-4333-8444-555555555555",
  answers: false,
  thread_closed: false,
  customer_side: false,
};

function boardServer(messages: unknown[]) {
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) => {
      if (path === "/api/workspaces/shop/board" && init?.method === "POST") {
        const kept = { ...ASKS, id: "22222222-2222-4333-8444-555555555555", author: "chairman", role: null, kind: "discussion", answers: true };
        return Promise.resolve(new Response(JSON.stringify({ message: kept }), { status: 201 }));
      }
      if (path === "/api/workspaces/shop/board") {
        return Promise.resolve(new Response(JSON.stringify({ messages }), { status: 200 }));
      }
      return Promise.resolve(new Response("{}", { status: 500 }));
    }),
  );
}

describe("the Messages tab", () => {
  it("shows how many agents ask you something on the tab itself", async () => {
    boardServer([ASKS]);
    render(<Harness />);
    const tab = await screen.findByRole("tab", { name: "Messages, 1 asking you" });
    expect(tab).toHaveTextContent("1");
  });

  it("shows no count when nothing waits for your answer", async () => {
    boardServer([]);
    render(<Harness />);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getByRole("tab", { name: "Messages" })).toHaveTextContent(/^Messages$/);
  });

  it("drops the count after you reply", async () => {
    boardServer([ASKS]);
    render(<Harness start="messages" />);
    await screen.findByRole("tab", { name: "Messages, 1 asking you" });
    const waiting = await screen.findByRole("list", { name: "Waiting for your answer" });
    await userEvent.click(within(waiting).getByRole("button", { name: "Reply" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Your message" }), "The first one.");
    await userEvent.click(screen.getByRole("button", { name: "Send reply" }));
    expect(await screen.findByRole("tab", { name: "Messages" })).toHaveTextContent(/^Messages$/);
  });
});
