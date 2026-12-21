import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ConnectGuide, ConnectService, RegistryPage } from "../api";
import sample from "../contract/sample.json";
import { CustomizeView } from "./CustomizeView";

// The Customize page's tabs with a database (switches): made-up projects only.
const page = { ...(sample.registry as RegistryPage), switches: true };

const OFFERED: ConnectService = {
  connector: "ledger",
  display_name: "Ledger",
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
  write_proof: "probe",
};
const CONNECTIONS = {
  available: true,
  projects: [
    { slug: "north", name: "North Shop", services: [OFFERED] },
    { slug: "south", name: "South Shop", services: [] },
  ],
};
const GUIDE: ConnectGuide = {
  connector: "ledger",
  display_name: "Ledger",
  steps: ["Make a read key."],
  deep_link: null,
  required_read_permissions: ["Books: read"],
  settings: [],
  key_label: "Ledger read key",
  key_format: "^lk_[A-Za-z0-9]{10,200}$",
  key_prefix: "lk_",
  expiry: "default",
  default_days: 90,
  write_proof: "probe",
  unverified_reason: null,
};
const ALERTS = {
  switches: true,
  vault: true,
  settings: [
    { setting: "ntfy", saved: true, ends_with: "abcd", saved_at: null, from_credential: false, changed: false },
    { setting: "healthchecks", saved: false, ends_with: null, saved_at: null, from_credential: false, changed: false },
    { setting: "checker", saved: true, ends_with: null, saved_at: null, from_credential: true, changed: false },
  ],
};

function serve() {
  const routes: Record<string, unknown> = {
    "/api/connections": CONNECTIONS,
    "/api/connections/north/ledger/guide": GUIDE,
    "/api/alert-keys": ALERTS,
  };
  const fetch = vi.fn((path: string) => {
    const body = routes[path];
    return Promise.resolve(
      new Response(JSON.stringify(body ?? { detail: "missing" }), { status: body === undefined ? 404 : 200 }),
    );
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

const names: Record<string, string> = { zaaheen: "Alpha Shop", eva: "Beta Shop" };
const projectName = (id: string) => names[id] ?? id;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the Customize page's tabs", () => {
  it("counts projects and alerts on their tabs, and moves the alert set-up out of Keys", async () => {
    const fetch = serve();
    render(<CustomizeView page={page} projectName={projectName} onChange={vi.fn()} />);
    expect(fetch).toHaveBeenCalledWith("/api/alert-keys", expect.anything());
    const projects = await screen.findByRole("tab", { name: /Project connections/ });
    // North and South from the connections, and any project a connector's use names (the sample's own).
    await within(projects).findByText(/^[0-9]+$/);
    expect(Number(within(projects).getByText(/^[0-9]+$/).textContent)).toBeGreaterThanOrEqual(2);
    expect(await screen.findByRole("tab", { name: "Alerts 2" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: /^Keys/ }));
    expect(screen.queryByRole("heading", { name: "Alerts" })).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: /^Alerts/ }));
    expect(await screen.findByRole("heading", { name: "Alerts" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Discover" })).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: /Project connections/ }));
    expect(await screen.findByRole("region", { name: "North Shop" })).toBeInTheDocument();
  });

  it("opens on Project connections when Home asks for it", async () => {
    serve();
    render(<CustomizeView page={page} projectName={projectName} onChange={vi.fn()} startTab="projects" />);
    expect(await screen.findByRole("tab", { name: /Project connections/, selected: true })).toBeInTheDocument();
  });

  it("splits Settings into General, Site and sign-in, AI models, Privacy and Board approvals", async () => {
    serve();
    render(<CustomizeView page={page} projectName={projectName} onChange={vi.fn()} />);
    await userEvent.click(screen.getByRole("tab", { name: "Settings" }));
    const parts = screen.getByRole("group", { name: "Settings part" });
    expect(within(parts).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "General",
      "Site and sign-in",
      "AI models",
      "Privacy",
      "Board approvals",
    ]);
    expect(within(parts).getByRole("button", { name: "General" })).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByText(/The settings could not be loaded/)).toBeInTheDocument();
    await userEvent.click(within(parts).getByRole("button", { name: "AI models" }));
    expect(screen.getByRole("heading", { name: "Models" })).toBeInTheDocument();
    expect(screen.queryByText(/The settings could not be loaded/)).toBeNull();
    await userEvent.click(within(parts).getByRole("button", { name: "Site and sign-in" }));
    expect(screen.queryByRole("heading", { name: "Models" })).toBeNull();
    await userEvent.click(within(parts).getByRole("button", { name: "Privacy" }));
    expect(await screen.findByRole("heading", { name: "Customer names" })).toBeInTheDocument();
    await userEvent.click(within(parts).getByRole("button", { name: "Board approvals" }));
    expect(await screen.findByText(/The projects could not be loaded/)).toBeInTheDocument();
  });

  it("opens the wizard once for each chat Connect card, never again on a tab switch", async () => {
    serve();
    const connect = { slug: "north", connector: "ledger", round: 100 };
    const { rerender } = render(
      <CustomizeView page={page} projectName={projectName} onChange={vi.fn()} connect={connect} />,
    );
    expect(await screen.findByRole("heading", { name: "Make a read-only key at Ledger" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: /Skills/ }));
    await userEvent.click(screen.getByRole("tab", { name: /^Connectors/ }));
    expect(await screen.findByRole("heading", { name: "Connect a service" })).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Steps" })).toBeNull();
    // The same card again: the page goes back to Connectors with the wizard open once more.
    await userEvent.click(screen.getByRole("tab", { name: /Skills/ }));
    rerender(<CustomizeView page={page} projectName={projectName} onChange={vi.fn()} connect={{ ...connect, round: 101 }} />);
    expect(screen.getByRole("tab", { name: /^Connectors/ })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByRole("heading", { name: "Make a read-only key at Ledger" })).toBeInTheDocument();
  });

  it("does not open the wizard again for a card already opened, when the page comes back", async () => {
    serve();
    render(
      <CustomizeView page={page} projectName={projectName} onChange={vi.fn()} connect={{ slug: "north", connector: "ledger", round: 100 }} />,
    );
    expect(await screen.findByRole("heading", { name: "Connect a service" })).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Steps" })).toBeNull();
  });
});
