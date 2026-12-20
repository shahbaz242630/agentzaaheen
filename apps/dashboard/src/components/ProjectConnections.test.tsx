import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentOut, ConnectService, ConnectionsPage, ConnectorItem } from "../api";
import { ConnectorsPanel } from "./ConnectorsPanel";
import { allProjects, toolUses } from "./ProjectConnections";

// Made-up projects and services only: any workspace, old or new, works the same.
const DAY = 86_400_000;
const inDays = (days: number) => new Date(Date.now() + days * DAY).toISOString();

const BASE: ConnectService = {
  connector: "ledger",
  display_name: "Ledger",
  status: "live",
  connected_at: "2026-12-01T09:00:00Z",
  rotated_at: "2026-12-10T09:00:00Z",
  status_at: "2026-12-01T09:00:00Z",
  last_read_at: "2026-12-05T08:00:00Z",
  last_read_code: "read.ok",
  last_probe_at: null,
  last_probe_codes: ["probe.read.passed"],
  key_expires_at: inDays(200),
  settings: { account: "shop-one", regions: ["north", "south"] },
  write_proof: "probe",
  category: "Money",
};
const SOON: ConnectService = { ...BASE, connector: "tickets", display_name: "Tickets", key_expires_at: inDays(20) };
const URGENT: ConnectService = { ...BASE, connector: "orders", display_name: "Orders", key_expires_at: inDays(3) };
const ENDED: ConnectService = { ...BASE, connector: "stock", display_name: "Stock", key_expires_at: inDays(-2) };
const MAIL: ConnectService = {
  ...BASE,
  connector: "mailhost",
  display_name: "Mail Host",
  key_expires_at: null,
  write_proof: "scopes",
  needs_key: false,
  provider: "google",
  settings: {},
  category: null,
  mailbox: { address: "help@shop.test", read_today: 2, last_poll_at: null, last_poll_code: null, needs_reconnecting: false },
};
const OFFERED: ConnectService = { ...BASE, connector: "reviews", display_name: "Reviews", status: "not_connected" };

function connector(id: string, name: string, uses: ConnectorItem["uses"]): ConnectorItem {
  return {
    id,
    name,
    category: "Reading",
    description: `${name} numbers, read-only.`,
    version: "1.2.0",
    level: "read",
    hosts: [`api.${id}.test`],
    endpoints: ["/v1/things"],
    key_slots: ["api_key"],
    fingerprint: "d".repeat(64),
    uses,
    state: "on",
  };
}

const SERVER = "00000000-0000-4000-8000-000000000001";
function agent(title: string, tools: AgentOut["tools"]): AgentOut {
  return {
    id: "00000000-0000-4000-8000-0000000000aa",
    role_id: "helper",
    title,
    enabled: true,
    model: "local",
    cap_minor: null,
    spent_minor: 0,
    newer_version: false,
    tools,
  };
}

