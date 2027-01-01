import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ConnectGuide, ConnectResult, ConnectService, ConnectionsPage } from "../api";
import { CONNECT_PROBLEM, connectProblem } from "../format";
import {
  ConnectWizard,
  ConnectorsPanel,
  OAuthReturnNote,
  browserPattern,
  callbackAddress,
  canReconnect,
  clientProblem,
  directoryProblem,
  keyProblem,
  providerWords,
  readOAuthReturn,
  removeAtProvider,
  settingProblem,
} from "./ConnectorsPanel";

// Long walks through the connect form take 4 to 5 s on a busy computer; the usual limit is 5.
vi.setConfig({ testTimeout: 15_000 });

// Never a real key, in no vendor's shape.
const KEY = "zk_live_" + "Q7".repeat(12);
// Another vendor's shape, made up, split so no secret scanner trips on it.
const WRONG_KEY = "sk" + "_live_" + "abcdefghijklmnop";
const SIGNED = { id: "cred", response: { signature: "sig" } };

const NOT_CONNECTED: ConnectService = {
  connector: "acme",
  display_name: "Acme Billing",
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
const LIVE: ConnectService = {
  ...NOT_CONNECTED,
  status: "live",
  connected_at: "2026-12-01T09:00:00Z",
  status_at: "2026-12-01T09:00:00Z",
  last_read_at: "2026-12-05T08:00:00Z",
  last_read_code: "read.ok",
  last_probe_at: "2026-12-01T09:00:00Z",
  last_probe_codes: ["probe.read.passed", "probe.write.refused_as_expected"],
  key_expires_at: "2099-06-01T00:00:00Z",
  settings: { account: "acme-shop" },
};
const ZAAHEEN = {
  slug: "zaaheen",
  name: "Zaaheen",
  services: [LIVE, { ...NOT_CONNECTED, connector: "zonly", display_name: "Zaaheen Only", status: "refused_now_writes" as const }],
};
const PAGE: ConnectionsPage = {
  available: true,
  projects: [ZAAHEEN, { slug: "eva", name: "Eva", services: [NOT_CONNECTED] }],
};
const CONNECTED: ConnectionsPage = { ...PAGE, projects: [ZAAHEEN, { slug: "eva", name: "Eva", services: [LIVE] }] };
const ACCOUNT = { name: "account", label: "Account name", kind: "string" as const, required: true, pattern: "^[a-z0-9-]{1,40}$" };
const REPOS = { name: "repos", label: "Repositories", kind: "list" as const, required: false, pattern: null };
const GUIDE: ConnectGuide = {
  connector: "acme",
  display_name: "Acme Billing",
  steps: ["Open Developers, then API keys.", "Create a restricted key with read access only."],
  deep_link: "https://dashboard.acme.test/apikeys/create",
  required_read_permissions: ["Products: read", "Subscriptions: read"],
  settings: [ACCOUNT, REPOS],
  key_label: "Acme read key",
  key_format: "^zk_(live|test)_[A-Za-z0-9]{10,200}$",
  key_prefix: "zk_",
  expiry: "default",
  default_days: 90,
  write_proof: "probe",
  unverified_reason: null,
};
const READ_OK = { kind: "read" as const, good: true, status: 200, says: "Read ✓: the key can read." };
const PROBES_OK = [
  READ_OK,
  { kind: "write" as const, good: true, status: 403, says: "Write refused ✓: the key cannot change anything." },
];
const ACCEPTED: ConnectResult = {
  accepted: true,
  alarm: false,
  code: "connect.accepted",
  says: "The key can read, and it was refused when it tried to change something, so it is read-only.",
  probes: PROBES_OK,
  key_expires_at: null,
  page: CONNECTED,
};
const REFUSED: ConnectResult = {
  accepted: false,
  alarm: false,
  code: "connect.key_can_write",
  says: "The key is allowed to change things, so it was not stored. Make a read-only key with only the read permissions listed.",
  probes: [READ_OK, { kind: "write", good: false, status: 400, says: "Write allowed ✗ (http 400): the key is allowed to change things." }],
  key_expires_at: null,
  page: PAGE,
};
const NEEDS: Answer = [409, { detail: "connect.needs_passkey" }];
const OPTIONS: Answer = [200, { options: { challenge: "c" } }];

type Answer = [number, unknown];

function said(code: string): string {
  return CONNECT_PROBLEM[code] ?? "(no words)";
}

// A pretend server: "METHOD path" answers its queued replies in turn (the last one again when it runs out).
function serve(routes: Record<string, Answer[]>) {
  const queues = new Map(Object.entries(routes).map(([k, v]) => [k, [...v]]));
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const queue = queues.get(`${init?.method ?? "GET"} ${path}`) ?? [];
    const [status, body] = (queue.length > 1 ? queue.shift() : queue[0]) ?? [404, { detail: "missing" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

// Every change the page asked for (each project's publishing is only read, though that read is a POST).
function sent(fetch: ReturnType<typeof serve>) {
  return fetch.mock.calls
    .filter(([path, init]) => init?.method === "POST" && !path.endsWith("/publishing/read"))
    .map(([path, init]) => ({ path, body: JSON.parse(typeof init?.body === "string" ? init.body : "{}") as Record<string, unknown> }));
}

function windowsHello() {
  class FakeCredential {
    toJSON() {
      return SIGNED;
    }
  }
  const credentials = { get: vi.fn(() => Promise.resolve(new FakeCredential())) };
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

// From the grid to the key step for Acme Billing on Eva, through every step of the wizard.
async function toKeyStep() {
  await userEvent.click(await screen.findByRole("button", { name: "Connect a service" }));
  expect(screen.getByRole("heading", { name: "Which project is it for?" })).toHaveFocus();
  await userEvent.click(screen.getByRole("radio", { name: "Eva" }));
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getByRole("heading", { name: "Which service for Eva?" })).toHaveFocus();
  await userEvent.click(screen.getByRole("radio", { name: "Acme Billing" }));
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByRole("heading", { name: "Make a read-only key at Acme Billing" })).toHaveFocus();
  await userEvent.click(screen.getByRole("button", { name: "I have the key" }));
  expect(screen.getByRole("heading", { name: "Settings and key" })).toHaveFocus();
}

// Opens one connection's own page from its project's section (the nth card of that name, for repeated names).
async function openCard(project: string, service: string, nth = 0) {
  const section = await screen.findByRole("region", { name: project });
  const card = within(section).getAllByRole("button", { name: service })[nth];
  if (card === undefined) throw new Error(`no card ${service} on ${project}`);
  await userEvent.click(card);
}

// Back from a connection's page to every project's cards.
async function backToGrid() {
  await userEvent.click(screen.getByRole("button", { name: "All project connections" }));
}

// Opens a connection's page and its Manage menu ("Acme Billing on Zaaheen").
async function manage(where: string) {
  const [service = "", project = ""] = where.split(" on ");
  await openCard(project, service);
  await userEvent.click(screen.getByRole("button", { name: `Manage ${where}` }));
}

// Opens a project's "Add a service" picker, where a service the project does not have yet is connected from.
async function addService(project: string) {
  await userEvent.click(await screen.findByRole("button", { name: `Add a service to ${project}` }));
}

function noKeyOnThePage() {
  expect(document.body.innerHTML).not.toContain(KEY);
  for (const input of document.querySelectorAll("input")) expect(input.value).not.toBe(KEY);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the Connectors grid", () => {
  it("shows each project's services as cards, how each stands in words, never a key", async () => {
    serve({ "GET /api/connections": [[200, PAGE]] });
    render(<ConnectorsPanel canSign />);
    const zaaheen = await screen.findByRole("region", { name: "Zaaheen" });
    const cards = within(zaaheen).getByRole("list", { name: "What Zaaheen uses" });
    expect(within(cards).getByRole("button", { name: "Acme Billing" }).closest("li")).toHaveTextContent("Live");
    expect(within(cards).getByRole("button", { name: "Zaaheen Only" }).closest("li")).toHaveTextContent(
      "Stopped: key can now write",
    );
    const eva = screen.getByRole("region", { name: "Eva" });
    expect(within(eva).getByText("No services connected yet.")).toBeInTheDocument();
    expect(within(eva).queryByText("Not connected")).toBeNull();
    // A card opens its own page: how it stands, its key's end, and one Manage menu.
    await openCard("Zaaheen", "Acme Billing");
    expect(screen.getByRole("button", { name: "All project connections" })).toHaveFocus();
    expect(screen.getByRole("heading", { level: 2, name: "Acme Billing" })).toBeInTheDocument();
    expect(screen.getByText(/Key ends/)).toBeInTheDocument();
    const menu = screen.getByRole("button", { name: "Manage Acme Billing on Zaaheen" });
    expect(menu).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(menu);
    expect(menu).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("menuitem", { name: "New key for Acme Billing on Zaaheen" })).toBeEnabled();
    expect(screen.getByRole("menuitem", { name: "Disconnect Acme Billing on Zaaheen" })).toBeEnabled();
    expect(screen.getByRole("menuitem", { name: "Remove Acme Billing on Zaaheen" })).toHaveClass("text-alert");
    expect(screen.queryByRole("menuitem", { name: /^Connect/ })).toBeNull();
    // The developer detail is folded away.
    expect(screen.getByText("Connector: acme")).toBeInTheDocument();
    await backToGrid();
    await openCard("Zaaheen", "Zaaheen Only");
    expect(screen.getByText(/reading stopped\. Make a read-only key and use New key/)).toBeInTheDocument();
    await backToGrid();
    await addService("Eva");
    expect(screen.getByRole("button", { name: "Connect Acme Billing on Eva" })).toBeEnabled();
  });

  it("says when connecting needs the database", async () => {
    serve({ "GET /api/connections": [[200, { available: false, projects: [] }]] });
    render(<ConnectorsPanel canSign />);
    expect(await screen.findByText(said("connect.not_available"))).toBeInTheDocument();
  });

  it("without a passkey it says to set one up and offers no Connect", async () => {
    serve({ "GET /api/connections": [[200, PAGE]] });
    render(<ConnectorsPanel canSign={false} />);
    expect(await screen.findByRole("button", { name: "Add a service to Eva" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Connect Acme Billing on Eva" })).toBeNull();
    await manage("Acme Billing on Zaaheen");
    expect(screen.getByRole("menuitem", { name: "New key for Acme Billing on Zaaheen" })).toBeDisabled();
    cleanup();
    render(<ConnectorsPanel canSign={false} view="catalogue" />);
    expect(await screen.findByText(/Set up your passkey first/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connect a service" })).toBeNull();
  });

  it("disconnects without Windows Hello and shows the new grid", async () => {
    const credentials = windowsHello();
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "POST /api/connections/zaaheen/acme/disconnect": [[200, CONNECTED]],
    });
    render(<ConnectorsPanel canSign />);
    await manage("Acme Billing on Zaaheen");
    await userEvent.click(screen.getByRole("menuitem", { name: "Disconnect Acme Billing on Zaaheen" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Acme Billing is disconnected from Zaaheen. Its key was deleted.");
    expect(credentials.get).not.toHaveBeenCalled();
    expect(sent(fetch)).toEqual([{ path: "/api/connections/zaaheen/acme/disconnect", body: {} }]);
  });

  it("a refusal to remove is said in plain words", async () => {
    serve({
      "GET /api/connections": [[200, PAGE]],
      "POST /api/connections/zaaheen/zonly/remove": [[409, { detail: "connect.not_connected" }]],
    });
    render(<ConnectorsPanel canSign />);
    await manage("Zaaheen Only on Zaaheen");
    await userEvent.click(screen.getByRole("menuitem", { name: "Remove Zaaheen Only on Zaaheen" }));
    const ask = screen.getByRole("group", { name: /Remove the key for Zaaheen Only on Zaaheen\?/ });
    await userEvent.click(within(ask).getByRole("button", { name: "Remove" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(said("connect.not_connected"));
  });

  it("asks before removing, since the key is deleted for good; Cancel and Escape send nothing", async () => {
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "POST /api/connections/zaaheen/acme/remove": [[200, CONNECTED]],
    });
    render(<ConnectorsPanel canSign />);
    await manage("Acme Billing on Zaaheen");
    const menu = screen.getByRole("button", { name: "Manage Acme Billing on Zaaheen" });
    await userEvent.click(screen.getByRole("menuitem", { name: "Remove Acme Billing on Zaaheen" }));
    expect(screen.queryByRole("menu")).toBeNull();
    const ask = screen.getByRole("group", { name: /Remove the key for Acme Billing on Zaaheen\?/ });
    expect(ask).toHaveTextContent(
      "Remove the key for Acme Billing on Zaaheen? The key is deleted and can't be recovered; history is kept.",
    );
    // Focus starts on the safe choice, and goes back to Manage after Cancel.
    expect(within(ask).getByRole("button", { name: "Cancel" })).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(screen.queryByRole("group", { name: /Remove the key/ })).toBeNull();
    expect(menu).toHaveFocus();
    // From the keyboard: Enter opens the menu on its first item, the arrows wrap to Remove, Escape cancels.
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("menuitem", { name: "New key for Acme Billing on Zaaheen" })).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}");
    expect(screen.getByRole("menuitem", { name: "Remove Acme Billing on Zaaheen" })).toHaveFocus();
    await userEvent.keyboard("{ArrowDown}");
    expect(screen.getByRole("menuitem", { name: "New key for Acme Billing on Zaaheen" })).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}{Enter}");
    expect(screen.getByRole("group", { name: /Remove the key/ })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("group", { name: /Remove the key/ })).toBeNull();
    expect(menu).toHaveFocus();
    // Escape in the menu closes it, back on Manage.
    await userEvent.keyboard("{Enter}");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(menu).toHaveFocus();
    expect(sent(fetch)).toEqual([]);
    // Confirmed: only then is it sent.
    await userEvent.click(menu);
    await userEvent.click(screen.getByRole("menuitem", { name: "Remove Acme Billing on Zaaheen" }));
    const again = screen.getByRole("group", { name: /Remove the key/ });
    await userEvent.click(within(again).getByRole("button", { name: "Remove" }));
    expect(await screen.findByRole("status")).toHaveTextContent("its history is kept");
    expect(sent(fetch)).toEqual([{ path: "/api/connections/zaaheen/acme/remove", body: {} }]);
  });

  it("disconnect needs no confirm", async () => {
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "POST /api/connections/zaaheen/acme/disconnect": [[200, CONNECTED]],
    });
    render(<ConnectorsPanel canSign />);
    await manage("Acme Billing on Zaaheen");
    await userEvent.click(screen.getByRole("menuitem", { name: "Disconnect Acme Billing on Zaaheen" }));
    expect(screen.queryByRole("group", { name: /Remove the key/ })).toBeNull();
    await screen.findByRole("status");
    expect(sent(fetch)).toHaveLength(1);
  });
});

describe("each project's column and its Add a service", () => {
  const BILLING = { ...LIVE, category: "Revenue", description: "Payments and subscriptions, read-only." };
  const STOPPED: ConnectService = {
    ...NOT_CONNECTED,
    connector: "codehost",
    display_name: "Code Host",
    status: "disconnected",
    status_at: "2026-12-02T09:00:00Z",
  };
  const ISSUES: ConnectService = {
    ...NOT_CONNECTED,
    connector: "tracker",
    display_name: "Issue Tracker",
    category: "Work",
    description: "Open issues and their age, read-only.",
  };
  const WATCH: ConnectService = {
    ...NOT_CONNECTED,
    connector: "uptime",
    display_name: "Uptime",
    needs_key: false,
    category: "Monitoring",
    description: "Whether your public addresses answer.",
  };
  const MIXED: ConnectionsPage = {
    available: true,
    projects: [
      { slug: "alpha", name: "Alpha", services: [BILLING, STOPPED, ISSUES, WATCH] },
      { slug: "beta", name: "Beta", services: [{ ...BILLING, status: "not_connected" }, ISSUES] },
      { slug: "gamma", name: "Gamma", services: [BILLING] },
    ],
  };

  it("shows only the services a project uses, whatever their state, with their usual actions", async () => {
    serve({ "GET /api/connections": [[200, MIXED]] });
    render(<ConnectorsPanel canSign />);
    const alpha = await screen.findByRole("region", { name: "Alpha" });
    expect(within(alpha).getByRole("button", { name: "Acme Billing" }).closest("li")).toHaveTextContent("Revenue");
    expect(within(alpha).getByRole("button", { name: "Code Host" }).closest("li")).toHaveTextContent("Disconnected");
    expect(within(alpha).queryByText("Issue Tracker")).toBeNull();
    expect(within(alpha).queryByText("Uptime")).toBeNull();
    expect(within(alpha).queryByText("Not connected")).toBeNull();
    // How many it uses, beside its name.
    expect(within(alpha).getByLabelText("2 in use")).toBeInTheDocument();
    // A project with every offered service added has nothing to add.
    const gamma = screen.getByRole("region", { name: "Gamma" });
    expect(within(gamma).queryByRole("button", { name: "Add a service to Gamma" })).toBeNull();
    // A disconnected service keeps its card, with Connect and Remove in its Manage menu.
    await manage("Code Host on Alpha");
    expect(screen.getByRole("menuitem", { name: "Connect Code Host on Alpha" })).toBeEnabled();
    expect(screen.getByRole("menuitem", { name: "Remove Code Host on Alpha" })).toBeEnabled();
    expect(screen.queryByRole("menuitem", { name: /New key/ })).toBeNull();
    await backToGrid();
    await manage("Acme Billing on Alpha");
    expect(screen.getByRole("menuitem", { name: "New key for Acme Billing on Alpha" })).toBeEnabled();
    expect(screen.getByText("Payments and subscriptions, read-only.")).toBeInTheDocument();
  });

  it("an empty project says so plainly and offers Add a service", async () => {
    serve({ "GET /api/connections": [[200, MIXED]] });
    render(<ConnectorsPanel canSign />);
    const beta = await screen.findByRole("region", { name: "Beta" });
    expect(within(beta).getByText("No services connected yet.")).toBeInTheDocument();
    expect(within(beta).getByRole("button", { name: "Add a service to Beta" })).toBeEnabled();
    expect(within(beta).queryByText("Acme Billing")).toBeNull();
  });

  it("Add a service lists only the services the project does not have yet, with category, description and read-only", async () => {
    serve({ "GET /api/connections": [[200, MIXED]] });
    render(<ConnectorsPanel canSign />);
    const add = await screen.findByRole("button", { name: "Add a service to Alpha" });
    expect(add).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(add);
    expect(add).toHaveAttribute("aria-expanded", "true");
    const picker = screen.getByRole("group", { name: "Add a service to Alpha" });
    expect(add).toHaveAttribute("aria-controls", picker.id);
    const options = within(picker).getAllByRole("button", { name: /^Connect / });
    expect(options.map((b) => b.getAttribute("aria-label"))).toEqual([
      "Connect Issue Tracker on Alpha",
      "Connect Uptime on Alpha",
    ]);
    const tracker = within(picker).getByRole("button", { name: "Connect Issue Tracker on Alpha" });
    expect(tracker).toHaveTextContent("Work");
    expect(tracker).toHaveTextContent("read-only");
    expect(tracker).toHaveAccessibleDescription(/Open issues and their age, read-only\. Connect it with a read-only key\./);
    expect(within(picker).getByRole("button", { name: "Connect Uptime on Alpha" })).toHaveTextContent("no key needed");
    // Only Alpha's picker opened.
    expect(screen.queryByRole("group", { name: "Add a service to Beta" })).toBeNull();
  });

  it("is used from the keyboard: focus starts on the first service, arrows move, Escape closes back to the button", async () => {
    const fetch = serve({ "GET /api/connections": [[200, MIXED]] });
    render(<ConnectorsPanel canSign />);
    const add = await screen.findByRole("button", { name: "Add a service to Alpha" });
    add.focus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("button", { name: "Connect Issue Tracker on Alpha" })).toHaveFocus();
    await userEvent.keyboard("{ArrowDown}");
    expect(screen.getByRole("button", { name: "Connect Uptime on Alpha" })).toHaveFocus();
    await userEvent.keyboard("{ArrowDown}");
    expect(screen.getByRole("button", { name: "Connect Issue Tracker on Alpha" })).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}");
    expect(screen.getByRole("button", { name: "Connect Uptime on Alpha" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("group", { name: "Add a service to Alpha" })).toBeNull();
    expect(add).toHaveFocus();
    // Cancel closes it too; nothing was sent.
    await userEvent.click(add);
    await userEvent.click(within(screen.getByRole("group", { name: "Add a service to Alpha" })).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("group", { name: "Add a service to Alpha" })).toBeNull();
    expect(add).toHaveFocus();
    expect(sent(fetch)).toEqual([]);
  });

  it("choosing a service starts the Connect wizard for that project and service", async () => {
    const fetch = serve({
      "GET /api/connections": [[200, MIXED]],
      "GET /api/connections/beta/tracker/guide": [[200, { ...GUIDE, connector: "tracker", display_name: "Issue Tracker" }]],
    });
    render(<ConnectorsPanel canSign />);
    await addService("Beta");
    await userEvent.click(screen.getByRole("button", { name: "Connect Issue Tracker on Beta" }));
    expect(await screen.findByRole("heading", { name: "Make a read-only key at Issue Tracker" })).toHaveFocus();
    expect(fetch).toHaveBeenCalledWith("/api/connections/beta/tracker/guide", expect.anything());
    // Straight to the guide: the project and service are already chosen; the picker closed.
    const steps = screen.getByRole("list", { name: "Steps" });
    expect(within(steps).queryByText(/Project/)).toBeNull();
    expect(within(steps).queryByText(/Service/)).toBeNull();
    expect(screen.queryByRole("group", { name: "Add a service to Beta" })).toBeNull();
    expect(screen.getByRole("button", { name: "Add a service to Beta" })).toHaveAttribute("aria-expanded", "false");
  });
});

describe("opened from the chat's Connect card (ADR-SEC-021)", () => {
  it("opens the wizard straight on that project's service guide, asking for nothing in the chat", async () => {
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/zaaheen/acme/guide": [[200, GUIDE]],
    });
    render(<ConnectorsPanel canSign startWith={{ slug: "zaaheen", connector: "acme" }} />);
    expect(await screen.findByRole("heading", { name: "Make a read-only key at Acme Billing" })).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith("/api/connections/zaaheen/acme/guide", expect.anything());
    const steps = screen.getByRole("list", { name: "Steps" });
    expect(within(steps).queryByText(/Project/)).toBeNull();
  });
});

describe("the Connect wizard", () => {
  it("goes project, service, guide, settings and key, Windows Hello, then shows the probes and live", async () => {
    const credentials = windowsHello();
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/eva/acme/guide": [[200, GUIDE]],
      "POST /api/connections/eva/acme/connect": [NEEDS, [200, ACCEPTED]],
      "POST /api/connections/eva/acme/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await userEvent.click(await screen.findByRole("button", { name: "Connect a service" }));
    // One heading at a time: the wizard takes the place of the "Connect a service" panel.
    expect(screen.getAllByRole("heading", { name: "Connect a service" })).toHaveLength(1);
    const steps = screen.getByRole("list", { name: "Steps" });
    expect(within(steps).getByText("1. Project")).toHaveAttribute("aria-current", "step");
    await userEvent.click(screen.getByRole("radio", { name: "Eva" }));
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await userEvent.click(screen.getByRole("radio", { name: "Acme Billing" }));
    await userEvent.click(screen.getByRole("button", { name: "Next" }));

    // The guide: numbered steps, a link to the vendor's page, the exact permissions to tick.
    await screen.findByRole("heading", { name: "Make a read-only key at Acme Billing" });
    expect(screen.getByText("Open Developers, then API keys.").closest("ol")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /Open Acme Billing/ });
    expect(link).toHaveAttribute("href", "https://dashboard.acme.test/apikeys/create");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    const permissions = screen.getByRole("list", { name: "Permissions to tick" });
    expect(within(permissions).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Products: read",
      "Subscriptions: read",
    ]);
    await userEvent.click(screen.getByRole("button", { name: "I have the key" }));

    // Settings and key: a live format check, the key in a password box.
    const submit = screen.getByRole("button", { name: "Test the key with Windows Hello" });
    expect(submit).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Account name"), "acme-shop");
    const keyBox = screen.getByLabelText("Acme read key");
    expect(keyBox).toHaveAttribute("type", "password");
    await userEvent.type(keyBox, WRONG_KEY);
    expect(screen.getByText("This is not a Acme read key: it should start with zk_.")).toBeInTheDocument();
    expect(keyBox).toHaveAttribute("aria-invalid", "true");
    expect(submit).toBeDisabled();
    await userEvent.clear(keyBox);
    await userEvent.type(keyBox, KEY);
    expect(screen.getByText("Looks like a Acme read key.")).toBeInTheDocument();
    await userEvent.click(submit);

    // The result: each probe in plain words, then live. The key is gone from the page.
    expect(await screen.findByRole("heading", { name: "Acme Billing is connected and live" })).toHaveFocus();
    const found = screen.getByRole("list", { name: "What the key test found" });
    expect(within(found).getByText("Read ✓: the key can read.")).toBeInTheDocument();
    expect(within(found).getByText("Write refused ✓: the key cannot change anything.")).toBeInTheDocument();
    expect(screen.getByText(/locked in the vault and never shown again/)).toBeInTheDocument();
    noKeyOnThePage();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    const input = { settings: { account: "acme-shop" }, key: KEY, expires_at: null, attest_read_only: false };
    expect(sent(fetch)).toEqual([
      { path: "/api/connections/eva/acme/connect", body: input },
      { path: "/api/connections/eva/acme/options", body: input },
      { path: "/api/connections/eva/acme/connect", body: { ...input, credential: SIGNED } },
    ]);
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("list", { name: "Steps" })).toBeNull();
    expect(screen.getByRole("button", { name: "Connect a service" })).toBeEnabled();
  });

  it("a key that is not proven read-only is not saved, and the page says what to fix", async () => {
    windowsHello();
    serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/eva/acme/guide": [[200, GUIDE]],
      "POST /api/connections/eva/acme/connect": [NEEDS, [200, REFUSED]],
      "POST /api/connections/eva/acme/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await toKeyStep();
    await userEvent.type(screen.getByLabelText("Account name"), "acme-shop");
    await userEvent.type(screen.getByLabelText("Acme read key"), KEY);
    await userEvent.click(screen.getByRole("button", { name: "Test the key with Windows Hello" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Not connected: nothing was saved");
    expect(alert).toHaveTextContent("Make a read-only key with only the read permissions listed.");
    expect(screen.getByText("Write allowed ✗ (http 400): the key is allowed to change things.")).toBeInTheDocument();
    noKeyOnThePage();
    await userEvent.click(screen.getByRole("button", { name: "Try another key" }));
    expect(screen.getByRole("heading", { name: "Make a read-only key at Acme Billing" })).toHaveFocus();
  });

  it("a refusal before the test says why in the server's plain words, and the key must be pasted again", async () => {
    windowsHello();
    serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/eva/acme/guide": [[200, GUIDE]],
      "POST /api/connections/eva/acme/connect": [
        NEEDS,
        [422, { detail: { code: "connect.secret_in_settings", why: "A setting looks like a key or password. (Repositories looks like a key or password.)" } }],
      ],
      "POST /api/connections/eva/acme/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await toKeyStep();
    await userEvent.type(screen.getByLabelText("Account name"), "acme-shop");
    await userEvent.type(screen.getByLabelText("Repositories (optional)"), "one, two");
    await userEvent.type(screen.getByLabelText("Acme read key"), KEY);
    await userEvent.click(screen.getByRole("button", { name: "Test the key with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("(Repositories looks like a key or password.)");
    expect(screen.getByLabelText("Acme read key")).toHaveValue("");
    expect(screen.getByLabelText("Account name")).toHaveValue("acme-shop");
    noKeyOnThePage();
  });

  it("too many tries is said plainly", async () => {
    windowsHello();
    serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/eva/acme/guide": [[200, GUIDE]],
      "POST /api/connections/eva/acme/connect": [NEEDS, [429, { detail: "connect.rate_limited" }]],
      "POST /api/connections/eva/acme/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await toKeyStep();
    await userEvent.type(screen.getByLabelText("Account name"), "acme-shop");
    await userEvent.type(screen.getByLabelText("Acme read key"), KEY);
    await userEvent.click(screen.getByRole("button", { name: "Test the key with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(said("connect.rate_limited"));
  });

  it("a new key opens on the guide, keeps the settings, and goes to the rotate address", async () => {
    windowsHello();
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/zaaheen/acme/guide": [[200, GUIDE]],
      "POST /api/connections/zaaheen/acme/rotate": [NEEDS, [200, { ...ACCEPTED, page: PAGE }]],
      "POST /api/connections/zaaheen/acme/rotate/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign />);
    await manage("Acme Billing on Zaaheen");
    await userEvent.click(screen.getByRole("menuitem", { name: "New key for Acme Billing on Zaaheen" }));
    expect(await screen.findByRole("heading", { name: "Make a read-only key at Acme Billing" })).toHaveFocus();
    expect(screen.queryByText("1. Project")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "I have the key" }));
    expect(screen.queryByLabelText("Account name")).toBeNull();
    expect(screen.getByText("Its settings stay as they are.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Acme read key"), KEY);
    await userEvent.click(screen.getByRole("button", { name: "Test the key with Windows Hello" }));
    expect(await screen.findByRole("heading", { name: "Acme Billing has its new key" })).toBeInTheDocument();
    expect(sent(fetch).map((c) => [c.path, c.body])).toEqual([
      ["/api/connections/zaaheen/acme/rotate", { key: KEY, expires_at: null, attest_read_only: false }],
      ["/api/connections/zaaheen/acme/rotate/options", { key: KEY, expires_at: null, attest_read_only: false }],
      ["/api/connections/zaaheen/acme/rotate", { key: KEY, expires_at: null, attest_read_only: false, credential: SIGNED }],
    ]);
    noKeyOnThePage();
  });

  it("works from the keyboard alone, and Escape closes it", async () => {
    serve({ "GET /api/connections": [[200, PAGE]] });
    render(<ConnectorsPanel canSign view="catalogue" />);
    const open = await screen.findByRole("button", { name: "Connect a service" });
    open.focus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("heading", { name: "Which project is it for?" })).toHaveFocus();
    // Only projects with a service left to connect are offered (every one on Zaaheen has a key).
    expect(screen.queryByRole("radio", { name: "Zaaheen" })).toBeNull();
    await userEvent.tab();
    expect(screen.getByRole("radio", { name: "Eva" })).toHaveFocus();
    await userEvent.keyboard(" ");
    expect(screen.getByRole("radio", { name: "Eva" })).toBeChecked();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Next" })).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("heading", { name: "Which service for Eva?" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("list", { name: "Steps" })).toBeNull();
  });

  it("an optional end date must be after today", async () => {
    windowsHello();
    serve({ "GET /api/connections": [[200, PAGE]], "GET /api/connections/eva/acme/guide": [[200, GUIDE]] });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await toKeyStep();
    expect(screen.getByText("Leave it empty and you will be reminded to make a new key after 90 days.")).toBeInTheDocument();
    const ends = screen.getByLabelText("The key's end date (optional)");
    await userEvent.type(ends, "2000-01-01");
    expect(screen.getByText("The end date must be after today.")).toBeInTheDocument();
    expect(ends).toHaveAttribute("aria-invalid", "true");
  });
});

describe("a key already saved on this server (Healthchecks)", () => {
  const TAG = { name: "tag", label: "Only checks with this tag", kind: "string" as const, required: false, pattern: "^[A-Za-z0-9_.-]{1,50}$" };
  const SAVED_GUIDE: ConnectGuide = { ...GUIDE, settings: [TAG], saved_key: true };

  it("offers the saved key first: no key to paste, the tag optional, and the server is asked to use its own key", async () => {
    windowsHello();
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/eva/acme/guide": [[200, SAVED_GUIDE]],
      "POST /api/connections/eva/acme/connect": [NEEDS, [200, ACCEPTED]],
      "POST /api/connections/eva/acme/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await toKeyStep();
    expect(screen.getByRole("radio", { name: "Use the Acme Billing key already saved on this server" })).toBeChecked();
    expect(screen.queryByLabelText("Acme read key")).toBeNull();
    expect(screen.getByText(/it is never shown here/)).toBeInTheDocument();
    const tag = screen.getByLabelText("Only checks with this tag (optional)");
    await userEvent.type(tag, "two words");
    expect(screen.getByText("Only checks with this tag is not in the expected form.")).toBeInTheDocument();
    const submit = screen.getByRole("button", { name: "Test the key with Windows Hello" });
    expect(submit).toBeDisabled();
    await userEvent.clear(tag);
    await userEvent.type(tag, "my-product");
    await userEvent.click(submit);
    expect(await screen.findByRole("heading", { name: "Acme Billing is connected and live" })).toBeInTheDocument();
    const input = { settings: { tag: "my-product" }, key: "", expires_at: null, attest_read_only: false, use_saved_key: true };
    expect(sent(fetch)).toEqual([
      { path: "/api/connections/eva/acme/connect", body: input },
      { path: "/api/connections/eva/acme/options", body: input },
      { path: "/api/connections/eva/acme/connect", body: { ...input, credential: SIGNED } },
    ]);
  });

  it("can still paste a key instead, with no tag, and then sends only that key", async () => {
    windowsHello();
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/eva/acme/guide": [[200, SAVED_GUIDE]],
      "POST /api/connections/eva/acme/connect": [NEEDS, [200, ACCEPTED]],
      "POST /api/connections/eva/acme/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await toKeyStep();
    await userEvent.click(screen.getByRole("radio", { name: "Paste a key" }));
    expect(screen.queryByText(/it is never shown here/)).toBeNull();
    await userEvent.type(screen.getByLabelText("Acme read key"), KEY);
    await userEvent.click(screen.getByRole("button", { name: "Test the key with Windows Hello" }));
    await screen.findByRole("heading", { name: "Acme Billing is connected and live" });
    expect(sent(fetch)[0]?.body).toEqual({ settings: {}, key: KEY, expires_at: null, attest_read_only: false });
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    noKeyOnThePage();
  });

  it("for Healthchecks says checks match by themselves, with the tag of its own folded away", async () => {
    const guide: ConnectGuide = { ...SAVED_GUIDE, connector: "healthchecks", display_name: "Healthchecks" };
    serve({ "GET /api/connections": [[200, PAGE]], "GET /api/connections/eva/healthchecks/guide": [[200, guide]] });
    render(<ConnectorsPanel canSign startWith={{ slug: "eva", connector: "healthchecks" }} />);
    expect(await screen.findByRole("heading", { name: "Make a read-only key at Healthchecks" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "I have the key" }));
    expect(screen.getByText(/Checks are matched to this project automatically/)).toBeInTheDocument();
    expect(screen.getByText("eva")).toBeInTheDocument();
    const fold = screen.getByText("Use a different tag").closest("details");
    expect(fold).not.toHaveAttribute("open");
    expect(fold).toContainElement(screen.getByLabelText("Only checks with this tag (optional)"));
  });

  it("says plainly when no key is saved on this server after all", async () => {
    windowsHello();
    serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/eva/acme/guide": [[200, SAVED_GUIDE]],
      "POST /api/connections/eva/acme/connect": [[409, { detail: "connect.no_saved_key" }]],
    });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await toKeyStep();
    await userEvent.click(screen.getByRole("button", { name: "Test the key with Windows Hello" }));
    expect(await screen.findByText(said("connect.no_saved_key"))).toBeInTheDocument();
  });
});

describe("a service that cannot prove a key read-only", () => {
  const UNPROVABLE: ConnectGuide = {
    ...GUIDE,
    write_proof: "unavailable",
    unverified_reason: "It checks a request's fields before its permissions.",
  };
  const UNVERIFIED: ConnectResult = {
    ...ACCEPTED,
    code: "connect.accepted_write_unverified",
    says: "The key can read; it could not be proven unable to change things.",
    probes: [READ_OK, { kind: "write", good: false, status: 400, says: "Write gave no clear answer (http 400)." }],
  };

  it("asks the owner's word before Windows Hello, then says the write could not be verified", async () => {
    windowsHello();
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/eva/acme/guide": [[200, UNPROVABLE]],
      "POST /api/connections/eva/acme/connect": [NEEDS, [200, UNVERIFIED]],
      "POST /api/connections/eva/acme/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await toKeyStep();
    expect(screen.getByText("Acme Billing gives no way to prove a key cannot change things.")).toBeInTheDocument();
    expect(screen.getByText("It checks a request's fields before its permissions.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Account name"), "acme-shop");
    await userEvent.type(screen.getByLabelText("Acme read key"), KEY);
    const submit = screen.getByRole("button", { name: "Test the key with Windows Hello" });
    expect(submit).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: /I created this key with only these read permissions/ }));
    await userEvent.click(submit);
    const found = await screen.findByRole("list", { name: "What the key test found" });
    expect(within(found).getByText("Read ✓: the key can read.")).toBeInTheDocument();
    expect(
      within(found).getByText("Write could not be verified by Acme Billing (It checks a request's fields before its permissions)."),
    ).toBeInTheDocument();
    expect(within(found).queryByText(/no clear answer/)).toBeNull();
    expect(sent(fetch)[0]?.body).toMatchObject({ attest_read_only: true });
    noKeyOnThePage();
  });

  it("marks the connection on the grid as not verifiable", async () => {
    const page: ConnectionsPage = {
      available: true,
      projects: [{ slug: "eva", name: "Eva", services: [{ ...LIVE, write_proof: "unavailable" }] }],
    };
    serve({ "GET /api/connections": [[200, page]] });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Acme Billing");
    expect(screen.getByText("Read-only confirmed by you (this service can't be tested)")).toBeInTheDocument();
  });
});

