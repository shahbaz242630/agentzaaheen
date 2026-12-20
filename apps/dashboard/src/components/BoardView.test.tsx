import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { BoardMessage, Card, ChainResults, ProjectDetail, ProjectSummary, Proposal, WorkspaceAgents } from "../api";
import { BoardView, INSTALL_WORKSPACE } from "./BoardView";
import { actionCount, greeting, healthSentence, keyFigure, spendThisMonth, waitingSentence, weekMinutes } from "./homeData";

// 03:00 UTC is 07:00 in Dubai.
const NOW = new Date("2026-12-05T03:00:00Z");
const now = () => NOW;

const SAGE: ProjectSummary = { id: "sage", name: "Sage", summary: "Notes app", health: "ok", escalations: 0, sample: false, live: false };
const ROOK: ProjectSummary = { id: "rook", name: "Rook", summary: "Chess site", health: "warn", escalations: 2, sample: true, live: false };

const NO_AGENTS: WorkspaceAgents = { enabled: false, cap_minor: null, spent_minor: 0, agents: [], switches: false };

function card(over: Partial<Card>): Card {
  return {
    id: "revenue",
    title: "Revenue",
    source: "Paddle",
    freshness: "fresh",
    last_success_at: "2026-12-05T02:00:00Z",
    sample: false,
    connected: true,
    metrics: [{ label: "MRR", value: { kind: "money", minor: 124000, currency: "USD" }, detail: null }],
    entries: [],
    ...over,
  };
}

const PROPOSAL: Proposal = {
  id: "0c6f2f7e-3d5e-4a8b-9c1d-2e3f4a5b6c7d",
  run_id: "1c6f2f7e-3d5e-4a8b-9c1d-2e3f4a5b6c7d",
  tool: "mcp.call",
  server: "github",
  server_tool: "<b>merge_pull_request</b>",
  arguments: {},
  status: "proposed",
  held: false,
  tainted: false,
  approved_at: null,
  finished_at: null,
  outcome: null,
  created_at: "2026-12-05T02:20:00Z",
  reached: null,
};

const MINUTES: BoardMessage = {
  id: "2c6f2f7e-3d5e-4a8b-9c1d-2e3f4a5b6c7d",
  author: "secretary",
  role: null,
  kind: "discussion",
  body: "Weekly meeting minutes for Sage, week to Mon 1 Dec. <i>2 messages</i> in 1 conversation, 1 new.",
  posted_at: "2026-12-01T04:00:00Z",
  channel: "board",
  thread_id: "3c6f2f7e-3d5e-4a8b-9c1d-2e3f4a5b6c7d",
  answers: false,
  thread_closed: false,
  customer_side: false,
};

// How many chain results wait in a workspace (the list itself is the Proposals tab's; Home only counts).
const chainResults = (undecided: number): ChainResults => ({ connected: true, undecided, results: [] });

type Answers = Record<string, unknown>;

// An error answer, made fresh for each call (a Response's body can be read only once).
class Refusal {
  constructor(
    readonly status: number,
    readonly detail: unknown,
  ) {}
}

