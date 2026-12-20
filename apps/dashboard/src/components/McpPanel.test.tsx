import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { McpPage, McpServer, McpTest, RegistryPage } from "../api";
import sample from "../contract/sample.json";
import { CustomizeView } from "./CustomizeView";
import { McpPanel } from "./McpPanel";

const registry = { ...(sample.registry as RegistryPage), switches: true };
const AT = "2026-10-28T12:00:00Z";
const KEY = { switches: true, vault: true, saved: false, saved_at: null };

const server: McpServer = {
  name: "web",
  url: "https://mcp.example.com/mcp",
  status: "requested",
  added_at: AT,
  test: null,
  approval: null,
  key_saved_at: null,
};
const added: McpPage = { available: true, servers: [server] };
const found: McpTest = {
  at: AT,
  outcome: "mcp.listed",
  server_name: "Example",
  tools: [{ name: "search", description: "<img src=x onerror=alert(1)> Search the web." }],
  skipped: 1,
  fingerprint: "c".repeat(64),
};

const listed: McpPage = { available: true, servers: [{ ...server, test: found }] };

function json(body: unknown, status = 200): Promise<Response> {
  return Promise.resolve(new Response(JSON.stringify(body), { status }));
}

// The Customize page's own reads, plus the MCP routes answered from `answers` (by "METHOD path").
function serve(answers: Record<string, () => Promise<Response>>) {
  const fetchMock = vi.fn((path: string, init?: RequestInit) => {
    const asked = `${init?.method ?? "GET"} ${path}`;
    const answer = answers[asked];
    if (answer) return answer();
    if (path === "/api/passkey") return json({ enrolled: true, enrolment_open: false });
    if (["/api/claude-key", "/api/server-token", "/api/model-key"].includes(path)) return json(KEY);
    return json({ detail: "not.found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function panel(page: McpPage, canSign = true) {
  return (
    <McpPanel
      page={page}
      busy={false}
      canSign={canSign}
      onAdd={vi.fn()}
      onTest={vi.fn()}
      onRemove={vi.fn()}
      onSaveKey={vi.fn()}
      onApprove={vi.fn()}
      onSwitchOff={vi.fn()}
    />
  );
}

const SIGNED = { id: "cred", response: { signature: "sig" } };

// A pretend Windows Hello at localhost that signs with a fixed answer.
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

function posts(fetchMock: ReturnType<typeof serve>) {
  return (fetchMock.mock.calls as unknown as [string, RequestInit | undefined][])
    .filter(([, init]) => init?.method === "POST")
    .map(([path, init]) => ({ path, body: JSON.parse(init?.body as string) as Record<string, unknown> }));
}

// Answers one route several times in turn (the first, then the next ...).
function inTurn(...answers: [number, unknown][]): () => Promise<Response> {
  let next = 0;
  return () => {
    const [status, body] = answers[Math.min(next, answers.length - 1)] ?? [500, {}];
    next += 1;
    return json(body, status);
  };
}

const TWO: McpTest = {
  ...found,
  skipped: 0,
  tools: [
    { name: "search", description: "Search the web." },
    { name: "send", description: "Send an email." },
  ],
};
const twoListed: McpPage = { available: true, servers: [{ ...server, test: TWO }] };
const approved: McpPage = {
  available: true,
  servers: [
    {
      ...server,
      test: TWO,
      status: "approved",
      approval: { at: AT, fingerprint: "c".repeat(64), read_only: ["search"] },
    },
  ],
};

function view() {
  return <CustomizeView page={registry} projectName={(id) => id} onChange={vi.fn()} />;
}

async function openTab() {
  await userEvent.click(await screen.findByRole("tab", { name: /MCP/ }));
}

// Opens a server's card: its own page (an article named by its heading) replaces the cards.
async function openServer(name = "web") {
  await userEvent.click(await screen.findByRole("button", { name }));
  return screen.findByRole("article", { name });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the MCP tab", () => {
  it("is there only when switches are on (the database)", () => {
    serve({});
    render(<CustomizeView page={{ ...registry, switches: false }} projectName={(id) => id} onChange={vi.fn()} />);
    expect(screen.queryByRole("tab", { name: /MCP/ })).not.toBeInTheDocument();
  });

  it("adds a server as a request and says nothing can use it", async () => {
    const fetchMock = serve({
      "GET /api/mcp": () => json({ available: true, servers: [] }),
      "POST /api/mcp": () => json(added),
    });
    render(view());
    await openTab();
    expect(screen.getByText("No custom MCP servers added.")).toBeInTheDocument();
    const add = screen.getByRole("button", { name: "Add" });
    expect(add).toBeDisabled();
    await userEvent.type(screen.getByRole("textbox", { name: "Name" }), "web");
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "https://mcp.example.com/mcp");
    await userEvent.click(add);
    const cards = await screen.findByRole("list", { name: "Custom MCP servers" });
    expect(cards).toHaveTextContent("webRequested · not usable");
    const card = await openServer();
    expect(card).toHaveTextContent("Requested · not usable");
    expect(card).toHaveTextContent("Not tested yet");
    await userEvent.click(within(card).getByRole("button", { name: "All MCP servers" }));
    expect(await screen.findByRole("list", { name: "Custom MCP servers" })).toBeInTheDocument();
    const sent = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(sent?.[1]?.body as string)).toEqual({ name: "web", url: "https://mcp.example.com/mcp" });
  });

  it("won't send an odd name or a plain http address", async () => {
    serve({ "GET /api/mcp": () => json({ available: true, servers: [] }) });
    render(view());
    await openTab();
    await userEvent.type(screen.getByRole("textbox", { name: "Name" }), "Web Search");
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "http://mcp.example.com/");
    expect(screen.getByRole("button", { name: "Add" })).toBeDisabled();
    expect(screen.getByText(/Use lowercase letters/)).toBeInTheDocument();
    expect(screen.getByText("The address must start with https://")).toBeInTheDocument();
  });

  it("explains a refusal in plain words", async () => {
    serve({
      "GET /api/mcp": () => json({ available: true, servers: [] }),
      "POST /api/mcp": () =>
        json({ detail: { code: "mcp.bad_address", why: "only the default https port is allowed" } }, 422),
    });
    render(view());
    await openTab();
    await userEvent.type(screen.getByRole("textbox", { name: "Name" }), "web");
    await userEvent.type(screen.getByRole("textbox", { name: "Address" }), "https://mcp.example.com:8443/");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That address can't be used: only the default https port is allowed.",
    );
  });

  it("tests a server and shows its tools as the server's own, unchecked words", async () => {
    serve({ "GET /api/mcp": () => json(added), "POST /api/mcp/web/test": () => json(listed) });
    render(view());
    await openTab();
    await openServer();
    await userEvent.click(await screen.findByRole("button", { name: "Test" }));
    const card = await screen.findByRole("article", { name: "web" });
    expect(card).toHaveTextContent('1 tool from "Example" (1 tool left out: unusable names)');
    await userEvent.click(within(card).getByText(/1 tool from/));
    expect(within(card).getByText(/in its own words\. Not checked\./)).toBeInTheDocument();
    expect(within(card).getByText(/<img src=x onerror=alert\(1\)> Search the web\./)).toBeInTheDocument();
    expect(card.querySelector("img")).toBeNull(); // shown as text, never as markup
  });

  it("says why a test found nothing", async () => {
    const failed: McpPage = {
      available: true,
      servers: [{ ...server, test: { ...found, outcome: "mcp.needs_key", tools: null } }],
    };
    render(panel(failed));
    expect(await openServer()).toHaveTextContent(/It wants a key/);
  });

  it("removes a server", async () => {
    serve({
      "GET /api/mcp": () => json(added),
      "POST /api/mcp/web/remove": () => json({ available: true, servers: [] }),
    });
    render(view());
    await openTab();
    await openServer();
    await userEvent.click(await screen.findByRole("button", { name: "Remove web" }));
    expect(await screen.findByText("No custom MCP servers added.")).toBeInTheDocument();
  });
});