describe("probes plus the owner's word (Stripe)", () => {
  it("asks for the owner's word as well, sends it, and says what was proven and what was attested", async () => {
    windowsHello();
    const guide: ConnectGuide = { ...GUIDE, attest_required: true };
    const done: ConnectResult = {
      ...ACCEPTED,
      code: "connect.accepted_proven_and_attested",
      says: "The key can read, and it was refused on every change we could test.",
    };
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/eva/acme/guide": [[200, guide]],
      "POST /api/connections/eva/acme/connect": [NEEDS, [200, done]],
      "POST /api/connections/eva/acme/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign view="catalogue" />);
    await toKeyStep();
    await userEvent.type(screen.getByLabelText("Account name"), "acme-shop");
    await userEvent.type(screen.getByLabelText("Acme read key"), KEY);
    const submit = screen.getByRole("button", { name: "Test the key with Windows Hello" });
    expect(submit).toBeDisabled(); // not without the owner's word
    await userEvent.click(screen.getByLabelText(/no Write permission anywhere/));
    expect(submit).toBeEnabled();
    await userEvent.click(submit);
    expect(await screen.findByRole("heading", { name: "Acme Billing is connected and live" })).toBeInTheDocument();
    expect(screen.getByText("Write refused ✓: the key cannot change anything.")).toBeInTheDocument();
    expect(screen.getByText(/rest on your word: no Write permission anywhere/)).toBeInTheDocument();
    expect(sent(fetch)[0]?.body).toMatchObject({ attest_read_only: true });
    noKeyOnThePage();
  });
});

