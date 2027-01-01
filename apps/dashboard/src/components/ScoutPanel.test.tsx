import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentOut, RoleAdvice, RoleChoice, ScoutView, SetupOut, WorkspaceAgents } from "../api";
import { AgentsPanel } from "./AgentsPanel";
import { ScoutPanel } from "./ScoutPanel";

const SCOUT = "/api/workspaces/sage/scout";
const AGENTS = "/api/workspaces/sage/agents";
const SETUP = "/api/workspaces/sage/setup";
const OPEN: SetupOut = {
  connected: true,
  approved: null,
  may_approve: true,
  may_board: true,
  claude_key: true,
  zone: "Asia/Dubai",
  taken: [],
  latest_here: null,
  free: ["20:00", "20:20", "20:40"],
  unserved: [],
};

const ROLES: RoleChoice[] = [
  { id: "monitoring", title: "Monitoring", mission: "Watch.", permission: "read", tools: [] },
  { id: "analytics", title: "Analytics", mission: "Count.", permission: "read", tools: [] },
  { id: "marketing", title: "Marketing", mission: "Promote.", permission: "draft", tools: [] },
  { id: "finance", title: "Finance", mission: "Money.", permission: "draft", tools: [] },
  { id: "legal", title: "Legal", mission: "Contracts.", permission: "draft", tools: [] },
];

function advice(role_id: string, title: string, recommend: boolean, extra: Partial<RoleAdvice> = {}): RoleAdvice {
  return {
    role_id,
    title,
    recommend,
    reason: recommend ? `${title} is needed.` : `No sign that ${title} is needed yet.`,
    files: recommend ? [".github/workflows/ci.yml"] : [],
    removed_files: 0,
    downgraded: false,
    ...extra,
  };
}

const NONE: ScoutView = {
  connected: true,
  state: "none",
  stage: null,
  repo: "acme/sage",
  branch: null,
  started_at: null,
  finished_at: null,
  reason: null,
  report: null,
};
const RUNNING: ScoutView = {
  ...NONE,
  state: "running",
  stage: "thinking",
  branch: "main",
  started_at: "2026-10-24T20:00:00+00:00",
};
const DONE: ScoutView = {
  ...RUNNING,
  state: "done",
  stage: "finished",
  finished_at: "2026-10-24T20:05:00+00:00",
  report: {
    summary: "Sage is a small web app with a database.",
    roles: [
      advice("monitoring", "Monitoring", true, { files: [".github/workflows/ci.yml", "wrangler.jsonc"] }),
      advice("analytics", "Analytics", true, { removed_files: 1 }),
      advice("marketing", "Marketing", false, { downgraded: true, reason: "The README says so." }),
      advice("finance", "Finance", false),
    ],
    not_reviewed: ["legal"],
    suggested_providers: [{ name: "Plausible", files: ["src/analytics.ts"] }],
    notes: ["1 cited file(s) do not exist in the repository and were removed."],
    brief: "What it is: Sage helps people plan meals.",
    claims: [{ part: "what", text: "Sage helps people plan meals.", file: "README.md", quote: "helps people plan meals", check: "" }],
    documents: ["README.md", "docs/pricing.md"],
  },
};

function agent(role_id: string, title: string): AgentOut {
  return {
    id: `11111111-2222-4333-8444-${String(ROLES.findIndex((r) => r.id === role_id)).padStart(12, "0")}`,
    role_id,
    title,
    enabled: false,
    model: "local-gemma",
    cap_minor: null,
    spent_minor: 0,
    newer_version: false,
    tools: [],
  };
}
const EMPTY: WorkspaceAgents = { enabled: false, cap_minor: null, spent_minor: 0, agents: [], switches: true };
const withAgents = (...agents: AgentOut[]): WorkspaceAgents => ({ ...EMPTY, agents });

type Route = [status: number, body: unknown];

