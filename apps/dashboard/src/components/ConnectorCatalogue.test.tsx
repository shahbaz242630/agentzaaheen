import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ConnectGuide, ConnectService, ConnectionsPage, ConnectorItem } from "../api";
import { ConnectorCatalogue, usedByWords } from "./ConnectorCatalogue";
import { ConnectorsPanel } from "./ConnectorsPanel";
import { ConnectWizard } from "./ConnectWizard";

// Made-up projects and services: the counts come from the data, for any workspace.
const OFF: ConnectService = {
  connector: "mailhost",
  display_name: "Mail Host",
  status: "not_connected",
  connected_at: null,
  rotated_at: null,
  status_at: null,
  last_read_at: null,
  last_read_code: null,
  last_probe_at: null,
  last_probe_codes: [],
  key_expires_at: null,
  settings: {},
  write_proof: "scopes",
  needs_key: false,
  provider: "microsoft",
};
const BOX = { address: "team@shop.test", read_today: 0, last_poll_at: null, last_poll_code: null, needs_reconnecting: false };
const LIVE: ConnectService = { ...OFF, status: "live", mailbox: BOX };
const PAGE: ConnectionsPage = {
  available: true,
  projects: [
    { slug: "north", name: "North Shop", services: [LIVE] },
    { slug: "south", name: "South Shop", services: [{ ...LIVE, status: "failing" }] },
    { slug: "west", name: "West Shop", services: [OFF] },
  ],
};

function item(id: string, name: string, extra: Partial<ConnectorItem> = {}): ConnectorItem {
  return {
    id,
    name,
    category: "Email",
    description: `${name}: reads the inbox.`,
    version: "2.0.0",
    level: "read",
    hosts: ["graph.mail.test"],
    endpoints: ["/me/messages"],
    key_slots: [],
    fingerprint: "e".repeat(64),
    uses: [], // the registry does not count mailboxes: the connections do
    state: "on",
    ...extra,
  };
}
const MAIL = item("mailhost", "Mail Host");
const SPARE = item("spare", "Spare Feed", { state: "changed", key_slots: ["token"], uses: [{ project_id: "east", status: "live" }] });

const GUIDE: ConnectGuide = {
  connector: "mailhost",
  display_name: "Mail Host",
  steps: ["Register an app."],
  deep_link: null,
  required_read_permissions: ["Mail: read"],
  settings: [],
  key_label: null,
  key_format: "oauth",
  key_prefix: null,
  expiry: "none",
  default_days: null,
  write_proof: "scopes",
  unverified_reason: null,
  needs_key: false,
  key_refusals: [],
  attest_required: false,
  oauth: { provider: "microsoft", scopes: ["Mail.Read"], callback_path: "/api/oauth/callback" },
};