describe("a service with no key (uptime)", () => {
  const ADDRESSES = {
    name: "addresses",
    label: "Addresses to watch",
    kind: "list" as const,
    required: true,
    pattern: "^https://[a-z0-9.-]+(/[A-Za-z0-9._~/-]*)?$",
    public: true,
  };
  const WATCH_GUIDE: ConnectGuide = {
    connector: "uptime",
    display_name: "Uptime",
    steps: ["Type each public address of this project that should be up."],
    deep_link: null,
    required_read_permissions: [],
    settings: [ADDRESSES],
    key_label: null,
    key_format: "none",
    key_prefix: null,
    expiry: "none",
    default_days: null,
    write_proof: "none",
    unverified_reason: null,
    needs_key: false,
    key_refusals: [],
  };
  const WATCH_OFF: ConnectService = {
    ...NOT_CONNECTED,
    connector: "uptime",
    display_name: "Uptime",
    write_proof: "none",
    needs_key: false,
  };
  const WATCHING: ConnectService = {
    ...LIVE,
    connector: "uptime",
    display_name: "Uptime",
    key_expires_at: null,
    settings: { addresses: ["https://shop.example.com"] },
    last_probe_codes: ["probe.keyless", "probe.addresses_public"],
    write_proof: "none",
    needs_key: false,
  };
  const WATCH_PAGE: ConnectionsPage = { available: true, projects: [{ slug: "eva", name: "Eva", services: [WATCH_OFF] }] };
  const WATCHED: ConnectionsPage = { available: true, projects: [{ slug: "eva", name: "Eva", services: [WATCHING] }] };
  const KEYLESS_DONE: ConnectResult = {
    accepted: true,
    alarm: false,
    code: "connect.keyless",
    says: "Connected. This service needs no key: it only asks the addresses you gave whether they answer.",
    probes: [],
    key_expires_at: null,
    page: WATCHED,
  };

  it("skips the key: settings only, confirmed with Windows Hello, sent with an empty key", async () => {
    const credentials = windowsHello();
    const fetch = serve({
      "GET /api/connections": [[200, WATCH_PAGE]],
      "GET /api/connections/eva/uptime/guide": [[200, WATCH_GUIDE]],
      "POST /api/connections/eva/uptime/connect": [NEEDS, [200, KEYLESS_DONE]],
      "POST /api/connections/eva/uptime/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign />);
    await addService("Eva");
    expect(screen.getByText(/no key needed/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Connect Uptime on Eva" }));

    // The guide: what it watches, no vendor link, no permissions to tick, no key to make.
    expect(await screen.findByRole("heading", { name: "What Uptime watches" })).toBeInTheDocument();
    const steps = screen.getByRole("list", { name: "Steps" });
    expect(within(steps).getByText(/What it watches/)).toBeInTheDocument();
    expect(within(steps).getByText(/Settings$/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Open Uptime/ })).toBeNull();
    expect(screen.queryByRole("list", { name: "Permissions to tick" })).toBeNull();
    expect(screen.getByText("No key is needed.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Next" }));

    // Settings only: no key box, no end date; a plain http address is refused before anything is sent.
    expect(screen.getByRole("heading", { name: "Settings" })).toHaveFocus();
    expect(screen.queryByLabelText(/key/i)).toBeNull();
    expect(screen.queryByLabelText(/end date/)).toBeNull();
    const submit = screen.getByRole("button", { name: "Confirm with Windows Hello" });
    expect(submit).toBeDisabled();
    const box = screen.getByLabelText("Addresses to watch");
    await userEvent.type(box, "http://shop.example.com");
    expect(screen.getByText("Addresses to watch must start with https://")).toBeInTheDocument();
    expect(submit).toBeDisabled();
    await userEvent.clear(box);
    await userEvent.type(box, "https://shop.example.com, https://shop.example.com/sign-in");
    expect(submit).toBeEnabled();
    await userEvent.click(submit);

    // Connected: no probes to show, nothing in the vault.
    expect(await screen.findByRole("heading", { name: "Uptime is connected and live" })).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "What the key test found" })).toBeNull();
    expect(screen.getByText(/nothing was stored in the vault/)).toBeInTheDocument();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    const input = {
      settings: { addresses: ["https://shop.example.com", "https://shop.example.com/sign-in"] },
      key: "",
      expires_at: null,
      attest_read_only: false,
    };
    expect(sent(fetch)).toEqual([
      { path: "/api/connections/eva/uptime/connect", body: input },
      { path: "/api/connections/eva/uptime/options", body: input },
      { path: "/api/connections/eva/uptime/connect", body: { ...input, credential: SIGNED } },
    ]);
  });

  it("a private address the server refuses is said in its own words", async () => {
    windowsHello();
    serve({
      "GET /api/connections": [[200, WATCH_PAGE]],
      "GET /api/connections/eva/uptime/guide": [[200, WATCH_GUIDE]],
      "POST /api/connections/eva/uptime/connect": [
        [422, { detail: { code: "connect.bad_settings", why: "Addresses to watch: points inside a private network." } }],
      ],
    });
    render(<ConnectorsPanel canSign />);
    await addService("Eva");
    await userEvent.click(await screen.findByRole("button", { name: "Connect Uptime on Eva" }));
    await screen.findByRole("heading", { name: "What Uptime watches" });
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await userEvent.type(screen.getByLabelText("Addresses to watch"), "https://router.example.com");
    await userEvent.click(screen.getByRole("button", { name: "Confirm with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("points inside a private network");
  });

  it("a connected one offers no New key, and its removal says nothing about a key", async () => {
    serve({ "GET /api/connections": [[200, WATCHED]] });
    render(<ConnectorsPanel canSign />);
    await manage("Uptime on Eva");
    expect(screen.getByRole("menuitem", { name: "Disconnect Uptime on Eva" })).toBeEnabled();
    expect(screen.queryByRole("menuitem", { name: "New key for Uptime on Eva" })).toBeNull();
    await userEvent.click(screen.getByRole("menuitem", { name: "Remove Uptime on Eva" }));
    expect(screen.getByRole("group", { name: /Remove Uptime on Eva\?/ })).toHaveTextContent(
      "Remove Uptime on Eva? It stops watching for good; history is kept.",
    );
  });
});

describe("the small checks", () => {
  it("refuses a kind of key the service names, in its own words", () => {
    const secret = "sk" + "_live_" + "x".repeat(24); // made up, split so no scanner trips
    const guide: ConnectGuide = {
      ...GUIDE,
      key_refusals: [{ pattern: "^sk_[A-Za-z0-9_]{1,250}$", says: "this is a secret key: make a restricted one" }],
    };
    expect(keyProblem(secret, guide)).toBe("This is a secret key: make a restricted one.");
    expect(keyProblem(KEY, guide)).toBeNull();
  });

  it("a public setting must be an https address", () => {
    const watch = { name: "addresses", label: "Addresses", kind: "list" as const, required: true, pattern: null, public: true };
    expect(settingProblem(watch, "http://shop.example.com")).toBe("Addresses must start with https://");
    expect(settingProblem(watch, "https://shop.example.com")).toBeNull();
  });

  it("reads a manifest's pattern in the browser, Python's \\A and \\Z included", () => {
    expect(browserPattern("\\Apdl_[a-z]+\\Z")?.test("pdl_abc")).toBe(true);
    expect(browserPattern("(?P<x>a)")).toBeNull();
  });

  it("explains a key of the wrong shape without quoting it", () => {
    const why = keyProblem(WRONG_KEY, GUIDE);
    expect(why).toBe("This is not a Acme read key: it should start with zk_.");
    expect(keyProblem("zk_live has spaces", GUIDE)).toMatch(/spaces/);
    expect(keyProblem(KEY, GUIDE)).toBeNull();
  });

  it("checks settings: needed, form, https", () => {
    expect(settingProblem(ACCOUNT, "")).toBe("Account name is needed.");
    expect(settingProblem(ACCOUNT, "Not Valid!")).toBe("Account name is not in the expected form.");
    expect(settingProblem(REPOS, "")).toBeNull();
    expect(settingProblem({ ...ACCOUNT, kind: "url", pattern: null }, "http://x.test")).toMatch(/https/);
  });

  it("has plain words for every connect code the server sends", () => {
    const codes = [
      "done", "accepted", "not_available", "store_unavailable", "not_allowed", "rate_limited",
      "unknown_connector", "not_for_project", "no_vault", "bad_key", "bad_settings", "secret_in_settings",
      "bad_expiry", "already_connected", "not_connected", "needs_passkey", "passkey_failed", "key_refused",
      "write_went_through", "key_can_write", "read_refused", "read_failed", "write_unexpected",
      "accepted_write_unverified", "not_attested", "needs_attestation", "keyless", "no_key_to_replace",
      "accepted_proven_and_attested", "no_saved_key", "key_and_saved_key",
    ];
    for (const code of codes) expect(CONNECT_PROBLEM[`connect.${code}`]).toMatch(/\.$/);
    expect(connectProblem("connect.bad_key", "Ours, plainer.")).toBe("Ours, plainer.");
    expect(connectProblem("connect.rate_limited", "ignored")).toBe(CONNECT_PROBLEM["connect.rate_limited"]);
    expect(connectProblem("passkey.not_verified")).toBeNull();
  });
});

describe("a mailbox you sign in to with your own OAuth app (Gmail, ADR-045)", () => {
  // Made up at run time, split so no scanner reads them as a real client id or secret.
  const CLIENT_ID = "4".repeat(12) + "-" + "k".repeat(32) + ".apps.google" + "usercontent.com";
  const SECRET = "fake-client-" + "z".repeat(20);
  // The sender's own OAuth app (ADR-SEC-002 amendment c): made up, never the reader's.
  const SENDER_ID = "5".repeat(12) + "-" + "s".repeat(32) + ".apps.google" + "usercontent.com";
  const SENDER_SECRET = "fake-sender-secret-" + "q".repeat(16);
  const SCOPE = "https://www.googleapis.com/auth/gmail.readonly";
  const SIGN_IN = "https://accounts.google.com/o/oauth2/v2/auth?state=" + "s".repeat(43);
  const MAIL_GUIDE: ConnectGuide = {
    connector: "gmail",
    display_name: "Gmail",
    steps: ["Make an OAuth app in Google Cloud.", "Add the redirect address below."],
    deep_link: "https://console.cloud.google.com/apis/credentials",
    required_read_permissions: ["Gmail: read only (gmail.readonly)"],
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
    oauth: { provider: "google", scopes: [SCOPE], callback_path: "/api/oauth/callback" },
  };
  const MAIL_OFF: ConnectService = {
    ...NOT_CONNECTED,
    connector: "gmail",
    display_name: "Gmail",
    write_proof: "scopes",
    needs_key: false,
    mailbox: null,
  };
  const MAILBOX = {
    address: "support@example.com",
    read_today: 3,
    last_poll_at: "2026-12-06T08:55:00Z",
    last_poll_code: "email.read_ok",
    needs_reconnecting: false,
  };
  const MAIL_LIVE: ConnectService = { ...LIVE, ...MAIL_OFF, status: "live", key_expires_at: null, mailbox: MAILBOX };
  const page = (...services: ConnectService[]): ConnectionsPage => ({
    available: true,
    projects: [{ slug: "eva", name: "Eva", services }],
  });

  function browser() {
    const credentials = windowsHello();
    const clipboard = { writeText: vi.fn(() => Promise.resolve()) };
    vi.stubGlobal("navigator", { credentials, clipboard });
    vi.stubGlobal("location", { hostname: "localhost", port: "8765", origin: "http://localhost:8765" });
    return { credentials, clipboard };
  }

  it("shows a connected mailbox's address and counts only, and a stopped one in plain words", async () => {
    const reconnect = { ...MAIL_LIVE, status: "failing" as const, mailbox: { ...MAILBOX, needs_reconnecting: true } };
    const widened = { ...MAIL_LIVE, connector: "gmail2", status: "refused_now_writes" as const };
    serve({
      "GET /api/connections": [
        [200, { available: true, projects: [{ slug: "eva", name: "Eva", services: [MAIL_LIVE] }, { slug: "zed", name: "Zed", services: [reconnect, widened, MAIL_OFF] }] }],
      ],
    });
    render(<ConnectorsPanel canSign />);
    const eva = await screen.findByRole("region", { name: "Eva" });
    // The card: the mailbox's address and how it stands.
    expect(within(eva).getByRole("button", { name: "Gmail" }).closest("li")).toHaveTextContent("support@example.com");
    const zed = screen.getByRole("region", { name: "Zed" });
    const [first, second] = within(zed).getAllByRole("button", { name: "Gmail" });
    expect(first?.closest("li")).toHaveTextContent("Problem: needs reconnecting");
    expect(second?.closest("li")).toHaveTextContent("Stopped: key can now write");
    await openCard("Eva", "Gmail");
    expect(screen.getByText("support@example.com")).toBeInTheDocument();
    expect(screen.getByText("3 emails read today")).toBeInTheDocument();
    expect(screen.getByText(/Checked/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Manage Gmail on Eva" }));
    expect(screen.queryByRole("menuitem", { name: /New key/ })).toBeNull();
    await backToGrid();
    // The stopped ones reconnect from their Manage menus; the one not added yet is offered under "Add a service".
    await openCard("Zed", "Gmail", 0);
    expect(screen.getByText(/Needs reconnecting: Google no longer accepts its access/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Manage Gmail on Zed" }));
    expect(screen.getByRole("menuitem", { name: "Connect Gmail on Zed" })).toBeEnabled();
    await backToGrid();
    await openCard("Zed", "Gmail", 1);
    expect(screen.getByText(/became wider than read-only/)).toBeInTheDocument();
    await backToGrid();
    await addService("Zed");
    expect(screen.getByText(/Sign in with your own Google OAuth app/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Connect Gmail on Zed" })).toBeEnabled();
  });

  it("counts today's emails by class only: severe and high priority first, never an email's words", async () => {
    const flagged = { ...MAIL_LIVE, mailbox: { ...MAILBOX, classes: { L0: 2, L1: 0, L2: 1, L3: 2, L4: 1 } } };
    const calm = {
      ...MAIL_LIVE,
      connector: "gmail2",
      mailbox: { ...MAILBOX, address: "help@example.com", classes: { L0: 1, L1: 0, L2: 3, L3: 0, L4: 0 } },
    };
    const high = {
      ...MAIL_LIVE,
      connector: "gmail3",
      mailbox: { ...MAILBOX, address: "sales@example.com", classes: { L0: 0, L1: 0, L2: 0, L3: 1, L4: 0 } },
    };
    serve({ "GET /api/connections": [[200, page(flagged, calm, high)]] });
    render(<ConnectorsPanel canSign />);
    const inbox = async (nth: number) => {
      await openCard("Eva", "Gmail", nth);
      const counts = screen.getByLabelText("Inbox today by class");
      await backToGrid();
      return counts;
    };
    const first = await inbox(0);
    const second = await inbox(1);
    const third = await inbox(2);
    expect(first).toHaveTextContent("1 severe");
    expect(first).toHaveTextContent("2 high priority");
    expect(first).toHaveTextContent("3 other");
    expect(second).toHaveTextContent("Nothing escalated today (4 sorted)");
    expect(second).not.toHaveTextContent("severe");
    expect(third).toHaveTextContent("1 high priority");
    expect(third).toHaveTextContent("0 other");
    expect(third).not.toHaveTextContent("severe");
  });

  it("says a mailbox waiting for its first check, one email, and a failing one without a reason", async () => {
    const first = { ...MAIL_LIVE, mailbox: { ...MAILBOX, read_today: 1, last_poll_at: null } };
    const failing = { ...MAIL_LIVE, connector: "gmail2", status: "failing" as const };
    const gone = { ...MAIL_LIVE, connector: "gmail3", status: "disconnected" as const };
    serve({ "GET /api/connections": [[200, page(first, failing, gone)]] });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Gmail", 0);
    expect(screen.getByText("1 email read today")).toBeInTheDocument();
    expect(screen.getByText("Waiting for its first check")).toBeInTheDocument();
    await backToGrid();
    await openCard("Eva", "Gmail", 1);
    expect(screen.getByText(/Its last reads failed\. Connect it again/)).toBeInTheDocument();
    await backToGrid();
    await openCard("Eva", "Gmail", 2);
    expect(screen.getByText(/cancelled at Google where it answered/)).toBeInTheDocument();
  });

  it("guides the OAuth app, signs the client with Windows Hello, then sends the browser to Google", async () => {
    const { credentials, clipboard } = browser();
    const navigate = vi.fn();
    const fetch = serve({
      "GET /api/connections": [[200, page(MAIL_OFF)]],
      "GET /api/connections/eva/gmail/guide": [[200, MAIL_GUIDE]],
      "POST /api/connections/eva/gmail/oauth/start": [NEEDS, [200, { url: SIGN_IN }]],
      "POST /api/connections/eva/gmail/oauth/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign navigate={navigate} />);
    await addService("Eva");
    await userEvent.click(await screen.findByRole("button", { name: "Connect Gmail on Eva" }));
    expect(await screen.findByRole("heading", { name: "Make your own OAuth app for Gmail" })).toBeInTheDocument();
    expect(screen.getByText("1. Make the OAuth app")).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Access to allow" })).toHaveTextContent(SCOPE);
    expect(screen.getByLabelText("Redirect URI")).toHaveTextContent("http://localhost:8765/api/oauth/callback");
    await userEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(clipboard.writeText).toHaveBeenCalledWith("http://localhost:8765/api/oauth/callback");
    await userEvent.click(screen.getByRole("button", { name: "I have the client ID" }));

    const go = screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" });
    await userEvent.type(screen.getByLabelText("Client ID"), "not-a-client-id");
    expect(screen.getByText(/should end \.apps\.googleusercontent\.com/)).toBeInTheDocument();
    expect(go).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Client ID"));
    await userEvent.type(screen.getByLabelText("Client ID"), CLIENT_ID);
    await userEvent.type(screen.getByLabelText("Client secret"), SECRET);
    await userEvent.click(go);

    expect(await screen.findByText(/Taking you to Google/)).toBeInTheDocument();
    expect(navigate).toHaveBeenCalledWith(SIGN_IN);
    expect(credentials.get).toHaveBeenCalledOnce();
    const posts = sent(fetch);
    expect(posts.map((p) => p.path)).toEqual([
      "/api/connections/eva/gmail/oauth/start",
      "/api/connections/eva/gmail/oauth/options",
      "/api/connections/eva/gmail/oauth/start",
    ]);
    expect(posts[2]?.body).toEqual({ client_id: CLIENT_ID, client_secret: SECRET, credential: SIGNED });
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it("a client the server refuses is said plainly and the secret must be pasted again", async () => {
    browser();
    serve({
      "GET /api/connections": [[200, page(MAIL_OFF)]],
      "GET /api/connections/eva/gmail/guide": [[200, MAIL_GUIDE]],
      "POST /api/connections/eva/gmail/oauth/start": [[422, { detail: "connect.oauth_bad_client" }]],
    });
    render(<ConnectorsPanel canSign navigate={vi.fn()} />);
    await addService("Eva");
    await userEvent.click(await screen.findByRole("button", { name: "Connect Gmail on Eva" }));
    await userEvent.click(await screen.findByRole("button", { name: "I have the client ID" }));
    await userEvent.type(screen.getByLabelText("Client ID"), CLIENT_ID);
    await userEvent.type(screen.getByLabelText("Client secret"), "short");
    expect(screen.getByText(/one line with no spaces/)).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("Client secret"));
    await userEvent.type(screen.getByLabelText("Client secret"), SECRET);
    await userEvent.click(screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(said("connect.oauth_bad_client"));
    expect(screen.getByLabelText("Client secret")).toHaveValue("");
    await userEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("heading", { name: "Make your own OAuth app for Gmail" })).toBeInTheDocument();
  });

  it("without a passkey it says to set one up before signing in", async () => {
    browser();
    serve({
      "GET /api/connections": [[200, page(MAIL_OFF)]],
      "GET /api/connections/eva/gmail/guide": [[200, MAIL_GUIDE]],
    });
    render(<ConnectWizard page={page(MAIL_OFF)} start={{ intent: "connect", slug: "eva", connector: "gmail" }} canSign={false} onPage={vi.fn()} onClose={vi.fn()} />);
    await userEvent.click(await screen.findByRole("button", { name: "I have the client ID" }));
    expect(screen.getByText(/connections are saved with Windows Hello/)).toBeInTheDocument();
  });

  it("back from Google, the page finishes the sign-in once and says it is connected", async () => {
    const fetch = serve({
      "POST /api/oauth/finish": [[200, { accepted: true, code: "connect.done", says: "Connected.", page: page(MAIL_LIVE) }]],
    });
    const onOpen = vi.fn();
    const back = { state: "s".repeat(43), code: "fake-code-1", error: null, reason: null };
    const { rerender } = render(<OAuthReturnNote back={back} onOpen={onOpen} />);
    expect(screen.getByRole("status")).toHaveTextContent("Checking the access you allowed");
    expect(await screen.findByText("Mailbox connected. Connected.")).toBeInTheDocument();
    rerender(<OAuthReturnNote back={back} onOpen={onOpen} />);
    await userEvent.click(screen.getByRole("button", { name: "Open Connectors" }));
    expect(onOpen).toHaveBeenCalledOnce();
    expect(sent(fetch)).toEqual([{ path: "/api/oauth/finish", body: back }]);
  });

  it("a refused grant or a stale sign-in is said in plain words", async () => {
    serve({
      "POST /api/oauth/finish": [
        [200, { accepted: false, code: "connect.oauth_scopes_extra", says: said("connect.oauth_scopes_extra"), page: page() }],
      ],
    });
    render(<OAuthReturnNote back={{ state: "s".repeat(43), code: "c", error: null, reason: null }} onOpen={vi.fn()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(`Not connected: ${said("connect.oauth_scopes_extra")}`);
  });

  it("a sign-in the server does not know is refused", async () => {
    serve({ "POST /api/oauth/finish": [[409, { detail: "connect.oauth_bad_state" }]] });
    const back = { state: "s".repeat(43), code: null, error: "access_denied", reason: null };
    render(<OAuthReturnNote back={back} onOpen={vi.fn()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(said("connect.oauth_bad_state"));
  });

  it("the small checks", () => {
    expect(readOAuthReturn("#oauth=state=abc&code=xyz")).toEqual({
      state: "abc",
      code: "xyz",
      error: null,
      reason: null,
    });
    expect(readOAuthReturn("#oauth=state=abc&error=unauthorized_client&reason=AADSTS9002331")).toEqual({
      state: "abc",
      code: null,
      error: "unauthorized_client",
      reason: "AADSTS9002331",
    });
    expect(readOAuthReturn("#oauth=error=access_denied")).toBeNull();
    expect(readOAuthReturn("#other")).toBeNull();
    expect(clientProblem("", "")).toBeNull();
    expect(clientProblem(CLIENT_ID, "has a space in it")).toMatch(/no spaces/);
    expect(canReconnect(MAIL_LIVE)).toBe(false);
    expect(canReconnect({ ...MAIL_LIVE, status: "failing" })).toBe(true);
    expect(canReconnect({ ...LIVE, status: "failing" })).toBe(false);
    expect(callbackAddress("http://localhost:8765", MAIL_GUIDE)).toBe("http://localhost:8765/api/oauth/callback");
    expect(callbackAddress("http://localhost:8765", GUIDE)).toBeNull();
    for (const code of ["oauth_started", "oauth_bad_client", "oauth_busy", "oauth_bad_state", "oauth_declined",
      "oauth_token_refused", "oauth_scopes_extra", "oauth_scopes_missing", "oauth_no_refresh_token", "oauth_read_failed"]) {
      expect(CONNECT_PROBLEM[`connect.${code}`]).toMatch(/\.$/);
    }
  });

  it("adds a sender with Windows Hello and the provider's sign-in, and disconnects it at once (ADR-SEC-002)", async () => {
    browser();
    const navigate = vi.fn();
    const withSender = { ...MAIL_LIVE, mailbox: { ...MAILBOX, sender: "live", sender_check_code: "email.sender_ok" } };
    const fetch = serve({
      "GET /api/connections": [[200, page(MAIL_LIVE)]],
      "POST /api/connections/eva/gmail/sender/start": [NEEDS, [200, { url: SIGN_IN }]],
      "POST /api/connections/eva/gmail/sender/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign navigate={navigate} />);
    await openCard("Eva", "Gmail");
    // The recipe is one short line; its steps open on request.
    expect(screen.getByText(/To send replies, add a second OAuth client of your own/)).toBeInTheDocument();
    const how = screen.getByText("How to add a sender");
    expect(how.closest("details")).not.toHaveAttribute("open");
    await userEvent.click(how);
    expect(how.closest("details")).toHaveAttribute("open");
    expect(screen.getByText(/add the scope gmail\.send/)).toBeInTheDocument();
    expect(screen.getByText(/Create a second OAuth client ID \(not the reader's\)/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Disconnect sender/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Add sender for Gmail on Eva" }));
    // The sender's own OAuth app (ADR-SEC-002 amendment c): nothing is sent until both look right.
    const confirm = screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" });
    expect(confirm).toBeDisabled();
    expect(screen.queryByLabelText("Sender app's directory")).toBeNull(); // Google has none
    await userEvent.type(screen.getByLabelText("Sender app's client ID"), SENDER_ID);
    await userEvent.type(screen.getByLabelText("Sender app's client secret"), SENDER_SECRET);
    await userEvent.click(confirm);
    await waitFor(() => {
      expect(navigate).toHaveBeenCalledWith(SIGN_IN);
    });
    expect(sent(fetch).map((s) => s.path)).toEqual([
      "/api/connections/eva/gmail/sender/start",
      "/api/connections/eva/gmail/sender/options",
      "/api/connections/eva/gmail/sender/start",
    ]);
    const app = { client_id: SENDER_ID, client_secret: SENDER_SECRET, shared: false };
    expect(sent(fetch)[1]?.body).toEqual(app);
    expect(sent(fetch)[2]?.body).toEqual({ ...app, credential: SIGNED });
    expect(document.body.innerHTML).not.toContain(SENDER_SECRET); // the box emptied once sent
    expect(screen.queryByRole("checkbox", { name: "Also reply from shared mailboxes" })).toBeNull(); // Gmail: none
    cleanup();
    const stopped = serve({
      "GET /api/connections": [[200, page(withSender)]],
      "POST /api/connections/eva/gmail/sender/disconnect": [
        [200, { code: "connect.done", says: "Done. Nothing can be sent from this mailbox now.", page: page(MAIL_LIVE) }],
      ],
    });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Gmail");
    expect(screen.getByText(/Sending is on/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Add sender/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Disconnect sender for Gmail on Eva" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Nothing can be sent from this mailbox now.");
    expect(screen.getByRole("button", { name: "Add sender for Gmail on Eva" })).toBeInTheDocument();
    expect(sent(stopped).map((s) => s.path)).toEqual(["/api/connections/eva/gmail/sender/disconnect"]);
  });

  it("says why a sender was refused and how a stopped sender stands", async () => {
    browser();
    const widened = { ...MAIL_LIVE, mailbox: { ...MAILBOX, sender: "refused_now_writes", sender_check_code: "email.sender_scopes_changed" } };
    serve({
      "GET /api/connections": [[200, page(widened)]],
      "POST /api/connections/eva/gmail/sender/start": [[409, { detail: "connect.sender_needs_reader" }]],
    });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Gmail");
    expect(screen.getByText(/wider than sending/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add sender for Gmail on Eva" }));
    await userEvent.type(screen.getByLabelText("Sender app's client ID"), SENDER_ID);
    await userEvent.type(screen.getByLabelText("Sender app's client secret"), SENDER_SECRET);
    await userEvent.click(screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(said("connect.sender_needs_reader"));
  });

  it("refuses the reader's own app for sending, and says an old sender must be added again (ADR-SEC-002 c)", async () => {
    browser();
    const fetch = serve({
      "GET /api/connections": [[200, page(MAIL_LIVE)]],
      "POST /api/connections/eva/gmail/sender/start": [[422, { detail: "connect.sender_same_app" }]],
    });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Gmail");
    await userEvent.click(screen.getByRole("button", { name: "Add sender for Gmail on Eva" }));
    await userEvent.type(screen.getByLabelText("Sender app's client ID"), "not-a-client-id");
    expect(screen.getByText(/should end \.apps\.googleusercontent\.com/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Sender app's client ID"));
    await userEvent.type(screen.getByLabelText("Sender app's client ID"), CLIENT_ID); // the reader's own
    await userEvent.type(screen.getByLabelText("Sender app's client secret"), SENDER_SECRET);
    await userEvent.click(screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Use a separate app for sending: one app for reading and sending breaks both. See the set-up guide.",
    );
    expect(sent(fetch).map((s) => s.path)).toEqual(["/api/connections/eva/gmail/sender/start"]);
    cleanup();
    serve({ "GET /api/connections": [[200, page(MAIL_LIVE)]] });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Gmail");
    await userEvent.click(screen.getByRole("button", { name: "Add sender for Gmail on Eva" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText("Sender app's client ID")).toBeNull();
    expect(screen.getByRole("button", { name: "Add sender for Gmail on Eva" })).toBeInTheDocument();
    cleanup();
    const old = { ...MAIL_LIVE, mailbox: { ...MAILBOX, sender: "failing", sender_check_code: "email.sender_needs_own_app" } };
    serve({ "GET /api/connections": [[200, page(old)]] });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Gmail");
    expect(screen.getByText(/added with the reader's own app, which breaks both/)).toBeInTheDocument();
  });
});

describe("an Outlook mailbox you sign in to with your own Entra app (ADR-045 E2)", () => {
  // Made up at run time: GUID-shaped but all repeated digits, never a real app or directory.
  const CLIENT_ID = "0000aaaa-11bb-4cc2-8dd3-" + "e".repeat(6) + "4".repeat(6);
  const SENDER_GUID = "0000bbbb-22cc-4dd3-8ee4-" + "f".repeat(6) + "5".repeat(6); // the sender's own app
  const DIRECTORY = "00000000-1111-4111-8111-" + "1".repeat(12);
  const SECRET = "fake~entra." + "s".repeat(30);
  const SCOPES = ["https://graph.microsoft.com/Mail.Read", "https://graph.microsoft.com/User.Read", "offline_access"];
  const SIGN_IN = `https://login.microsoftonline.com/${DIRECTORY}/oauth2/v2.0/authorize?state=` + "s".repeat(43);
  const OUTLOOK_GUIDE: ConnectGuide = {
    connector: "outlook",
    display_name: "Outlook",
    steps: ["Register an app in Microsoft Entra.", "Add the redirect address below."],
    deep_link: "https://entra.microsoft.com/",
    required_read_permissions: ["Graph, delegated: Mail.Read (read your mail)"],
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
    oauth: { provider: "microsoft", scopes: SCOPES, callback_path: "/api/oauth/callback" },
  };
  const OUTLOOK_OFF: ConnectService = {
    ...NOT_CONNECTED,
    connector: "outlook",
    display_name: "Outlook",
    write_proof: "scopes",
    needs_key: false,
    mailbox: null,
    provider: "microsoft",
  };
  const page = (...services: ConnectService[]): ConnectionsPage => ({
    available: true,
    projects: [{ slug: "eva", name: "Eva", services }],
  });

  it("names Microsoft on the card, and says its access cannot be cancelled by the app", async () => {
    const reconnect = {
      ...OUTLOOK_OFF,
      status: "failing" as const,
      mailbox: { address: "support@example.com", read_today: 0, last_poll_at: null, last_poll_code: null, needs_reconnecting: true },
    };
    const gone = { ...OUTLOOK_OFF, connector: "outlook2", status: "disconnected" as const };
    serve({ "GET /api/connections": [[200, page(reconnect, gone, { ...OUTLOOK_OFF, connector: "outlook3" })]] });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Outlook", 0);
    expect(screen.getByText(/Needs reconnecting: Microsoft no longer accepts its access/)).toBeInTheDocument();
    await backToGrid();
    await openCard("Eva", "Outlook", 1);
    expect(screen.getByText(/Microsoft lets no app cancel its own access/)).toBeInTheDocument();
    await backToGrid();
    await addService("Eva");
    expect(screen.getByText(/Sign in with your own Microsoft OAuth app/)).toBeInTheDocument();
  });

  it("asks for the directory too, checks it, and sends it with the client to be signed", async () => {
    const credentials = windowsHello();
    vi.stubGlobal("navigator", { credentials, clipboard: { writeText: vi.fn(() => Promise.resolve()) } });
    vi.stubGlobal("location", { hostname: "localhost", port: "8765", origin: "http://localhost:8765" });
    const navigate = vi.fn();
    const fetch = serve({
      "GET /api/connections": [[200, page(OUTLOOK_OFF)]],
      "GET /api/connections/eva/outlook/guide": [[200, OUTLOOK_GUIDE]],
      "POST /api/connections/eva/outlook/oauth/start": [NEEDS, [200, { url: SIGN_IN }]],
      "POST /api/connections/eva/outlook/oauth/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign navigate={navigate} />);
    await addService("Eva");
    await userEvent.click(await screen.findByRole("button", { name: "Connect Outlook on Eva" }));
    expect(await screen.findByRole("heading", { name: "Make your own OAuth app for Outlook" })).toBeInTheDocument();
    expect(screen.getByText(/we check Microsoft gave/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "I have the client ID" }));
    expect(screen.getByLabelText("Client ID")).toHaveAttribute("placeholder", "00000000-0000-0000-0000-000000000000");
    expect(screen.getByLabelText("Directory")).toHaveValue("common");

    const go = screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" });
    await userEvent.type(screen.getByLabelText("Client ID"), "1234-abc.apps.googleusercontent.com");
    expect(screen.getByText(/Application \(client\) ID, a GUID/)).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("Client ID"));
    await userEvent.type(screen.getByLabelText("Client ID"), CLIENT_ID);
    await userEvent.type(screen.getByLabelText("Client secret"), SECRET);
    await userEvent.clear(screen.getByLabelText("Directory"));
    await userEvent.type(screen.getByLabelText("Directory"), "evil.example.com/x");
    expect(screen.getByText(/The directory is common, organizations, consumers/)).toBeInTheDocument();
    expect(go).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Directory"));
    await userEvent.type(screen.getByLabelText("Directory"), ` ${DIRECTORY.toUpperCase()} `);
    // Shared mailboxes (ADR-SEC-020): off unless the owner ticks it; the choice goes with the signed client.
    const shared = screen.getByRole("checkbox", { name: "Also read shared mailboxes" });
    expect(shared).not.toBeChecked();
    await userEvent.click(shared);
    await userEvent.click(go);

    expect(await screen.findByText(/Taking you to Microsoft/)).toBeInTheDocument();
    expect(navigate).toHaveBeenCalledWith(SIGN_IN);
    const posts = sent(fetch);
    expect(posts[2]?.body).toEqual({
      client_id: CLIENT_ID,
      client_secret: SECRET,
      tenant: DIRECTORY,
      shared: true,
      credential: SIGNED,
    });
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it("offers 'Also reply from shared mailboxes' only beside a reader of shared mailboxes, signed with the sender", async () => {
    const credentials = windowsHello();
    vi.stubGlobal("navigator", { credentials, clipboard: { writeText: vi.fn(() => Promise.resolve()) } });
    vi.stubGlobal("location", { hostname: "localhost", port: "8765", origin: "http://localhost:8765" });
    const navigate = vi.fn();
    const box = { address: "team@example.com", read_today: 1, last_poll_at: null, last_poll_code: null, needs_reconnecting: false };
    const plain = { ...OUTLOOK_OFF, status: "live" as const, mailbox: box };
    serve({ "GET /api/connections": [[200, page(plain)]] });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Outlook");
    expect(screen.getByRole("button", { name: "Add sender for Outlook on Eva" })).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "Also reply from shared mailboxes" })).toBeNull();
    cleanup();
    const reads = { ...plain, mailbox: { ...box, shared_read: true } };
    const fetch = serve({
      "GET /api/connections": [[200, page(reads)]],
      "POST /api/connections/eva/outlook/sender/start": [NEEDS, [200, { url: SIGN_IN }]],
      "POST /api/connections/eva/outlook/sender/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign navigate={navigate} />);
    await openCard("Eva", "Outlook");
    await userEvent.click(screen.getByRole("button", { name: "Add sender for Outlook on Eva" }));
    const tick = screen.getByRole("checkbox", { name: "Also reply from shared mailboxes" });
    expect(tick).not.toBeChecked();
    expect(screen.getByText(/Mail\.Send\.Shared permission and the signed-in person has Send As/)).toBeInTheDocument();
    await userEvent.click(tick);
    // The sender's own Entra app (ADR-SEC-002 amendment c); its directory left empty: the reader's.
    expect(screen.getByLabelText("Sender app's directory")).toHaveAttribute("placeholder", "Same as the reader's");
    await userEvent.type(screen.getByLabelText("Sender app's client ID"), SENDER_GUID);
    await userEvent.type(screen.getByLabelText("Sender app's client secret"), SECRET);
    await userEvent.click(screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" }));
    await waitFor(() => {
      expect(navigate).toHaveBeenCalledWith(SIGN_IN);
    });
    const app = { client_id: SENDER_GUID, client_secret: SECRET, shared: true };
    expect(sent(fetch)[1]?.body).toEqual(app);
    expect(sent(fetch)[2]?.body).toEqual({ ...app, credential: SIGNED });
    cleanup();
    const typed = serve({
      "GET /api/connections": [[200, page(plain)]],
      "POST /api/connections/eva/outlook/sender/start": [NEEDS, [200, { url: SIGN_IN }]],
      "POST /api/connections/eva/outlook/sender/options": [OPTIONS],
    });
    render(<ConnectorsPanel canSign navigate={navigate} />);
    await openCard("Eva", "Outlook");
    await userEvent.click(screen.getByRole("button", { name: "Add sender for Outlook on Eva" }));
    await userEvent.click(screen.getByText("How to add a sender"));
    expect(screen.getByText(/register a second app \(not the reader's\)/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Sender app's client ID"), SENDER_GUID);
    await userEvent.type(screen.getByLabelText("Sender app's directory"), "not a directory");
    expect(screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Sender app's directory"));
    await userEvent.type(screen.getByLabelText("Sender app's directory"), DIRECTORY);
    await userEvent.type(screen.getByLabelText("Sender app's client secret"), SECRET);
    await userEvent.click(screen.getByRole("button", { name: "Confirm with Windows Hello and sign in" }));
    await waitFor(() => {
      expect(sent(typed)).toHaveLength(3);
    });
    expect(sent(typed)[2]?.body).toEqual({
      client_id: SENDER_GUID, client_secret: SECRET, tenant: DIRECTORY, shared: false, credential: SIGNED,
    });
    cleanup();
    const replying = { ...reads, mailbox: { ...reads.mailbox, sender: "live", sender_check_code: "email.sender_ok", sender_shared: true } };
    serve({ "GET /api/connections": [[200, page(replying)]] });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Outlook");
    expect(await screen.findByText(/Replies to emails of the shared mailboxes go from that same shared mailbox/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "Also reply from shared mailboxes" })).toBeNull();
    cleanup();
    serve({ "GET /api/connections": [[200, page({ ...replying, mailbox: { ...replying.mailbox, sender_shared: false } })]] });
    render(<ConnectorsPanel canSign />);
    await openCard("Eva", "Outlook");
    expect(await screen.findByText(/are not sent from here/)).toBeInTheDocument();
  });

  it("the small checks", () => {
    expect(clientProblem(CLIENT_ID, SECRET, "microsoft")).toBeNull();
    expect(clientProblem(CLIENT_ID, "has a space in it", "microsoft")).toMatch(/Microsoft Entra/);
    expect(clientProblem(CLIENT_ID.toUpperCase(), SECRET, "microsoft")).toMatch(/GUID/);
    expect(directoryProblem("")).toBeNull();
    expect(directoryProblem("Organizations")).toBeNull();
    expect(directoryProblem("contoso.onmicrosoft.com")).toBeNull();
    expect(directoryProblem(DIRECTORY)).toBeNull();
    expect(directoryProblem("../common")).toMatch(/Directory \(tenant\) ID/);
    expect(providerWords(null).name).toBe("Google");
    expect(providerWords("microsoft").name).toBe("Microsoft");
    expect(providerWords("other").name).toBe("Google");
  });

  it("tells where to remove a Microsoft app's access after a disconnect, and nothing for Google", () => {
    const words = removeAtProvider({ provider: "microsoft" });
    expect(words).toContain("https://myapplications.microsoft.com/");
    expect(words).toContain("https://account.live.com/consent/Manage");
    expect(removeAtProvider({ provider: "google" })).toBe("");
    expect(removeAtProvider({})).toBe("");
  });
});
