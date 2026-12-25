import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentOut, AgentStatus, WorkspaceAgents } from "../api";
import { AgentsPanel, RoleTools, capWords, centsFrom, money } from "./AgentsPanel";

const AGENT_ID = "11111111-2222-4333-8444-555555555555";
const AGENT_PATH = `/api/workspaces/eva/agents/${AGENT_ID}`;
const monitoring: AgentOut = {
  id: AGENT_ID,
  role_id: "monitoring",
  title: "Monitoring",
  enabled: false,
  model: "local-gemma",
  cap_minor: null,
  spent_minor: 0,
  newer_version: false,
  tools: [],
};
const sales: AgentOut = { ...monitoring, id: "22222222-2222-4333-8444-555555555555", role_id: "sales", title: "Sales" };
const empty: WorkspaceAgents = { enabled: false, cap_minor: null, spent_minor: 0, agents: [], switches: true };
const one: WorkspaceAgents = { ...empty, agents: [monitoring] };
const ROLES = [
  { id: "monitoring", title: "Monitoring", mission: "Watch.", permission: "read", tools: [] },
  { id: "sales", title: "Sales", mission: "Sell.", permission: "draft", tools: [] },
];
const SIGNED = { id: "cred", response: { signature: "sig" } };
const SERVER_ID = "33333333-2222-4333-8444-555555555555";
const PRINT = "c".repeat(64);
const CHOICES = [
  {
    server_id: SERVER_ID,
    server: "example",
    tool: "search",
    description: "Search the web.",
    level: "read",
    fingerprint: PRINT,
    gate_name: "mcp.example.search",
  },
  {
    server_id: SERVER_ID,
    server: "example",
    tool: "send",
    description: "Send an email.",
    level: "act",
    fingerprint: PRINT,
    gate_name: "mcp.example.send",
  },
];
// The scout has its own tests (ScoutPanel.test.tsx); here it is never connected.
const NO_SCOUT = {
  connected: false,
  state: "none",
  stage: null,
  repo: null,
  branch: null,
  started_at: null,
  finished_at: null,
  reason: null,
  report: null,
};

type Route = [status: number, body: unknown];

// A pretend server: GETs answer the agents and roles; each POST answers the next reply queued for its path.
function serve(start: WorkspaceAgents, replies: Record<string, Route[]> = {}, statuses: AgentStatus[] = []) {
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    if (init?.method !== "POST") {
      const body =
        path === "/api/roles"
          ? ROLES
          : path.endsWith("/scout")
            ? NO_SCOUT
            : path.endsWith("/agent-tools")
              ? CHOICES
              : path.endsWith("/proposals") // the proposals panel and each agent's answers have their own tests
                ? { proposals: [] }
                : path.endsWith("/email-drafts") // so do the email drafts (ADR-045 E4)
                  ? { waiting: 0, may_read: false, sending: "", drafts: [] }
                : path.endsWith("/answers")
                  ? { working: false, runs: [] }
                  : path.endsWith("/chains") // the chains section has its own tests (ChainsSection.test.tsx)
                    ? { connected: false, chains: [], zone: null, may_run: false, may_pause: false, may_change: false }
                  : path.endsWith("/agent-schedules") // and each agent's schedule (AgentScheduleSection.test.tsx)
                    ? { connected: false, schedules: [], zone: null, may_change: false }
                  : path.endsWith("/agent-status")
                    ? { agents: statuses }
                    : path.endsWith("/tasks") // each agent's tasks have their own tests (AgentTasks.test.tsx)
                      ? { connected: true, tasks: [] }
                      : start;
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    }
    const [status, body] = replies[path]?.shift() ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posts(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][])
    .filter(([, init]) => init?.method === "POST")
    .map(([path, init]) => ({ path, body: JSON.parse(init?.body as string) as Record<string, unknown> }));
}