function serve(answers: Answers) {
  const fetch = vi.fn((path: string) => {
    if (path in answers) {
      const body = answers[path];
      if (body instanceof Refusal) return Promise.resolve(new Response(JSON.stringify(body.detail), { status: body.status }));
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    }
    return Promise.resolve(new Response("{}", { status: 500 }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

const BASE: Answers = {
  "/api/summaries": { connected: false, workspaces: {} },
  "/api/briefings": { connected: false, briefings: [] },
  "/api/workspaces/sage/agents": { ...NO_AGENTS, spent_minor: 150 },
  "/api/workspaces/rook/agents": { ...NO_AGENTS, spent_minor: 25 },
  "/api/workspaces/sage": { project: SAGE, cards: [card({})] } satisfies ProjectDetail,
  "/api/workspaces/rook": {
    project: ROOK,
    cards: [card({ id: "code", title: "Code", sample: true, metrics: [{ label: "Open issues", value: { kind: "count", value: 7 }, detail: null }] })],
  } satisfies ProjectDetail,
  "/api/workspaces/sage/proposals": { proposals: [PROPOSAL] },
  "/api/workspaces/rook/proposals": new Refusal(503, { detail: "proposals.read_only" }),
  "/api/workspaces/sage/board": { messages: [MINUTES] },
  "/api/workspaces/rook/board": { messages: [] },
  "/api/workspaces/sage/emails-waiting": { waiting: 0, severe: 0 },
  "/api/workspaces/rook/emails-waiting": { waiting: 0, severe: 0 },
  "/api/workspaces/sage/chain-results": chainResults(0),
  "/api/workspaces/rook/chain-results": new Refusal(503, { detail: "chain_result.not_connected" }),
};

function show(answers: Answers = BASE) {
  serve(answers);
  const onOpen = vi.fn();
  render(
    <BoardView
      workspaces={[SAGE, ROOK]}
      registry={null}
      onOpen={onOpen}
      onCustomize={vi.fn()}
      notice={null}
      onChanged={vi.fn()}
      onAdded={vi.fn()}
      now={now}
    />,
  );
  return onOpen;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

// Home's sections sit behind tabs: open one by its name (the tab also carries a count).
async function openTab(name: string) {
  await userEvent.click(screen.getByRole("tab", { name: new RegExp(`^${name}`) }));
}

describe("the Home screen", () => {
  it("greets by the time in Dubai and gives the three headline figures from real data", async () => {
    show();
    expect(screen.getByRole("heading", { level: 1, name: "Good morning. 07:00 Dubai." })).toBeInTheDocument();
    expect(screen.getByText("1 of 2 projects is all good; 1 needs a look.")).toBeInTheDocument();
    const figures = screen.getByText("projects all good").closest("dl");
    expect(figures).not.toBeNull();
    // 2 things escalated in Rook + 1 waiting proposal (items, not projects); spend is every workspace's month.
    expect(await screen.findByText("$1.75")).toBeInTheDocument();
    expect(screen.getByText("1/2")).toBeInTheDocument();
    expect(await screen.findByText(/Sage has 1 proposal waiting for your approval/)).toBeInTheDocument();
    expect(await within(figures as HTMLElement).findByText("3")).toBeInTheDocument();
  });

  it("shows each project's health in words and one key number, live or marked as sample", async () => {
    show();
    await openTab("Connected projects");
    const tiles = screen.getByRole("region", { name: "Project health" });
    const sage = within(tiles).getByRole("button", { name: /Sage/ });
    expect(sage).toHaveTextContent("All good");
    expect(await within(sage).findByText("$1,240")).toBeInTheDocument();
    expect(within(sage).getByText("live")).toBeInTheDocument();
    const rook = within(tiles).getByRole("button", { name: /Rook/ });
    expect(rook).toHaveTextContent("Needs a look");
    expect(await within(rook).findByText("SAMPLE DATA")).toBeInTheDocument();
    expect(rook).toHaveTextContent("Not connected yet");
    expect(rook).toHaveTextContent("2 waiting for you");
  });

  it("lists a waiting proposal under Action required, as plain text, and sends you to the project to approve it", async () => {
    const onOpen = show();
    await openTab("Action required");
    const needs = screen.getByRole("region", { name: "Action required" });
    expect(await within(needs).findByText("Proposal: <b>merge_pull_request</b>")).toBeInTheDocument();
    // Never approved from Home: only the project's own panel asks for Windows Hello.
    expect(within(needs).queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
    await userEvent.click(within(needs).getByRole("button", { name: "Review in Sage" }));
    expect(onOpen).toHaveBeenCalledWith("sage", "proposals");
    // No database for Rook's proposals is "none", not a failure.
    expect(needs).not.toHaveTextContent("could not be checked");
  });

  it("says which projects' proposals could not be checked", async () => {
    show({ ...BASE, "/api/workspaces/rook/proposals": new Refusal(500, {}) });
    await openTab("Action required");
    const needs = screen.getByRole("region", { name: "Action required" });
    expect(await within(needs).findByText("Proposals could not be checked for Rook.")).toBeInTheDocument();
  });

  it("counts Urgent projects and emails waiting for a person as items, and leads to where each is dealt with", async () => {
    const onOpen = vi.fn();
    serve({
      ...BASE,
      "/api/workspaces/sage/emails-waiting": { waiting: 3, severe: 1 },
      "/api/workspaces/rook/proposals": { proposals: [] },
    });
    const urgent: ProjectSummary = { ...ROOK, health: "alert", escalations: 0 };
    render(
      <BoardView
        workspaces={[SAGE, urgent]}
        registry={null}
        onOpen={onOpen}
        onCustomize={vi.fn()}
        notice={null}
        onChanged={vi.fn()}
        onAdded={vi.fn()}
        now={now}
      />,
    );
    // 1 Urgent project + 3 emails + 1 proposal = 5 items (2 projects).
    const figures = screen.getByText("projects all good").closest("dl") as HTMLElement;
    expect(await within(figures).findByText("5")).toBeInTheDocument();
    expect(await screen.findByText(/Sage has 1 proposal waiting for your approval and 3 emails from the last 7 days waiting for a person/)).toBeInTheDocument();
    await openTab("Action required");
    const needs = screen.getByRole("region", { name: "Action required" });
    expect(within(needs).getByText("5 items")).toBeInTheDocument();
    expect(within(needs).getByText("Rook is Urgent.")).toBeInTheDocument();
    expect(within(needs).getByText("3 emails in Sage from the last 7 days are waiting for a person.")).toBeInTheDocument();
    expect(needs).toHaveTextContent("1 severe");
    await userEvent.click(within(needs).getByRole("button", { name: "Open Rook's Overview" }));
    expect(onOpen).toHaveBeenLastCalledWith("rook", "overview");
    await userEvent.click(within(needs).getByRole("button", { name: "Open Sage's Email" }));
    expect(onOpen).toHaveBeenLastCalledWith("sage", "email");
  });

  it("lists Healthchecks checks that belong to no project as one item that leads to Customize", async () => {
    const onCustomize = vi.fn();
    serve({
      ...BASE,
      "/api/workspaces/rook/proposals": { proposals: [] },
      "/api/assignments": {
        available: true,
        checked: true,
        count: 2,
        groups: [
          {
            connector: "healthchecks",
            display_name: "Healthchecks",
            items: [
              { key: "k1", name: "Mystery job", slug: "mystery", status: "down" },
              { key: "k2", name: null, slug: "other", status: "up" },
            ],
          },
        ],
        projects: [],
      },
    });
    render(
      <BoardView
        workspaces={[SAGE, ROOK]}
        registry={null}
        onOpen={vi.fn()}
        onCustomize={onCustomize}
        notice={null}
        onChanged={vi.fn()}
        onAdded={vi.fn()}
        now={now}
      />,
    );
    expect(await screen.findByText(/2 Healthchecks checks belong to no project\./)).toBeInTheDocument();
    await openTab("Action required");
    const needs = screen.getByRole("region", { name: "Action required" });
    expect(within(needs).getByText("2 Healthchecks checks belong to no project.")).toBeInTheDocument();
    expect(within(needs).queryByText("Mystery job")).toBeNull(); // names stay on Customize
    await userEvent.click(within(needs).getByRole("button", { name: "Choose" }));
    expect(onCustomize).toHaveBeenCalledExactlyOnceWith("projects");
  });

  it("shows no checks item, and no error, to someone not allowed to see check names", async () => {
    serve({
      ...BASE,
      "/api/workspaces/rook/proposals": new Refusal(500, {}),
      "/api/assignments": new Refusal(403, { detail: "assign.not_allowed" }),
    });
    render(
      <BoardView
        workspaces={[SAGE, ROOK]}
        registry={null}
        onOpen={vi.fn()}
        onCustomize={vi.fn()}
        notice={null}
        onChanged={vi.fn()}
        onAdded={vi.fn()}
        now={now}
      />,
    );
    await openTab("Action required");
    const needs = screen.getByRole("region", { name: "Action required" });
    expect(await within(needs).findByText("Proposals could not be checked for Rook.")).toBeInTheDocument();
    expect(screen.queryByText(/Healthchecks|check names|assign/)).toBeNull();
  });

  it("never counts emails it could not read, and says which projects it could not check", async () => {
    show({ ...BASE, "/api/workspaces/sage/emails-waiting": new Refusal(503, { detail: "emails_waiting.store_unavailable" }) });
    await openTab("Action required");
    const needs = screen.getByRole("region", { name: "Action required" });
    expect(await within(needs).findByText("Emails could not be checked for Sage.")).toBeInTheDocument();
    expect(within(needs).getByText("3 items")).toBeInTheDocument(); // Rook's 2 escalated + Sage's proposal
    expect(needs).not.toHaveTextContent("waiting for a person");
  });

  it("counts chain results waiting for a decision and leads to the project's Proposals tab", async () => {
    const onOpen = show({ ...BASE, "/api/workspaces/sage/chain-results": chainResults(2) });
    // Rook's 2 escalated + Sage's proposal + Sage's 2 chain results = 5 items.
    const figures = screen.getByText("projects all good").closest("dl") as HTMLElement;
    expect(await within(figures).findByText("5")).toBeInTheDocument();
    expect(await screen.findByText(/Sage has 1 proposal waiting for your approval and 2 chain results waiting for your decision/)).toBeInTheDocument();
    await openTab("Action required");
    const needs = screen.getByRole("region", { name: "Action required" });
    expect(within(needs).getByText("5 items")).toBeInTheDocument();
    expect(within(needs).getByText("2 chain results in Sage are waiting for your decision.")).toBeInTheDocument();
    // Decided on the Proposals tab, never from Home.
    expect(within(needs).queryByRole("button", { name: /Accept/ })).not.toBeInTheDocument();
    await userEvent.click(within(needs).getByRole("button", { name: "Open Sage's Proposals" }));
    expect(onOpen).toHaveBeenLastCalledWith("sage", "proposals");
  });

  it("never counts chain results it could not read, and says which projects it could not check", async () => {
    show({ ...BASE, "/api/workspaces/sage/chain-results": new Refusal(503, { detail: "chain_result.store_unavailable" }) });
    await openTab("Action required");
    const needs = screen.getByRole("region", { name: "Action required" });
    expect(await within(needs).findByText("Chain results could not be checked for Sage.")).toBeInTheDocument();
    expect(within(needs).getByText("3 items")).toBeInTheDocument(); // Rook's 2 escalated + Sage's proposal
    expect(needs).not.toHaveTextContent("chain results in");
  });

  it("shows this week's minutes as plain text and opens the project for the rest", async () => {
    const onOpen = show();
    await openTab("Board minutes");
    const minutes = screen.getByRole("region", { name: "This week's board minutes" });
    expect(await within(minutes).findByText(/<i>2 messages<\/i>/)).toBeInTheDocument();
    await userEvent.click(within(minutes).getByRole("button", { name: "Read the full minutes in Sage" }));
    expect(onOpen).toHaveBeenCalledWith("sage");
  });

  it("draws no hourly cells it has no record for: the last day is each project's daily summary", async () => {
    show();
    await openTab("Daily summary");
    const day = screen.getByRole("region", { name: "Last 24 hours" });
    expect(await within(day).findAllByText("Daily summary: not set up yet")).toHaveLength(2);
    expect(within(day).queryByRole("img")).not.toBeInTheDocument();
  });

  it("shows only the greeting until a tab is opened, and a second click closes it", async () => {
    show();
    expect(screen.queryByRole("tabpanel")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Project health" })).not.toBeInTheDocument();
    const names = screen.getAllByRole("tab").map((tab) => tab.textContent.replace(/\d+$/, ""));
    expect(names).toEqual(["Connected projects", "Daily summary", "Action required", "Morning briefings", "Board minutes"]);
    await openTab("Action required");
    expect(screen.getByRole("tabpanel")).toBeInTheDocument();
    await openTab("Action required");
    expect(screen.queryByRole("tabpanel")).not.toBeInTheDocument();
  });
});

describe("the Home screen's figures", () => {
  it("greets by the hour in Dubai", () => {
    expect(greeting(new Date("2026-12-05T03:00:00Z"))).toEqual({ hello: "Good morning.", time: "07:00 Dubai." });
    expect(greeting(new Date("2026-12-05T10:30:00Z")).hello).toBe("Good afternoon.");
    expect(greeting(new Date("2026-12-05T16:00:00Z")).hello).toBe("Good evening.");
  });

  it("greets by the hour in the saved time zone, named after its place", () => {
    // 03:00 UTC on 5 Dec is 22:00 on 4 Dec in New York.
    expect(greeting(new Date("2026-12-05T03:00:00Z"), "America/New_York")).toEqual({
      hello: "Good evening.",
      time: "22:00 New York.",
    });
    expect(greeting(new Date("2026-12-05T14:00:00Z"), "America/New_York").hello).toBe("Good morning.");
    expect(greeting(new Date("2026-12-05T03:00:00Z"), "Mars/Olympus").time).toBe("07:00 Dubai."); // never broken
  });

  it("takes a tile's number from a fresh real card before a sample one, never from a stale one", () => {
    const stale = card({ freshness: "stale", metrics: [{ label: "MRR", value: { kind: "unknown", reason: "freshness.stale" }, detail: null }] });
    const sample = card({ id: "code", title: "Code", sample: true, metrics: [{ label: "Open issues", value: { kind: "count", value: 3 }, detail: null }] });
    expect(keyFigure({ project: SAGE, cards: [sample, card({})] })).toEqual({ value: "$1,240", label: "MRR · Revenue", live: true });
    expect(keyFigure({ project: SAGE, cards: [stale, sample] })).toEqual({ value: "3", label: "Open issues · Code", live: false });
    expect(keyFigure({ project: SAGE, cards: [stale] })).toBeNull();
  });

  it("says spend is unknown until every workspace's agents are read", () => {
    expect(spendThisMonth([SAGE, ROOK], { sage: NO_AGENTS })).toBeNull();
    expect(spendThisMonth([SAGE, ROOK], { sage: NO_AGENTS, rook: "failed" })).toBeNull();
    expect(spendThisMonth([SAGE], { sage: { ...NO_AGENTS, spent_minor: 99 } })).toBe("$0.99");
  });

  it("adds up every item that needs the Chairman, leaving out what could not be read", () => {
    const urgent: ProjectSummary = { ...SAGE, id: "lark", name: "Lark", health: "alert" };
    expect(actionCount([SAGE], {}, {}, 0)).toBe(0);
    expect(actionCount([urgent], {}, {}, 0)).toBe(1);
    expect(actionCount([ROOK], {}, {}, 1)).toBe(3); // 2 escalated + 1 Customize request
    expect(actionCount([SAGE], { sage: [PROPOSAL] }, { sage: { waiting: 4, severe: 2 } }, 0)).toBe(5);
    expect(actionCount([SAGE], { sage: "failed" }, { sage: "failed" }, 0)).toBe(0);
    expect(actionCount([SAGE, urgent], {}, { sage: { waiting: 1, severe: 0 } }, 0)).toBe(2);
    expect(actionCount([SAGE, ROOK], {}, {}, 0, { sage: chainResults(3), rook: "failed" })).toBe(5); // 3 + Rook's 2 escalated
    expect(actionCount([SAGE], {}, {}, 0, { sage: { connected: false, undecided: 4, results: [] } })).toBe(0);
  });

  it("words the headline honestly", () => {
    expect(healthSentence([SAGE])).toBe("All 1 project is all good.");
    expect(healthSentence([SAGE, { ...ROOK, health: "unknown" }])).toBe("1 of 2 projects is all good; 1 unknown.");
    const none = { sage: { waiting: 0, severe: 0 } };
    expect(waitingSentence([SAGE], { sage: [] }, 0, none, { sage: "failed" })).toBe("Nothing is waiting for you.");
    expect(waitingSentence([ROOK], {}, 1)).toBe("Rook has 2 things escalated to you; 1 Customize request waits for you.");
    expect(waitingSentence([SAGE], {}, 0, {}, { sage: chainResults(1) })).toBe("Sage has 1 chain result waiting for your decision.");
    expect(waitingSentence([SAGE], { sage: "failed" }, 0, { sage: "failed" }, { sage: "failed" })).toBe("Nothing is waiting for you.");
  });

  it("says it is still checking, not that nothing waits, while a project's reads have not answered", () => {
    expect(waitingSentence([SAGE], {}, 0)).toBe("Checking what is waiting…");
    expect(waitingSentence([SAGE], { sage: [] }, 0, {}, { sage: "failed" })).toBe("Checking what is waiting…"); // emails not in yet
    expect(waitingSentence([SAGE], { sage: [] }, 0, { sage: { waiting: 0, severe: 0 } })).toBe("Checking what is waiting…"); // chains
    expect(waitingSentence([], {}, 0)).toBe("Nothing is waiting for you.");
  });

  it("finds only the Board Secretary's minutes from the last 7 days", () => {
    const old = { ...MINUTES, posted_at: "2026-11-20T04:00:00Z" };
    const agent = { ...MINUTES, author: "agent" as const };
    expect(weekMinutes([old, agent], NOW)).toBeNull();
    expect(weekMinutes([old, MINUTES], NOW)).toBe(MINUTES);
  });
});

describe("a fresh install's Home screen", () => {
  // What a fresh install's database holds: only Agent Zaaheen's own workspace (white label, G4).
  const OWN: ProjectSummary = {
    id: INSTALL_WORKSPACE,
    name: "Agent Zaaheen",
    summary: "No data yet",
    health: "unknown",
    escalations: 0,
    sample: false,
    live: false,
  };

  function showOnly(workspaces: ProjectSummary[]) {
    serve({
      ...BASE,
      [`/api/workspaces/${INSTALL_WORKSPACE}`]: { project: OWN, cards: [] } satisfies ProjectDetail,
      [`/api/workspaces/${INSTALL_WORKSPACE}/agents`]: NO_AGENTS,
      [`/api/workspaces/${INSTALL_WORKSPACE}/proposals`]: { proposals: [] },
      [`/api/workspaces/${INSTALL_WORKSPACE}/board`]: { messages: [] },
      "/api/github/repos": { repos: [], connected: false },
    });
    render(
      <BoardView
        workspaces={workspaces}
        registry={null}
        onOpen={vi.fn()}
        onCustomize={vi.fn()}
        notice={null}
        onChanged={vi.fn()}
        onAdded={vi.fn()}
        now={now}
      />,
    );
  }

  it.each([
    ["only its own workspace", [OWN]],
    ["nothing at all", []],
  ])("welcomes you and leads to adding a first project when there is %s", async (_name, workspaces) => {
    showOnly(workspaces);
    const welcome = screen.getByRole("region", { name: "Add your first project" });
    expect(welcome).toHaveTextContent("Agent Zaaheen looks after your projects");
    // No tiles, so nothing that is not the customer's own is shown as a project.
    expect(screen.queryByRole("region", { name: "Project health" })).not.toBeInTheDocument();
    await userEvent.click(within(welcome).getByRole("button", { name: "Add a project" }));
    expect(await within(welcome).findByLabelText("Project name")).toBeInTheDocument();
  });

  it("shows the tiles and no welcome once the customer has a project of their own", async () => {
    showOnly([OWN, SAGE]);
    expect(screen.queryByRole("region", { name: "Add your first project" })).not.toBeInTheDocument();
    await openTab("Connected projects");
    const tiles = screen.getByRole("region", { name: "Project health" });
    expect(within(tiles).getByRole("button", { name: /Sage/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add a project" })).toBeInTheDocument();
  });
});