describe("the MCP tab, slice 2: keys, approval, switching off", () => {
  it("saves a key with Windows Hello, never keeps it on the page, and only says when it was saved", async () => {
    const credentials = windowsHello();
    const KEY_TEXT = "mcp-key-" + "q".repeat(32);
    const fetchMock = serve({
      "GET /api/mcp": () => json(added),
      "POST /api/mcp/web/key": inTurn([409, { detail: "mcp.needs_passkey" }], [200, {
        available: true,
        servers: [{ ...server, key_saved_at: AT }],
      }]),
      "POST /api/mcp/web/key/options": () => json({ options: { challenge: "c" } }),
    });
    render(view());
    await openTab();
    const card = await openServer();
    expect(card).toHaveTextContent("No key saved");
    await userEvent.click(within(card).getByRole("button", { name: "Add a key" }));
    const input = within(card).getByLabelText("Key for web");
    await userEvent.type(input, KEY_TEXT);
    await userEvent.click(within(card).getByRole("button", { name: "Save key" }));
    expect(await within(card).findByText(/Key saved .*locked in the vault/)).toBeInTheDocument();
    expect(input).not.toBeInTheDocument(); // the field closed: the key is never kept on the page
    expect(within(card).getByRole("button", { name: "Replace key" })).toBeInTheDocument();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(posts(fetchMock)).toEqual([
      { path: "/api/mcp/web/key", body: { key: KEY_TEXT } },
      { path: "/api/mcp/web/key/options", body: { key: KEY_TEXT } },
      { path: "/api/mcp/web/key", body: { key: KEY_TEXT, credential: SIGNED } },
    ]);
    expect(document.body.textContent).not.toContain(KEY_TEXT);
  });

  it("won't send something that is not a key", async () => {
    render(panel(added));
    const card = await openServer();
    await userEvent.click(within(card).getByRole("button", { name: "Add a key" }));
    expect(within(card).getByRole("button", { name: "Save key" })).toBeDisabled();
    await userEvent.type(within(card).getByLabelText("Key for web"), "short");
    expect(within(card).getByRole("button", { name: "Save key" })).toBeDisabled();
  });

  it("every tool starts as acting; the ticked ones go as only reading with the list that was shown", async () => {
    windowsHello();
    const fetchMock = serve({
      "GET /api/mcp": () => json(twoListed),
      "POST /api/mcp/web/approve": inTurn([409, { detail: "mcp.needs_passkey" }], [200, approved]),
      "POST /api/mcp/web/approve/options": () => json({ options: { challenge: "c" } }),
    });
    render(view());
    await openTab();
    const card = await openServer();
    await userEvent.click(within(card).getByRole("button", { name: "Review and approve…" }));
    const boxes = within(card).getAllByRole("checkbox");
    expect(boxes.map((b) => (b as HTMLInputElement).checked)).toEqual([false, false]);
    expect(within(card).getAllByText("acts")).toHaveLength(2);
    await userEvent.click(boxes[0] as HTMLElement); // "search" only reads
    await userEvent.click(within(card).getByRole("button", { name: "Approve with Windows Hello" }));
    expect(await within(card).findByText("Approved · given to no agent yet")).toBeInTheDocument();
    expect(card).toHaveTextContent("1 tool only read, the rest act.");
    const body = { fingerprint: "c".repeat(64), read_only: ["search"] };
    expect(posts(fetchMock)).toEqual([
      { path: "/api/mcp/web/approve", body },
      { path: "/api/mcp/web/approve/options", body },
      { path: "/api/mcp/web/approve", body: { ...body, credential: SIGNED } },
    ]);
  });

  it("cancel closes the review without sending anything", async () => {
    const fetchMock = serve({ "GET /api/mcp": () => json(twoListed) });
    render(view());
    await openTab();
    const card = await openServer();
    await userEvent.click(within(card).getByRole("button", { name: "Review and approve…" }));
    await userEvent.click(within(card).getByRole("button", { name: "Cancel" }));
    expect(within(card).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(posts(fetchMock)).toEqual([]);
  });

  it("a list that changed meanwhile is explained, not approved", async () => {
    windowsHello();
    serve({
      "GET /api/mcp": () => json(twoListed),
      "POST /api/mcp/web/approve": () => json({ detail: "mcp.list_changed" }, 409),
    });
    render(view());
    await openTab();
    const card = await openServer();
    await userEvent.click(within(card).getByRole("button", { name: "Review and approve…" }));
    await userEvent.click(within(card).getByRole("button", { name: "Approve with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Its tools changed since this page showed them/);
  });

  it("an approved server shows which tools only read, and switches off with no Windows Hello", async () => {
    const credentials = windowsHello();
    serve({
      "GET /api/mcp": () => json(approved),
      "POST /api/mcp/web/off": () => json(twoListed),
    });
    render(view());
    await openTab();
    const card = await openServer();
    expect(within(card).queryByRole("button", { name: "Review and approve…" })).not.toBeInTheDocument();
    await userEvent.click(within(card).getByRole("button", { name: "Switch off web" }));
    expect(await within(card).findByText("Requested · not usable")).toBeInTheDocument();
    expect(credentials.get).not.toHaveBeenCalled();
  });

  it("a server whose tools changed says so and can be looked at again", async () => {
    const changed: McpPage = {
      available: true,
      servers: [{ ...(approved.servers[0] as McpServer), status: "changed", test: { ...TWO, fingerprint: "d".repeat(64) } }],
    };
    render(panel(changed));
    expect(screen.getByRole("list", { name: "Custom MCP servers" })).toHaveTextContent("Off: its tools changed");
    const card = await openServer();
    expect(card).toHaveTextContent("Off: its tools changed");
    expect(card).toHaveTextContent(/Its tools changed since you approved them, so it was switched off/);
    expect(within(card).getByRole("button", { name: "Review and approve…" })).toBeInTheDocument();
  });

  it("without a passkey, keys and approval point to setting one up", async () => {
    render(panel(twoListed, false));
    const card = await openServer();
    expect(within(card).queryByRole("button", { name: "Save key" })).not.toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "Review and approve…" })).not.toBeInTheDocument();
    expect(within(card).getAllByText(/Set up your passkey first/)).toHaveLength(2);
  });

  it("switches an approved server off from its card", async () => {
    const onSwitchOff = vi.fn();
    render(
      <McpPanel
        page={approved}
        busy={false}
        canSign
        onAdd={vi.fn()}
        onTest={vi.fn()}
        onRemove={vi.fn()}
        onSaveKey={vi.fn()}
        onApprove={vi.fn()}
        onSwitchOff={onSwitchOff}
      />,
    );
    expect(screen.getByRole("list", { name: "Custom MCP servers" })).toHaveTextContent("Approved · given to no agent yet");
    await userEvent.click(screen.getByRole("button", { name: "Switch off web" }));
    expect(onSwitchOff).toHaveBeenCalledWith("web");
  });

  it("refuses an approval that does not match its status", async () => {
    const { McpServer: schema } = await import("../api");
    expect(schema.safeParse({ ...server, status: "approved", approval: null }).success).toBe(false);
    expect(
      schema.safeParse({ ...server, approval: { at: AT, fingerprint: "c".repeat(64), read_only: [] } }).success,
    ).toBe(false);
  });
});