// A pretend Windows Hello at localhost: it signs with a fixed answer, or the person closes it.
function windowsHello(outcome: "signs" | "cancels" = "signs") {
  class FakeCredential {
    toJSON() {
      return SIGNED;
    }
  }
  const credentials = {
    get: vi.fn(() =>
      outcome === "signs"
        ? Promise.resolve(new FakeCredential())
        : Promise.reject(new DOMException("closed", "NotAllowedError")),
    ),
  };
  vi.stubGlobal(
    "PublicKeyCredential",
    Object.assign(FakeCredential, {
      parseCreationOptionsFromJSON: (o: unknown) => ({ parsed: o }),
      parseRequestOptionsFromJSON: (o: unknown) => ({ parsed: o }),
    }),
  );
  vi.stubGlobal("navigator", { credentials });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
  return credentials;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// Opens an agent's own page from its card, and its folded settings.
async function openAgent(title: string) {
  await userEvent.click(await screen.findByRole("button", { name: title }));
  await userEvent.click(screen.getByText("Settings"));
}

describe("the Agents tab", () => {
  it("without the database says how to get agents, and offers nothing to press", async () => {
    serve({ ...empty, switches: false });
    render(<AgentsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/Agents need the database/)).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("says nothing can spend until a cap is set, and keeps the agent's model and cap in its settings", async () => {
    serve(one);
    render(<AgentsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/nothing can spend until you set a cap/)).toBeInTheDocument();
    expect(screen.queryByText("Gemma (our server)")).not.toBeInTheDocument(); // not on the grid
    await openAgent("Monitoring");
    expect(screen.getByText("Gemma (our server) · cap not set · spent $0.00 this month")).toBeInTheDocument();
  });

  it("shows slim cards, on agents first, then off ones, then a + for each role not added yet", async () => {
    const research = { ...monitoring, id: "44444444-2222-4333-8444-555555555555", role_id: "research", title: "Research" };
    const roles = [...ROLES, { id: "research", title: "Research", mission: "Find.", permission: "read", tools: [] }, {
      id: "writer", title: "Writer", mission: "Write articles.", permission: "draft", tools: [],
    }]; // prettier-ignore
    serve({ ...one, agents: [monitoring, { ...research, enabled: true }] }, {}, [
      { agent_id: research.id, state: "running", finished_at: null, seen: false },
      { agent_id: AGENT_ID, state: "finished", finished_at: "2026-12-12T09:00:00Z", seen: false },
    ]);
    const fetch = vi.mocked(globalThis.fetch);
    const answer = fetch.getMockImplementation();
    fetch.mockImplementation((path, init) =>
      path === "/api/roles" ? Promise.resolve(new Response(JSON.stringify(roles))) : (answer as typeof fetch)(path, init),
    );
    render(<AgentsPanel slug="eva" name="Eva" />);
    const list = await screen.findByRole("list");
    await screen.findByText("Working");
    const cards = within(list).getAllByRole("listitem");
    const first = (card: HTMLElement) => within(card).getAllByRole("button")[0]?.getAttribute("aria-label") ?? card.querySelector("h3")?.textContent;
    expect(cards.map(first)).toEqual(["Research", "Monitoring", "Add the Sales agent", "Add the Writer agent"]);
    expect(within(cards[0] as HTMLElement).getByText("Working")).toBeInTheDocument();
    expect(within(cards[1] as HTMLElement).getByText("Finished")).toBeInTheDocument();
    // Each agent wears its role's icon in a tile hidden from screen readers; a + card keeps its +.
    const icon = (card: HTMLElement | undefined) => card?.querySelector("[aria-hidden='true'][data-icon]")?.getAttribute("data-icon");
    expect(cards.slice(0, 2).map(icon)).toEqual(["Telescope", "Activity"]);
    expect(icon(cards[2])).toBeUndefined();
    expect(screen.getByRole("button", { name: "Add the Writer agent" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add the Monitoring agent" })).not.toBeInTheDocument();
  });

  it("reads the cards' status again on the chains' poll while a chain runs, then stops", async () => {
    serve(one, {}, [{ agent_id: AGENT_ID, state: "failed", finished_at: "2026-12-12T09:00:00Z", seen: false }]);
    const chain = {
      id: "99999999-2222-4333-8444-555555555555", name: "Morning news", task: "Find it.",
      steps: [{ agent_id: AGENT_ID, title: "Monitoring" }, { agent_id: AGENT_ID, title: "Monitoring" }],
      state: "on", schedule: null, last_review: null,
      last_run: { state: "running", step: 2, at: "2026-12-12T09:00:00Z" },
    }; // prettier-ignore
    let chains = { connected: true, chains: [chain], zone: null, may_run: true, may_pause: true, may_change: true };
    let status = "failed";
    const fetch = vi.mocked(globalThis.fetch);
    const answer = fetch.getMockImplementation() as typeof fetch;
    fetch.mockImplementation((path, init) => {
      const at = path as string;
      if (at.endsWith("/chains")) return Promise.resolve(new Response(JSON.stringify(chains)));
      if (at.endsWith("/agent-status")) {
        const agents = [{ agent_id: AGENT_ID, state: status, finished_at: "2026-12-12T09:05:00Z", seen: false }];
        return Promise.resolve(new Response(JSON.stringify({ agents })));
      }
      return answer(path, init);
    });
    render(<AgentsPanel slug="eva" name="Eva" pollMs={20} />);
    expect(await screen.findByText("Could not finish")).toBeInTheDocument();
    await screen.findByText(/Last run: running/); // the page has seen it running, so it keeps looking
    status = "finished"; // the chain's last step finished while the page stayed open
    chains = { ...chains, chains: [{ ...chain, last_run: { ...chain.last_run, state: "finished" } }] };
    expect(await screen.findByText("Finished")).toBeInTheDocument();
    const statusReads = () => fetch.mock.calls.filter(([path]) => (path as string).endsWith("/agent-status")).length;
    await screen.findByText(/Last run: finished/);
    const asked = statusReads();
    await new Promise((wait) => setTimeout(wait, 100));
    expect(statusReads()).toBe(asked); // nothing runs: no more looks
  });

  it("shows on the card when an agent starts by itself, only while its schedule is on", async () => {
    serve(one);
    const fetch = vi.mocked(globalThis.fetch);
    const answer = fetch.getMockImplementation() as typeof fetch;
    const days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
    const starts = { agent_id: AGENT_ID, time: "20:00", days, task: "Look around.", on: true };
    let on = true;
    fetch.mockImplementation((path, init) =>
      (path as string).endsWith("/agent-schedules")
        ? Promise.resolve(
            new Response(JSON.stringify({ connected: true, schedules: [{ ...starts, on }], zone: "Asia/Dubai", may_change: true })),
          )
        : answer(path, init),
    );
    render(<AgentsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Every day at 20:00")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Monitoring" }));
    expect(screen.getByText("Every day at 20:00 (Asia/Dubai)")).toBeInTheDocument(); // and on its own page
    cleanup();
    on = false;
    render(<AgentsPanel slug="eva" name="Eva" />);
    await screen.findByRole("button", { name: "Monitoring" });
    await new Promise((wait) => setTimeout(wait, 20));
    expect(screen.queryByText("Every day at 20:00")).not.toBeInTheDocument();
  });

  it("adds an agent with its + card, offering only roles the workspace does not have yet", async () => {
    const fetch = serve(one, { "/api/workspaces/eva/agents": [[200, { ...one, agents: [monitoring, sales] }]] });
    render(<AgentsPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("button", { name: "Add the Sales agent" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add the Monitoring agent" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add the Sales agent" }));
    expect(await screen.findByRole("button", { name: "Sales" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add the Sales agent" })).not.toBeInTheDocument();
    expect(posts(fetch)).toEqual([{ path: "/api/workspaces/eva/agents", body: { role_id: "sales" } }]);
  });

  it("marks the roles the scout suggests among the + cards, first, with its reason", async () => {
    serve(empty);
    const fetch = vi.mocked(globalThis.fetch);
    const answer = fetch.getMockImplementation();
    const advice = (role_id: string, recommend: boolean) => ({
      role_id, title: role_id, recommend, reason: `Reason for ${role_id}.`, files: [], removed_files: 0, downgraded: false,
    }); // prettier-ignore
    const done = {
      ...NO_SCOUT, connected: true, state: "done", stage: "finished", repo: "owner/eva", branch: "main",
      started_at: "2026-12-12T08:00:00Z", finished_at: "2026-12-12T08:01:00Z",
      report: { summary: "A shop.", roles: [advice("sales", true), advice("monitoring", false)], not_reviewed: [], suggested_providers: [], notes: [], brief: "", documents: [] },
    }; // prettier-ignore
    fetch.mockImplementation((path, init) =>
      typeof path === "string" && path.endsWith("/scout") && init?.method !== "POST"
        ? Promise.resolve(new Response(JSON.stringify(done)))
        : (answer as typeof fetch)(path, init),
    );
    render(<AgentsPanel slug="eva" name="Eva" />);
    const sales = await screen.findByRole("button", { name: "Add the Sales agent" });
    expect(await within(sales).findByText("Suggested by the scout")).toBeInTheDocument();
    expect(within(sales).getByText("Reason for sales.")).toBeInTheDocument();
    const adds = screen.getAllByRole("button", { name: /^Add the / }).map((b) => b.getAttribute("aria-label"));
    expect(adds).toEqual(["Add the Sales agent", "Add the Monitoring agent"]);
  });

  it("opens an agent's own page in place of the grid, with its task box; Back returns", async () => {
    const onAgent = vi.fn();
    serve(one);
    const { rerender } = render(<AgentsPanel slug="eva" name="Eva" agent={null} onAgent={onAgent} />);
    await userEvent.click(await screen.findByRole("button", { name: "Monitoring" }));
    expect(onAgent).toHaveBeenLastCalledWith(AGENT_ID);
    rerender(<AgentsPanel slug="eva" name="Eva" agent={AGENT_ID} onAgent={onAgent} />);
    expect(await screen.findByRole("heading", { name: "Monitoring", level: 2 })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Give Monitoring a task" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add the Sales agent" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "All agents" })).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "All agents" }));
    expect(onAgent).toHaveBeenLastCalledWith(null);
  });

  it("says on an agent's page when its job card asks for a stronger model than it runs on", async () => {
    const warning = "Its job card asks for Claude Sonnet, but it runs on local-gemma, a local model.";
    serve({ ...empty, agents: [{ ...monitoring, model_warning: warning }] });
    render(<AgentsPanel slug="eva" name="Eva" agent={AGENT_ID} onAgent={vi.fn()} />);
    expect(await screen.findByText(warning)).toBeInTheDocument();
  });

  it("switching on asks Windows Hello to sign that exact change, then sends it again with the signature", async () => {
    const credentials = windowsHello();
    const fetch = serve(one, {
      [AGENT_PATH]: [
        [409, { detail: "agents.needs_passkey" }],
        [200, { ...one, agents: [{ ...monitoring, enabled: true }] }],
      ],
      [`${AGENT_PATH}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<AgentsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("switch", { name: "Monitoring agent", checked: false }));
    expect(await screen.findByRole("switch", { name: "Monitoring agent", checked: true })).toBeInTheDocument();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(posts(fetch)).toEqual([
      { path: AGENT_PATH, body: { enabled: true, cap_minor: null } },
      { path: `${AGENT_PATH}/options`, body: { enabled: true, cap_minor: null } },
      { path: AGENT_PATH, body: { enabled: true, cap_minor: null, credential: SIGNED } },
    ]);
  });

  it("switching off never asks for Windows Hello", async () => {
    const credentials = windowsHello();
    const on = { ...one, agents: [{ ...monitoring, enabled: true, cap_minor: 500 }] };
    const fetch = serve(on, { [AGENT_PATH]: [[200, one]] });
    render(<AgentsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("switch", { name: "Monitoring agent", checked: true }));
    expect(await screen.findByRole("switch", { name: "Monitoring agent", checked: false })).toBeInTheDocument();
    expect(credentials.get).not.toHaveBeenCalled();
    expect(posts(fetch)).toEqual([{ path: AGENT_PATH, body: { enabled: false, cap_minor: 500 } }]);
  });

  it("closing Windows Hello changes nothing and says so", async () => {
    windowsHello("cancels");
    serve(one, {
      [AGENT_PATH]: [[409, { detail: "agents.needs_passkey" }]],
      [`${AGENT_PATH}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<AgentsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("switch", { name: "Monitoring agent", checked: false }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Windows Hello was closed, so nothing changed.");
    expect(screen.getByRole("switch", { name: "Monitoring agent", checked: false })).toBeInTheDocument();
  });

  it("switching the workspace on asks Windows Hello; the switch says On or Paused in words", async () => {
    const credentials = windowsHello();
    const fetch = serve(one, {
      "/api/workspaces/eva/settings": [
        [409, { detail: "agents.needs_passkey" }],
        [200, { ...one, enabled: true }],
      ],
      "/api/workspaces/eva/settings/options": [[200, { options: { challenge: "c" } }]],
    });
    render(<AgentsPanel slug="eva" name="Eva" />);
    const off = await screen.findByRole("switch", { name: "Agents in this workspace", checked: false });
    expect(off).toHaveTextContent("Agents in this workspace: Paused");
    expect(off).toHaveAccessibleDescription("Switching on asks Windows Hello.");
    await userEvent.click(off);
    const on = await screen.findByRole("switch", { name: "Agents in this workspace", checked: true });
    expect(on).toHaveTextContent("Agents in this workspace: On");
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(posts(fetch).map((p) => p.path)).toEqual([
      "/api/workspaces/eva/settings",
      "/api/workspaces/eva/settings/options",
      "/api/workspaces/eva/settings",
    ]);
  });

  it("shows the tools an agent's job card allows, as plain chips", async () => {
    serve(one);
    const research = { ...ROLES[0], permission: "read", tools: ["web.search", "web.read"] };
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string) => {
        const body =
          path === "/api/roles"
            ? [research]
            : path.endsWith("/scout")
              ? NO_SCOUT
              : path.endsWith("/agent-tools")
                ? []
                : path.endsWith("/proposals")
                  ? { proposals: [] }
                  : path.endsWith("/answers")
                    ? { working: false, runs: [] }
                    : one;
        return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
      }),
    );
    render(<AgentsPanel slug="eva" name="Eva" />);
    await openAgent("Monitoring");
    const chips = await screen.findByRole("list", { name: "Tools Monitoring may use" });
    expect(within(chips).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["web.search", "web.read"]);
    expect(screen.getByText("Tools it may use (read only)")).toBeInTheDocument();
  });

  it("sets the workspace's monthly cap in dollars, sent as cents", async () => {
    windowsHello();
    const fetch = serve(one, {
      "/api/workspaces/eva/settings": [
        [409, { detail: "agents.needs_passkey" }],
        [200, { ...one, cap_minor: 2550 }],
      ],
      "/api/workspaces/eva/settings/options": [[200, { options: { challenge: "c" } }]],
    });
    render(<AgentsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change cap" }));
    await userEvent.type(await screen.findByLabelText("Monthly cap for Eva (USD)"), "25.50");
    const [save] = screen.getAllByRole("button", { name: "Save cap" });
    await userEvent.click(save as HTMLElement);
    expect(await screen.findByText("$25.50")).toBeInTheDocument();
    expect(posts(fetch)[0]).toEqual({ path: "/api/workspaces/eva/settings", body: { enabled: false, cap_minor: 2550 } });
  });
});

describe("custom MCP tools on an agent", () => {
  const SEARCH = { server_id: SERVER_ID, server: "example", tool: "search", level: "read" as const, live: true };

  it("gives a tool with Windows Hello, signing exactly that tool of that approved list", async () => {
    const credentials = windowsHello();
    const given = { ...one, agents: [{ ...monitoring, tools: [SEARCH] }] };
    const fetch = serve(one, {
      [`${AGENT_PATH}/tools`]: [
        [409, { detail: "agent_tools.needs_passkey" }],
        [200, given],
      ],
      [`${AGENT_PATH}/tools/options`]: [[200, { options: { challenge: "t" } }]],
    });
    render(<AgentsPanel slug="eva" name="Eva" />);
    await openAgent("Monitoring");
    const picker = await screen.findByLabelText("Give Monitoring a tool from an approved MCP server");
    await userEvent.selectOptions(picker, `${SERVER_ID}\nsearch`);
    expect(screen.getByText("The server says (not checked): Search the web.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Give with Windows Hello" }));
    expect(await screen.findByText("example · search")).toBeInTheDocument();
    expect(screen.getByText("Custom tools (1 of 6)")).toBeInTheDocument();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    const giving = { server_id: SERVER_ID, tool: "search", fingerprint: PRINT };
    expect(posts(fetch)).toEqual([
      { path: `${AGENT_PATH}/tools`, body: giving },
      { path: `${AGENT_PATH}/tools/options`, body: giving },
      { path: `${AGENT_PATH}/tools`, body: { ...giving, credential: SIGNED } },
    ]);
  });

  it("offers only tools the agent does not have, and says when one acts", async () => {
    serve({ ...one, agents: [{ ...monitoring, tools: [SEARCH] }] });
    render(<AgentsPanel slug="eva" name="Eva" />);
    await openAgent("Monitoring");
    const picker = await screen.findByLabelText("Give Monitoring a tool from an approved MCP server");
    expect(within(picker).queryByRole("option", { name: /search/ })).not.toBeInTheDocument();
    expect(within(picker).getByRole("option", { name: "example: send (acts)" })).toBeInTheDocument();
    expect(screen.getByText("only reads")).toBeInTheDocument();
  });

  it("takes a tool away at once, without Windows Hello", async () => {
    const credentials = windowsHello();
    const fetch = serve(
      { ...one, agents: [{ ...monitoring, tools: [SEARCH] }] },
      { [`${AGENT_PATH}/tools/remove`]: [[200, one]] },
    );
    render(<AgentsPanel slug="eva" name="Eva" />);
    await openAgent("Monitoring");
    await userEvent.click(await screen.findByRole("button", { name: "Take search away from Monitoring" }));
    expect(await screen.findByText("Custom tools (0 of 6)")).toBeInTheDocument();
    expect(credentials.get).not.toHaveBeenCalled();
    expect(posts(fetch)).toEqual([
      { path: `${AGENT_PATH}/tools/remove`, body: { server_id: SERVER_ID, tool: "search" } },
    ]);
  });

  it("says plainly when a tool no longer counts, or a giving is refused", async () => {
    windowsHello();
    serve(
      { ...one, agents: [{ ...monitoring, tools: [{ ...SEARCH, live: false, server: null }] }] },
      { [`${AGENT_PATH}/tools`]: [[409, { detail: "agent_tools.above_permission" }]] },
    );
    render(<AgentsPanel slug="eva" name="Eva" />);
    await openAgent("Monitoring");
    expect(await screen.findByText(/No longer counts/)).toBeInTheDocument();
    expect(screen.getByText("a removed server · search")).toBeInTheDocument();
    await userEvent.selectOptions(
      screen.getByLabelText("Give Monitoring a tool from an approved MCP server"),
      `${SERVER_ID}\nsend`,
    );
    await userEvent.click(screen.getByRole("button", { name: "Give with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This tool acts, and this agent's role may only read");
  });
});

describe("caps and money in words", () => {
  it("reads dollars typed by a person, refusing anything odd", () => {
    expect(centsFrom("25.5")).toBe(2550);
    expect(centsFrom("$10")).toBe(1000);
    expect(centsFrom("")).toBeNull();
    for (const bad of ["-1", "1.234", "ten", "1e5"]) expect(centsFrom(bad)).toBe("bad");
  });

  it("shows cents as dollars, and no cap as not set", () => {
    expect(money(2550)).toBe("$25.50");
    expect(capWords(null)).toBe("not set");
    expect(capWords(500)).toBe("$5.00");
  });
});

describe("RoleTools", () => {
  it("names the tools a role's job card allows, or says it has none", () => {
    render(
      <RoleTools role={{ id: "research", title: "Research", mission: "Find.", permission: "read", tools: ["web.read"] }} />,
    );
    expect(screen.getByText(/Tools it may use: web\.read\. Only these/)).toBeInTheDocument();
    cleanup();
    render(<RoleTools role={{ id: "cfo", title: "CFO", mission: "Count.", permission: "read", tools: [] }} />);
    expect(screen.getByText(/Tools: none/)).toBeInTheDocument();
  });
});

describe("a newer copy of an agent's role", () => {
  const VERSION = "d".repeat(64);
  const update = { version: VERSION, adds: ["github.read"], drops: ["old.tool"], permission: "draft", permission_before: "read" } as const;
  const stale: WorkspaceAgents = { ...one, agents: [{ ...monitoring, newer_version: true, role_update: { ...update, adds: [...update.adds], drops: [...update.drops] } }] };

  it("says what changes, and Update role signs exactly that copy", async () => {
    const hello = windowsHello();
    const fetch = serve(stale, {
      [`${AGENT_PATH}/role`]: [[409, { detail: "agents.needs_passkey" }], [200, one]],
      [`${AGENT_PATH}/role/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<AgentsPanel slug="eva" name="Eva" agent={AGENT_ID} onAgent={() => undefined} />);
    const card = await screen.findByRole("region", { name: "Role update" });
    expect(card).toHaveTextContent("Adds: github.read. Removes: old.tool. Permission changes from read only to reads and drafts.");
    // Until then the page lists the tools it really has: its old job card's.
    expect(screen.getByRole("list", { name: "Tools Monitoring may use" })).toHaveTextContent(/^old\.tool$/);
    await userEvent.click(within(card).getByRole("button", { name: "Update role" }));
    await vi.waitFor(() => {
      expect(screen.queryByRole("region", { name: "Role update" })).toBeNull();
    });
    expect(hello.get).toHaveBeenCalledOnce();
    expect(posts(fetch).map((p) => p.body)).toEqual([
      { version: VERSION },
      { version: VERSION },
      { version: VERSION, credential: SIGNED },
    ]);
  });

  it("says when only the instructions changed", async () => {
    serve({ ...one, agents: [{ ...monitoring, newer_version: true, role_update: { ...update, adds: [], drops: [], permission: "read" } }] });
    render(<AgentsPanel slug="eva" name="Eva" agent={AGENT_ID} onAgent={() => undefined} />);
    expect(await screen.findByRole("region", { name: "Role update" })).toHaveTextContent("Its instructions changed; its tools stay the same.");
  });
});
