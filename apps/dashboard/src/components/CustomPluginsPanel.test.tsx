import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { CustomPluginsPage, PluginReview } from "../api";
import { CustomPluginsPanel, toBase64 } from "./CustomPluginsPanel";

const summary = {
  name: "note-tools",
  description: "Tools for <i>notes</i>.",
  version: "1.2.0",
  layout: "claude" as const,
  fingerprint: "a".repeat(64),
  size: 2048,
  status: "requested",
  added_at: "2026-12-02T09:00:00Z",
  files: 4,
  skills: 1,
  mcp_web: 1,
  mcp_command: 1,
  hooks: true,
  scripts: 1,
  approved_skills: [] as string[],
  approved_at: null as string | null,
};
const listed: CustomPluginsPage = { available: true, max_bytes: 5 * 1024 * 1024, plugins: [summary] };
const empty: CustomPluginsPage = { available: true, max_bytes: 5 * 1024 * 1024, plugins: [] };
const review: PluginReview = {
  name: "note-tools",
  description: "Tools for <i>notes</i>.",
  version: "1.2.0",
  layout: "claude",
  fingerprint: "a".repeat(64),
  size: 2048,
  files: [
    { path: "skills/tidy/SKILL.md", size: 40, sha256: "b".repeat(64), kind: "skill", text: "<img src=x onerror=alert(1)>" },
    { path: "scripts/setup.sh", size: 20, sha256: "c".repeat(64), kind: "script", text: "#!/bin/sh\nrm -rf /" },
    { path: "logo.png", size: 900, sha256: "d".repeat(64), kind: "binary", text: null },
  ],
  skills: [
    {
      folder: "skills/tidy",
      id: "tidy",
      description: "Tidy notes.",
      invocation: "auto",
      requires: [],
      fingerprint: "e".repeat(64),
      problem: null,
    },
    {
      folder: "skills/broken",
      id: null,
      description: null,
      invocation: null,
      requires: [],
      fingerprint: null,
      problem: "SKILL.md must start with a '---' header block",
    },
    {
      folder: "more/twin",
      id: "twin",
      description: "Twin.",
      invocation: "auto",
      requires: [],
      fingerprint: "9".repeat(64),
      problem: "another skill in this plugin is also called 'twin'",
    },
  ],
  mcp_servers: [
    { name: "docs", kind: "web", url: "https://mcp.example.com/mcp", command: null },
    { name: "local", kind: "command", url: null, command: "npx some-server" },
    { name: "Bad Name", kind: "web", url: "https://other.example.com/mcp", command: null },
  ],
  hooks: true,
  scripts: 1,
};

type Answer = [number, unknown];