// A pretend server: each GET or POST answers the next reply queued for it (the last one repeats).
function serve(routes: Record<string, Route[]>) {
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${path}`;
    const queue = routes[key] ?? (path === "/api/roles" ? [[200, ROLES] as Route] : key === `GET ${SETUP}` ? [[200, OPEN] as Route] : undefined);
    const [status, body] = (queue && queue.length > 1 ? queue.shift() : queue?.[0]) ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function calls(fetch: ReturnType<typeof serve>, method: string) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][])
    .filter(([, init]) => (init?.method ?? "GET") === method)
    .map(([path, init]) => ({ path, body: init?.body === undefined ? null : (JSON.parse(init.body as string) as unknown) }));
}

const scoutBox = async () => screen.findByRole("region", { name: "The scout" });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the scout on the Agents tab", () => {
  it("says what it needs when it is not connected, and offers no Ask button", async () => {
    serve({ [`GET ${SCOUT}`]: [[200, { ...NONE, connected: false, repo: null }]], [`GET ${AGENTS}`]: [[200, EMPTY]] });
    render(<AgentsPanel slug="sage" name="Sage" />);
    const box = await scoutBox();
    expect(within(box).getByText(/needs the database, a way to read GitHub and the local model/)).toBeInTheDocument();
    expect(within(box).queryByRole("button")).not.toBeInTheDocument();
    expect(within(box).getByText("Folder: not connected yet")).toBeInTheDocument();
  });

  it("asks the scout, shows how far it is, and reads again until it is done", async () => {
    const fetch = serve({
      [`GET ${SCOUT}`]: [[200, NONE], [200, RUNNING], [200, DONE]],
      [`POST ${SCOUT}`]: [[202, { ...RUNNING, stage: "reading" }]],
      [`GET ${AGENTS}`]: [[200, EMPTY]],
    });
    render(<AgentsPanel slug="sage" name="Sage" />);
    const box = await scoutBox();
    await userEvent.click(within(box).getByRole("button", { name: "Ask the scout" }));
    expect(await within(box).findByText(/Reading the repository/)).toBeInTheDocument();
    expect(await within(box).findByText(/The local model is thinking/, {}, { timeout: 8000 })).toBeInTheDocument();
    expect(await within(box).findByText(DONE.report?.summary ?? "", {}, { timeout: 8000 })).toBeInTheDocument();
    expect(calls(fetch, "POST")).toEqual([{ path: SCOUT, body: {} }]);
    expect(within(box).getByRole("listitem", { current: "step" })).toHaveTextContent("Check and approve");
  }, 20_000);

  it("reads again while the run is going, and stops once it has ended", async () => {
    const fetch = serve({ [`GET ${SCOUT}`]: [[200, RUNNING], [200, RUNNING], [200, DONE]] });
    render(<ScoutPanel slug="sage" name="Sage" roles={ROLES} given={new Set()} busy={false} onApproved={vi.fn()} pollMs={20} />);
    await screen.findByText(DONE.report?.summary ?? "");
    await new Promise((done) => setTimeout(done, 300));
    expect(calls(fetch, "GET").filter((c) => c.path === SCOUT)).toHaveLength(3);
  });

  it("ticks what it recommends, with the reason and the files code checked", async () => {
    serve({ [`GET ${SCOUT}`]: [[200, DONE]], [`GET ${AGENTS}`]: [[200, EMPTY]] });
    render(<AgentsPanel slug="sage" name="Sage" />);
    const box = await scoutBox();
    const monitoring = within(box).getByRole("checkbox", { name: "Monitoring" });
    expect(monitoring).toBeChecked();
    expect(monitoring).toHaveAccessibleDescription("Monitoring is needed.");
    expect(within(box).getByText("Found: .github/workflows/ci.yml, wrangler.jsonc")).toBeInTheDocument();
    expect(within(box).getByText("Code removed 1 file name that does not exist.")).toBeInTheDocument();
    expect(within(box).getByText(/Checked by code: 1 cited file/)).toBeInTheDocument();
    expect(within(box).getByText("src/analytics.ts").closest("li")).toHaveTextContent("Plausible: src/analytics.ts");
    expect(await within(box).findByRole("group", { name: "Monitoring" })).toBeInTheDocument();
    expect(within(box).getByRole("group", { name: "Analytics" })).toBeInTheDocument();
  });

  it("lists every other role in the library, saying why it is not recommended", async () => {
    serve({ [`GET ${SCOUT}`]: [[200, DONE]], [`GET ${AGENTS}`]: [[200, EMPTY]] });
    render(<AgentsPanel slug="sage" name="Sage" />);
    const library = within(await scoutBox()).getByRole("complementary", { name: "Add more from the library" });
    expect(within(library).getByText("Not recommended: no evidence in the code, only in the docs.")).toBeInTheDocument();
    expect(within(library).getByText("No sign that Finance is needed yet.")).toBeInTheDocument();
    expect(within(library).getByText("Not reviewed by the scout.")).toBeInTheDocument();
    expect(within(library).queryByText("Monitoring")).not.toBeInTheDocument();
    await userEvent.type(within(library).getByLabelText("Search 3 roles"), "fin");
    expect(within(library).getAllByRole("listitem")).toHaveLength(1);
    expect(within(library).getByText("Finance")).toBeInTheDocument();
  });

  it("+ adds a role the scout did not recommend, and the setup follows", async () => {
    serve({ [`GET ${SCOUT}`]: [[200, DONE]], [`GET ${AGENTS}`]: [[200, EMPTY]] });
    render(<AgentsPanel slug="sage" name="Sage" />);
    const box = await scoutBox();
    await userEvent.click(within(box).getByRole("button", { name: "Add Finance" }));
    expect(within(box).getByRole("button", { name: "Remove Finance" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(within(box).getByRole("checkbox", { name: "Analytics" }));
    expect(await within(box).findByRole("group", { name: "Finance" })).toBeInTheDocument();
    expect(within(box).queryByRole("group", { name: "Analytics" })).not.toBeInTheDocument();
  });

  it("a role the workspace already has is shown as there, and is no part of the new setup", async () => {
    serve({ [`GET ${SCOUT}`]: [[200, DONE]], [`GET ${AGENTS}`]: [[200, withAgents(agent("monitoring", "Monitoring"))]] });
    render(<AgentsPanel slug="sage" name="Sage" />);
    const box = await scoutBox();
    expect(within(box).getByText("Already in this workspace")).toBeInTheDocument();
    expect(await within(box).findByRole("group", { name: "Analytics" })).toBeInTheDocument();
    expect(within(box).queryByRole("group", { name: "Monitoring" })).not.toBeInTheDocument();
  });

  it("approving sets the project up, says so above the agents, and shows them", async () => {
    const fetch = serve({
      [`GET ${SCOUT}`]: [[200, DONE]],
      [`GET ${AGENTS}`]: [[200, EMPTY], [200, withAgents(agent("monitoring", "Monitoring"))]],
      [`PUT ${SETUP}`]: [[200, OPEN]],
    });
    render(<AgentsPanel slug="sage" name="Sage" />);
    await userEvent.click(await within(await scoutBox()).findByRole("button", { name: "Approve with Windows Hello" }));
    expect(await screen.findByText(/Sage is set up. Agents with a schedule start by themselves/)).toBeInTheDocument();
    expect(await screen.findByRole("switch", { name: "Monitoring agent" })).toBeInTheDocument();
    expect(calls(fetch, "PUT")).toHaveLength(1);
    expect(calls(fetch, "POST")).toEqual([]);
  });

  it("a first approval does not close the scout's part, so what it says stays in view", async () => {
    serve({
      [`GET ${SCOUT}`]: [[200, DONE]],
      [`GET ${AGENTS}`]: [[200, EMPTY], [200, withAgents(agent("monitoring", "Monitoring"))]],
      [`PUT ${SETUP}`]: [[200, OPEN]],
    });
    render(<AgentsPanel slug="sage" name="Sage" />);
    await userEvent.click(await within(await scoutBox()).findByRole("button", { name: "Approve with Windows Hello" }));
    expect(await screen.findByRole("switch", { name: "Monitoring agent" })).toBeInTheDocument();
    expect(screen.getByText(/^Approved and saved\./)).toBeVisible();
    const part = screen.getByText("Set up Sage with the scout").closest("details");
    expect(part).toHaveAttribute("open");
    await userEvent.click(screen.getByText("Set up Sage with the scout"));
    await waitFor(() => {
      expect(part).not.toHaveAttribute("open"); // the person may still close it
    });
  });

  it("a toggle that changes nothing is not the person's: the part still closes when a + adds the first agent", async () => {
    const one = withAgents(agent("monitoring", "Monitoring"));
    serve({ [`GET ${SCOUT}`]: [[200, NONE]], [`GET ${AGENTS}`]: [[200, EMPTY]], [`POST ${AGENTS}`]: [[200, one]] });
    render(<AgentsPanel slug="sage" name="Sage" />);
    await scoutBox();
    const part = screen.getByText("Set up Sage with the scout").closest("details") as HTMLDetailsElement;
    expect(part).toHaveAttribute("open");
    fireEvent(part, new Event("toggle")); // as a browser does when it first shows the part open
    await userEvent.click(screen.getByRole("button", { name: "Add the Monitoring agent" }));
    expect(await screen.findByRole("switch", { name: "Monitoring agent" })).toBeInTheDocument();
    expect(part).not.toHaveAttribute("open");
  });

  it("a failed run says why in words, and can be asked again", async () => {
    const fetch = serve({
      [`GET ${SCOUT}`]: [[200, { ...RUNNING, state: "failed", stage: "finished", reason: "scout.not_json" }]],
      [`POST ${SCOUT}`]: [[202, RUNNING]],
      [`GET ${AGENTS}`]: [[200, EMPTY]],
    });
    render(<AgentsPanel slug="sage" name="Sage" />);
    const box = await scoutBox();
    expect(
      within(box).getByText(/not in the required shape, so code refused it, told the model why and asked twice more/),
    ).toBeInTheDocument();
    await userEvent.click(within(box).getByRole("button", { name: "Ask the scout again" }));
    expect(await within(box).findByText(/The local model is thinking/)).toBeInTheDocument();
    expect(calls(fetch, "POST")).toEqual([{ path: SCOUT, body: {} }]);
  });

  it("a refused ask says why", async () => {
    serve({
      [`GET ${SCOUT}`]: [[200, NONE]],
      [`POST ${SCOUT}`]: [[409, { detail: "scout.no_repo" }]],
      [`GET ${AGENTS}`]: [[200, EMPTY]],
    });
    render(<AgentsPanel slug="sage" name="Sage" />);
    await userEvent.click(within(await scoutBox()).getByRole("button", { name: "Ask the scout" }));
    expect(await screen.findByText(/has no GitHub repository, so the scout has nothing to read/)).toBeInTheDocument();
  });

  it("a project with no GitHub connection is told where to connect it", async () => {
    serve({
      [`GET ${SCOUT}`]: [[200, NONE]],
      [`POST ${SCOUT}`]: [[409, { detail: "scout.github_not_connected" }]],
      [`GET ${AGENTS}`]: [[200, EMPTY]],
    });
    render(<AgentsPanel slug="sage" name="Sage" />);
    await userEvent.click(within(await scoutBox()).getByRole("button", { name: "Ask the scout" }));
    expect(await screen.findByText(/Connect it on Customize, Connectors, then ask the scout again/)).toBeInTheDocument();
  });

  it("a project just added is asked about once, straight away", async () => {
    const fetch = serve({
      [`GET ${SCOUT}`]: [[200, NONE]],
      [`POST ${SCOUT}`]: [[202, RUNNING]],
      [`GET ${AGENTS}`]: [[200, EMPTY]],
    });
    render(<AgentsPanel slug="sage" name="Sage" askScout />);
    expect(await screen.findByText(/The local model is thinking/)).toBeInTheDocument();
    expect(calls(fetch, "POST")).toEqual([{ path: SCOUT, body: {} }]);
  });

  it("a project the scout has already looked at is not asked again on its own", async () => {
    const fetch = serve({ [`GET ${SCOUT}`]: [[200, DONE]], [`GET ${AGENTS}`]: [[200, EMPTY]] });
    render(<AgentsPanel slug="sage" name="Sage" askScout />);
    await screen.findByText(DONE.report?.summary ?? "");
    expect(calls(fetch, "POST")).toEqual([]);
  });

  it("shows the model's words as plain text, never as markup", async () => {
    const report = DONE.report;
    if (report === null) throw new Error("DONE has a report");
    const sneaky = { ...report, summary: '<img src=x onerror="alert(1)"> Sage' };
    serve({ [`GET ${SCOUT}`]: [[200, { ...DONE, report: sneaky }]], [`GET ${AGENTS}`]: [[200, EMPTY]] });
    const { container } = render(<AgentsPanel slug="sage" name="Sage" />);
    expect(await screen.findByText('<img src=x onerror="alert(1)"> Sage')).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
  });

  it("refuses a scout answer that breaks the contract", async () => {
    serve({ [`GET ${SCOUT}`]: [[200, { ...RUNNING, report: DONE.report }]], [`GET ${AGENTS}`]: [[200, EMPTY]] });
    render(<AgentsPanel slug="sage" name="Sage" />);
    expect(await screen.findByText("Could not load the scout.")).toBeInTheDocument();
  });
});

describe("how far a running scout is", () => {
  it("says an honest time, and which try it is on once one was refused", async () => {
    const still = { slug: "sage", name: "Sage", roles: ROLES, given: new Set<string>(), busy: false, onApproved: vi.fn(), pollMs: 60_000 };
    serve({ [`GET ${SCOUT}`]: [[200, { ...RUNNING, attempt: 1 }]] });
    render(<ScoutPanel {...still} />);
    expect(await screen.findByText(/one try takes about 10 to 15 minutes/)).not.toHaveTextContent("This is try");
    cleanup();
    serve({ [`GET ${SCOUT}`]: [[200, { ...RUNNING, attempt: 2 }]] });
    render(<ScoutPanel {...still} />);
    expect(await screen.findByText(/This is try 2 of 3/)).toBeInTheDocument();
  });

  it("says so when it recommends every role there is", async () => {
    const all = ROLES.map((r) => advice(r.id, r.title, true));
    serve({ [`GET ${SCOUT}`]: [[200, { ...DONE, report: DONE.report && { ...DONE.report, roles: all, not_reviewed: [] } }]] });
    render(<ScoutPanel slug="sage" name="Sage" roles={ROLES} given={new Set<string>()} busy={false} onApproved={vi.fn()} />);
    expect(await screen.findByText("The scout already recommends every role in the library.")).toBeInTheDocument();
  });

  it("comes before the agents on the page: it is a project's first step", async () => {
    serve({ [`GET ${AGENTS}`]: [[200, withAgents(agent("monitoring", "Monitoring"))]], [`GET ${SCOUT}`]: [[200, NONE]] });
    render(<AgentsPanel slug="sage" name="Sage" />);
    const scout = await screen.findByText("Set up Sage with the scout");
    const agents = screen.getByRole("heading", { name: "Agents" });
    expect(scout.compareDocumentPosition(agents) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(scout.closest("details")).not.toHaveAttribute("open");
  });
});