type Answer = [number, unknown];
function serve(routes: Record<string, Answer>) {
  const fetch = vi.fn((path: string) => {
    const [status, body] = routes[path] ?? [404, { detail: "missing" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the Connectors catalogue", () => {
  it("counts every project that uses a connector, mailboxes included", () => {
    render(<ConnectorCatalogue items={[MAIL, SPARE]} empty="None." connections={PAGE} projectName={(id) => id} />);
    const cards = screen.getByRole("list", { name: "Connectors" });
    // Live on one project, failing on another: both use it; the third only has it on offer.
    expect(within(cards).getByRole("button", { name: "Mail Host" }).closest("li")).toHaveTextContent("Used by 2 projects");
    const spare = within(cards).getByRole("button", { name: "Spare Feed" }).closest("li");
    expect(spare).toHaveTextContent("Used by 1 project");
    expect(spare).toHaveTextContent("Email · Changed since approved, so off");
  });

  it("opens a connector's page: what it reads, who uses it and how, its switch, its detail folded", async () => {
    const control = vi.fn(() => <button type="button">Switch off</button>);
    render(
      <ConnectorCatalogue
        items={[MAIL, SPARE]}
        empty="None."
        connections={PAGE}
        projectName={(id) => `Project ${id}`}
        control={control}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Mail Host" }));
    expect(screen.getByRole("button", { name: "All connectors" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Switch off" })).toBeInTheDocument();
    const reads = screen.getByRole("region", { name: "What it reads" });
    expect(reads).toHaveTextContent("Mail Host: reads the inbox.");
    expect(reads).toHaveTextContent("Reads from graph.mail.test");
    expect(reads).toHaveTextContent("Read-only");
    expect(reads).toHaveTextContent("On");
    const users = screen.getByRole("region", { name: "Projects that use it" });
    expect(users).toHaveTextContent("North ShopLive");
    expect(users).toHaveTextContent("South ShopProblem: last reads failed");
    expect(users).not.toHaveTextContent("West Shop");
    // Without a Connect handler (read-only page), no Connect button.
    expect(screen.queryByRole("button", { name: /^Connect/ })).toBeNull();
    expect(screen.getByText("Endpoints: /me/messages")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "All connectors" }));
    await userEvent.click(screen.getByRole("button", { name: "Spare Feed" }));
    expect(screen.getByRole("region", { name: "Projects that use it" })).toHaveTextContent("Project eastLive");
    expect(screen.getByText("Key fields: token")).toBeInTheDocument();
  });

  it("says when nobody uses a connector, and the shelf's words when there is none", async () => {
    const { rerender } = render(
      <ConnectorCatalogue items={[item("idle", "Idle Feed")]} empty="Nothing here." connections={null} projectName={(id) => id} />,
    );
    expect(screen.getByRole("button", { name: "Idle Feed" }).closest("li")).toHaveTextContent("Not used yet");
    await userEvent.click(screen.getByRole("button", { name: "Idle Feed" }));
    expect(screen.getByText("No project uses it yet.")).toBeInTheDocument();
    rerender(<ConnectorCatalogue items={[]} empty="Nothing here." connections={null} projectName={(id) => id} />);
    expect(screen.getByText("Nothing here.")).toBeInTheDocument();
    expect(usedByWords(0)).toBe("Not used yet");
    expect(usedByWords(3)).toBe("Used by 3 projects");
  });

  it("Connect on a connector's page opens the wizard for that service: only the project is asked", async () => {
    const fetch = serve({
      "/api/connections": [200, PAGE],
      "/api/connections/west/mailhost/guide": [200, GUIDE],
    });
    vi.stubGlobal("location", { hostname: "localhost", port: "8765", origin: "http://localhost:8765" });
    render(<ConnectorsPanel canSign view="catalogue" catalogue={{ items: [MAIL], empty: "None." }} projectName={(id) => id} />);
    await userEvent.click(await screen.findByRole("button", { name: "Mail Host" }));
    await userEvent.click(await screen.findByRole("button", { name: "Connect Mail Host" }));
    expect(screen.getByRole("heading", { name: "Connect Mail Host" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Connect a service" })).toBeNull();
    const steps = screen.getByRole("list", { name: "Steps" });
    expect(within(steps).getByText("1. Project")).toBeInTheDocument();
    expect(within(steps).queryByText(/Service/)).toBeNull();
    // Only the project that does not have it yet is offered.
    expect(screen.queryByRole("radio", { name: "North Shop" })).toBeNull();
    await userEvent.click(screen.getByRole("radio", { name: "West Shop" }));
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByRole("heading", { name: "Make your own OAuth app for Mail Host" })).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith("/api/connections/west/mailhost/guide", expect.anything());
    // Back goes to the project, not to a service list.
    await userEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("heading", { name: "Which project is it for?" })).toBeInTheDocument();
  });

  it("says when every project offered a service already has it", () => {
    const full: ConnectionsPage = { available: true, projects: [{ slug: "north", name: "North Shop", services: [LIVE] }] };
    render(
      <ConnectWizard
        page={full}
        start={{ intent: "connect", slug: null, connector: "mailhost" }}
        canSign
        onPage={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByText("Every project offered Mail Host already has it.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });

  it("offers no Connect when no project can take the service, and shows the catalogue when connections fail", async () => {
    serve({ "/api/connections": [500, { detail: "boom" }] });
    render(<ConnectorsPanel canSign view="catalogue" catalogue={{ items: [MAIL], empty: "None." }} />);
    expect(await screen.findByText(/Connected services could not be loaded/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connect a service" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Mail Host" }));
    expect(screen.queryByRole("button", { name: "Connect Mail Host" })).toBeNull();
  });
});