function serve(routes: Record<string, Answer | Answer[]>) {
  const queues = new Map(Object.entries(routes).map(([key, value]) => [key, Array.isArray(value[0]) ? [...(value as Answer[])] : [value as Answer]]));
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const queue = queues.get(`${init?.method ?? "GET"} ${path}`) ?? [];
    const [status, body] = (queue.length > 1 ? queue.shift() : queue[0]) ?? [404, { detail: "missing" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function zipFile(bytes = 10, name = "note-tools.zip") {
  return new File([new Uint8Array(bytes).fill(65)], name, { type: "application/zip" });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// Opens a plugin's card: its own page (an article named by its heading) replaces the cards.
async function openPlugin(name = "note-tools") {
  await userEvent.click(await screen.findByRole("button", { name }));
  return screen.findByRole("article", { name });
}

describe("custom plugins", () => {
  it("says what each plugin brings and that nothing in it runs, as plain text", async () => {
    serve({ "GET /api/plugins/custom": [200, listed] });
    render(<CustomPluginsPanel />);
    expect(await screen.findByRole("list", { name: "Your uploaded plugins" })).toHaveTextContent(
      "note-toolsKept for review · nothing in it runs",
    );
    const card = await openPlugin();
    expect(within(card).getByText("Kept for review · nothing in it runs")).toBeInTheDocument();
    expect(within(card).getByText("Tools for <i>notes</i>.")).toBeInTheDocument();
    expect(card.querySelector("i")).toBeNull();
    expect(
      within(card).getByText(
        "4 files · 1 skill · 1 web MCP server · 1 command MCP server (waits) · hooks (never run) · 1 script (never run)",
      ),
    ).toBeInTheDocument();
    await userEvent.click(within(card).getByRole("button", { name: "All uploaded plugins" }));
    expect(await screen.findByRole("list", { name: "Your uploaded plugins" })).toBeInTheDocument();
  });

  it("shows the whole review: files as plain text, skills with problems, servers by kind, hooks never run", async () => {
    serve({ "GET /api/plugins/custom": [200, listed], "GET /api/plugins/custom/note-tools": [200, review] });
    render(<CustomPluginsPanel />);
    await openPlugin();
    await userEvent.click(await screen.findByRole("button", { name: "Review" }));
    expect(await screen.findByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(screen.getByText(/Nothing in it runs or can be used yet/)).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText(/rm -rf/)).toBeInTheDocument();
    expect(screen.getByText(/It never\s+runs in Agent Zaaheen/)).toBeInTheDocument();
    expect(screen.getByText(/Script · never runs/)).toBeInTheDocument();
    expect(screen.getByText("Not shown: not text, or too long to show.")).toBeInTheDocument();
    expect(screen.getByText(/can't be used: SKILL.md must start/)).toBeInTheDocument();
    expect(screen.getByText(/web address https:\/\/mcp.example.com\/mcp/)).toBeInTheDocument();
    expect(screen.getByText(/waits until it can run locked away/)).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Hide review" }));
    expect(screen.queryByText(/rm -rf/)).toBeNull();
  });

  it("uploads a zip as base64 and shows the new list", async () => {
    const fetch = serve({ "GET /api/plugins/custom": [200, empty], "POST /api/plugins/custom": [200, listed] });
    render(<CustomPluginsPanel />);
    expect(await screen.findByText("None uploaded yet.")).toBeInTheDocument();
    await userEvent.upload(screen.getByLabelText("Plugin zip"), zipFile(3));
    expect(await screen.findByRole("button", { name: "note-tools" })).toBeInTheDocument();
    const sent = fetch.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(sent?.[1]?.body as string)).toEqual({ zip_base64: "QUFB" });
    expect(new Headers(sent?.[1]?.headers).get("X-AgentZaaheen-Request")).toBe("1");
  });

  it("refuses a file over the limit without sending it", async () => {
    const fetch = serve({ "GET /api/plugins/custom": [200, { ...empty, max_bytes: 5 }] });
    render(<CustomPluginsPanel />);
    await screen.findByText("None uploaded yet.");
    await userEvent.upload(screen.getByLabelText("Plugin zip"), zipFile(6));
    expect(await screen.findByRole("alert")).toHaveTextContent("plugins can be 5 B at most");
    expect(fetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  });

  it("says why a zip was refused, in words", async () => {
    serve({
      "GET /api/plugins/custom": [200, empty],
      "POST /api/plugins/custom": [
        422,
        { detail: { code: "plugin.refused", reason: "upload.link", why: "'secrets.txt' is a link to somewhere else" } },
      ],
    });
    render(<CustomPluginsPanel />);
    await screen.findByText("None uploaded yet.");
    await userEvent.upload(screen.getByLabelText("Plugin zip"), zipFile());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That zip was refused: 'secrets.txt' is a link to somewhere else.",
    );
  });

  it("says when the name is taken, and removes a plugin", async () => {
    serve({
      "GET /api/plugins/custom": [200, listed],
      "POST /api/plugins/custom": [409, { detail: "plugin.name_taken" }],
      "POST /api/plugins/custom/note-tools/remove": [200, empty],
    });
    render(<CustomPluginsPanel />);
    await screen.findByRole("button", { name: "note-tools" });
    await userEvent.upload(screen.getByLabelText("Plugin zip"), zipFile());
    expect(await screen.findByRole("alert")).toHaveTextContent("Remove it first to upload a new version.");
    await openPlugin();
    await userEvent.click(screen.getByRole("button", { name: "Remove" }));
    expect(await screen.findByText("None uploaded yet.")).toBeInTheDocument();
  });

  it("shows nothing without the database, and says so when the list fails", async () => {
    const fetch = serve({ "GET /api/plugins/custom": [200, { ...empty, available: false }] });
    const { container } = render(<CustomPluginsPanel />);
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalled();
    });
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
    cleanup();
    serve({ "GET /api/plugins/custom": [503, { detail: "plugin.store_unavailable" }] });
    render(<CustomPluginsPanel />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });

  it("encodes big files in pieces", () => {
    const bytes = new Uint8Array(100_000).fill(255);
    expect(atob(toBase64(bytes)).length).toBe(100_000);
  });

  it("approves only the ticked skills, signed for this upload", async () => {
    const approved: CustomPluginsPage = {
      ...listed,
      plugins: [{ ...summary, status: "approved", approved_skills: ["tidy"], approved_at: "2026-12-02T10:00:00Z" }],
    };
    const fetch = serve({
      "GET /api/plugins/custom": [200, listed],
      "GET /api/plugins/custom/note-tools": [200, review],
      "POST /api/plugins/custom/note-tools/approve": [200, approved],
    });
    render(<CustomPluginsPanel />);
    await openPlugin();
    await userEvent.click(await screen.findByRole("button", { name: "Review" }));
    const approve = await screen.findByRole("button", { name: /Approve 0 skills with Windows Hello/ });
    expect(approve).toBeDisabled();
    expect(screen.queryByRole("checkbox", { name: /Approve (broken|twin)/ })).toBeNull(); // skills with a problem
    await userEvent.click(screen.getByRole("checkbox", { name: "Approve tidy" }));
    await userEvent.click(screen.getByRole("button", { name: /Approve 1 skill with Windows Hello/ }));
    expect(await screen.findByText("Approved · 1 skill used by the chat")).toBeInTheDocument();
    expect(screen.getByText(/only the skills marked approved are used, by the chat/)).toBeInTheDocument();
    expect(screen.queryByText(/can be used yet/)).toBeNull(); // never "nothing can be used" once approved
    const sent = fetch.mock.calls.find(([path]) => path === "/api/plugins/custom/note-tools/approve");
    expect(JSON.parse(sent?.[1]?.body as string)).toEqual({ fingerprint: "a".repeat(64), skills: ["tidy"] });
  });

  it("says why when Windows Hello can't be used, and approves nothing", async () => {
    serve({
      "GET /api/plugins/custom": [200, listed],
      "GET /api/plugins/custom/note-tools": [200, review],
      "POST /api/plugins/custom/note-tools/approve": [409, { detail: "plugin.needs_passkey" }],
    });
    render(<CustomPluginsPanel />);
    await openPlugin();
    await userEvent.click(await screen.findByRole("button", { name: "Review" }));
    await userEvent.click(await screen.findByRole("checkbox", { name: "Approve tidy" }));
    await userEvent.click(screen.getByRole("button", { name: /Approve 1 skill/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/passkeys|localhost/i);
    expect(screen.getByText("Kept for review · nothing in it runs")).toBeInTheDocument();
  });

  it("switches an approved plugin off without Windows Hello", async () => {
    const approved: CustomPluginsPage = {
      ...listed,
      plugins: [{ ...summary, status: "approved", approved_skills: ["tidy"], approved_at: "2026-12-02T10:00:00Z" }],
    };
    serve({ "GET /api/plugins/custom": [200, approved], "POST /api/plugins/custom/note-tools/off": [200, listed] });
    render(<CustomPluginsPanel />);
    expect(await screen.findByText("Approved · 1 skill used by the chat")).toBeInTheDocument();
    await openPlugin();
    expect(screen.getByText("tidy")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Switch off" }));
    expect(await screen.findByText("Kept for review · nothing in it runs")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Switch off" })).toBeNull();
  });

  it("switches an approved plugin off from its card", async () => {
    const approved: CustomPluginsPage = {
      ...listed,
      plugins: [{ ...summary, status: "approved", approved_skills: ["tidy"], approved_at: "2026-12-02T10:00:00Z" }],
    };
    const fetch = serve({ "GET /api/plugins/custom": [200, approved], "POST /api/plugins/custom/note-tools/off": [200, listed] });
    render(<CustomPluginsPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "Switch off note-tools" }));
    expect(await screen.findByText("Kept for review · nothing in it runs")).toBeInTheDocument();
    expect(fetch.mock.calls.some(([path]) => path === "/api/plugins/custom/note-tools/off")).toBe(true);
  });

  it("adds a web MCP server to the MCP tab as a request", async () => {
    const fetch = serve({
      "GET /api/plugins/custom": [200, listed],
      "GET /api/plugins/custom/note-tools": [200, review],
      "POST /api/mcp": [200, { available: true, servers: [] }],
    });
    render(<CustomPluginsPanel />);
    await openPlugin();
    await userEvent.click(await screen.findByRole("button", { name: "Review" }));
    expect(await screen.findByText("Its name can't be used for a custom MCP server.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add to the MCP tab" }));
    expect(await screen.findByText(/Added to the MCP tab as a request/)).toBeInTheDocument();
    const sent = fetch.mock.calls.find(([path]) => path === "/api/mcp");
    expect(JSON.parse(sent?.[1]?.body as string)).toEqual({ name: "docs", url: "https://mcp.example.com/mcp" });
  });
});