type Answer = [number, unknown];
function serve(routes: Record<string, Answer>) {
  const fetch = vi.fn((path: string) => {
    const [status, body] = routes[path] ?? [404, { detail: "missing" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function connections(...projects: ConnectionsPage["projects"]): Answer {
  return [200, { available: true, projects }];
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the Project connections tab", () => {
  it("gives each project its own section with a card per connection, its status in words", async () => {
    serve({
      "/api/connections": connections(
        { slug: "north", name: "North Shop", services: [BASE, SOON, URGENT, ENDED, MAIL, OFFERED] },
        { slug: "south", name: "South Shop", services: [] },
      ),
    });
    render(<ConnectorsPanel canSign />);
    const north = await screen.findByRole("region", { name: "North Shop" });
    const card = (name: string) => within(north).getByRole("button", { name }).closest("li");
    expect(card("Ledger")).toHaveTextContent("Live");
    expect(card("Ledger")).toHaveTextContent("Money");
    expect(card("Tickets")).toHaveTextContent("Key ends in 20 days");
    expect(card("Orders")).toHaveTextContent("Key ends in 3 days");
    expect(card("Stock")).toHaveTextContent(/Key ended/);
    expect(card("Mail Host")).toHaveTextContent("help@shop.test");
    expect(within(north).queryByRole("button", { name: "Reviews" })).toBeNull();
    expect(within(north).getByLabelText("5 in use")).toBeInTheDocument();
    const south = screen.getByRole("region", { name: "South Shop" });
    expect(within(south).getByText("No services can be connected to this project yet.")).toBeInTheDocument();
  });

  it("shows a key's end amber at 30 days or fewer and red at 7, always in words", async () => {
    serve({ "/api/connections": connections({ slug: "north", name: "North Shop", services: [BASE, SOON, URGENT] }) });
    render(<ConnectorsPanel canSign />);
    const open = async (name: string) => {
      await userEvent.click(within(await screen.findByRole("region", { name: "North Shop" })).getByRole("button", { name }));
      const chip = within(screen.getByRole("region", { name: "How it stands" })).getByText(/^Key end/);
      await userEvent.click(screen.getByRole("button", { name: "All project connections" }));
      return chip;
    };
    const far = await open("Ledger");
    expect(far).toHaveTextContent(/^Key ends /);
    expect(far).toHaveClass("bg-raised");
    const soon = await open("Tickets");
    expect(soon).toHaveTextContent("Key ends in 20 days");
    expect(soon).toHaveClass("bg-warn-soft");
    const urgent = await open("Orders");
    expect(urgent).toHaveTextContent("Key ends in 3 days");
    expect(urgent).toHaveClass("bg-alert-soft");
  });

  it("keeps developer detail (settings, codes) under Details, and asks before removing a mailbox", async () => {
    serve({ "/api/connections": connections({ slug: "north", name: "North Shop", services: [BASE, MAIL] }) });
    render(<ConnectorsPanel canSign />);
    await userEvent.click(within(await screen.findByRole("region", { name: "North Shop" })).getByRole("button", { name: "Ledger" }));
    expect(screen.getByText("Ledger").closest("article")).toHaveTextContent("On North Shop · Money");
    const details = screen.getByText("Details").closest("details");
    expect(details).not.toHaveAttribute("open");
    expect(details).toHaveTextContent("Setting account: shop-one");
    expect(details).toHaveTextContent("Setting regions: north, south");
    expect(details).toHaveTextContent("Last key test: probe.read.passed");
    expect(details).toHaveTextContent("Key changed: 2026-12-10T09:00:00Z");
    await userEvent.click(screen.getByRole("button", { name: "All project connections" }));
    await userEvent.click(within(screen.getByRole("region", { name: "North Shop" })).getByRole("button", { name: "Mail Host" }));
    await userEvent.click(screen.getByRole("button", { name: "Manage Mail Host on North Shop" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Remove Mail Host on North Shop" }));
    expect(screen.getByRole("group", { name: /Remove Mail Host on North Shop\?/ })).toHaveTextContent(
      "Its sign-in is deleted and it stops reading for good; history is kept.",
    );
  });

  it("closing the menu by moving focus away leaves it shut", async () => {
    serve({ "/api/connections": connections({ slug: "north", name: "North Shop", services: [BASE] }) });
    render(<ConnectorsPanel canSign />);
    await userEvent.click(within(await screen.findByRole("region", { name: "North Shop" })).getByRole("button", { name: "Ledger" }));
    await userEvent.click(screen.getByRole("button", { name: "Manage Ledger on North Shop" }));
    expect(screen.getByRole("menu")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "All project connections" }));
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("goes back to the grid when the connection it shows is removed", async () => {
    const fetch = serve({ "/api/connections": connections({ slug: "north", name: "North Shop", services: [BASE, SOON] }) });
    render(<ConnectorsPanel canSign />);
    await userEvent.click(within(await screen.findByRole("region", { name: "North Shop" })).getByRole("button", { name: "Ledger" }));
    fetch.mockImplementation((path: string) => {
      const body =
        path === "/api/connections/north/ledger/remove"
          ? { available: true, projects: [{ slug: "north", name: "North Shop", services: [{ ...BASE, status: "not_connected" }, SOON] }] }
          : { detail: "missing" };
      return Promise.resolve(new Response(JSON.stringify(body), { status: path.endsWith("/remove") ? 200 : 404 }));
    });
    await userEvent.click(screen.getByRole("button", { name: "Manage Ledger on North Shop" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Remove Ledger on North Shop" }));
    await userEvent.click(within(screen.getByRole("group", { name: /Remove the key/ })).getByRole("button", { name: "Remove" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Ledger is removed from North Shop.");
    expect(screen.getByRole("region", { name: "North Shop" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ledger" })).toBeNull();
  });

  it("shows what a project's cards and agents read, and its agents' MCP tools, from the data", async () => {
    const registry = [
      connector("weather", "Weather Feed", [{ project_id: "north", status: "failed" }]),
      connector("ledger", "Ledger", [{ project_id: "north", status: "live" }]), // already a connection: one card
      connector("maps", "Map Tiles", [{ project_id: "west", status: "needs_key" }]), // a project with no connections
    ];
    serve({
      "/api/connections": connections({ slug: "north", name: "North Shop", services: [BASE, { ...OFFERED, connector: "weather", display_name: "Weather Feed" }] }),
      "/api/workspaces/north/agents": [
        200,
        {
          enabled: true,
          cap_minor: null,
          spent_minor: 0,
          switches: true,
          agents: [
            agent("Researcher", [
              { server_id: SERVER, server: "docs-search", tool: "search_docs", level: "read", live: true },
              { server_id: SERVER, server: "docs-search", tool: "open_doc", level: "act", live: false },
            ]),
          ],
        },
      ],
    });
    render(<ConnectorsPanel canSign registry={registry} projectName={(id) => (id === "west" ? "West Shop" : id)} />);
    const north = await screen.findByRole("region", { name: "North Shop" });
    expect(within(north).getAllByRole("button", { name: "Ledger" })).toHaveLength(1);
    expect(within(north).getByRole("button", { name: "Weather Feed" }).closest("li")).toHaveTextContent("Problem: read failed");
    const tools = await within(north).findByRole("button", { name: "docs-search" });
    expect(tools.closest("li")).toHaveTextContent("Problem: needs giving again");
    expect(tools.closest("li")).toHaveTextContent("MCP · 2 tools for its agents");
    const west = screen.getByRole("region", { name: "West Shop" });
    expect(within(west).getByRole("button", { name: "Map Tiles" }).closest("li")).toHaveTextContent("Needs a key");

    // A connector a card reads: what it reads, and Connect where the project can still connect it.
    await userEvent.click(within(north).getByRole("button", { name: "Weather Feed" }));
    expect(screen.getByText("Reads from api.weather.test")).toBeInTheDocument();
    expect(screen.getByText("Key fields: api_key")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Connect Weather Feed on North Shop" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "All project connections" }));

    // The MCP tools its agents were given, each with who has it.
    await userEvent.click(within(screen.getByRole("region", { name: "North Shop" })).getByRole("button", { name: "docs-search" }));
    const given = screen.getByRole("region", { name: "Tools given" });
    expect(given).toHaveTextContent("search_docsOnly reads · given to Researcher");
    expect(given).toHaveTextContent("open_docCan act · given to ResearcherNeeds giving again");
    expect(screen.getByText(`Server: ${SERVER}`)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "All project connections" }));
    await userEvent.click(within(screen.getByRole("region", { name: "West Shop" })).getByRole("button", { name: "Map Tiles" }));
    expect(screen.queryByRole("button", { name: /^Connect Map Tiles/ })).toBeNull();
  });

  it("says so when there are no projects, and when connecting needs the database", async () => {
    serve({ "/api/connections": [200, { available: false, projects: [] }] });
    render(<ConnectorsPanel canSign />);
    expect(await screen.findByText(/needs the database|database/i)).toBeInTheDocument();
    expect(screen.getByText(/No projects yet/)).toBeInTheDocument();
  });

  it("says when the connections could not be loaded", async () => {
    serve({ "/api/connections": [500, { detail: "boom" }] });
    render(<ConnectorsPanel canSign />);
    expect(await screen.findByText(/Connected services could not be loaded/)).toBeInTheDocument();
  });
});

describe("the small helpers", () => {
  it("groups agents' tools by server, and lists every project the data names", () => {
    const uses = toolUses([
      agent("One", [{ server_id: SERVER, server: null, tool: "a", level: "read", live: true }]),
      agent("Two", [{ server_id: SERVER, server: null, tool: "b", level: "read", live: true }]),
    ]);
    expect(uses).toHaveLength(1);
    expect(uses[0]?.server).toBe("A removed MCP server");
    expect(uses[0]?.live).toBe(true);
    expect(uses[0]?.tools.map((t) => t.agent)).toEqual(["One", "Two"]);
    const registry = [connector("maps", "Map Tiles", [{ project_id: "west", status: "live" }, { project_id: "west", status: "live" }])];
    expect(allProjects(null, registry, (id) => id.toUpperCase())).toEqual([{ slug: "west", name: "WEST", services: [] }]);
  });
});
