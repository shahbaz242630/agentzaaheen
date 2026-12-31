import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App, HOME_REFRESH_MS } from "./App";
import { DOCUMENT_SAMPLE_NOTE, failureReply, notConnectedReply, SAMPLE_NOTE } from "./components/ChatPanel";
import sample from "./contract/sample.json";

// The whole chat bubble a piece of an answer sits in (the answer's markdown splits it into paragraphs).
function bubbleOf(element: HTMLElement): HTMLElement {
  const bubble = element.closest<HTMLElement>("[data-message]");
  if (bubble === null) throw new Error("not inside a chat message");
  return bubble;
}

const NO_AGENTS = { enabled: false, cap_minor: null, spent_minor: 0, agents: [], switches: false };
// Sample mode has no database: the settings are today's defaults, read-only.
const DEFAULT_SETTINGS_ANSWER = {
  switches: false,
  time_zone: "Asia/Dubai",
  briefing_gather_time: "05:00",
  briefing_send_time: "07:00",
  weekly_meeting_day: "monday",
  owner_display_name: "Chairman",
  product_name: "Agent Zaaheen",
  changed_at: null,
};
let settingsAnswer: unknown = DEFAULT_SETTINGS_ANSWER;

function answer(path: string): unknown {
  if (path === "/api/workspaces") return sample.projects;
  if (path === "/api/models") return sample.models;
  if (path === "/api/registry") return sample.registry;
  if (path === "/api/roles") return [];
  if (path === "/api/settings") return settingsAnswer;
  if (path.endsWith("/agents")) return NO_AGENTS;
  // Sample mode has no email store: no email waits for a person.
  if (path.endsWith("/emails-waiting")) return { waiting: 0, severe: 0 };
  // Sample mode has no database: summaries are "not set up yet" everywhere.
  if (path === "/api/summaries") return { connected: false, workspaces: {} };
  if (path === "/api/briefings") return { connected: false, briefings: [] };
  if (path.endsWith("/summaries")) return { connected: false, days: [] };
  if (path.startsWith("/api/logs?")) return { kept: false, lines: [], more: false, cut: false };
  // Sample mode keeps no chat records: every chat opens empty (F19 slice 3).
  if (path.endsWith("/chat/conversation")) return { kept: false, turns: [] };
  const id = decodeURIComponent(path.replace("/api/workspaces/", ""));
  return (sample.details as Record<string, unknown>)[id];
}

function serve(override?: (path: string) => Response | undefined) {
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string) => {
      const custom = override?.(path);
      if (custom) return Promise.resolve(custom);
      return Promise.resolve(new Response(JSON.stringify(answer(path)), { status: 200 }));
    }),
  );
}

beforeEach(() => {
  serve();
});

afterEach(() => {
  vi.unstubAllGlobals();
  settingsAnswer = DEFAULT_SETTINGS_ANSWER;
});

// Open a workspace from the left column (the Board's cards carry the same names).
async function openWorkspace(name: string) {
  const nav = await screen.findByRole("navigation", { name: "Projects" });
  await userEvent.click(within(nav).getByRole("button", { name: new RegExp(name) }));
  return screen.findByRole("heading", { level: 1, name });
}

// Home's sections sit behind tabs: open one by its name (the tab also carries a count).
async function openHomeTab(name: string) {
  await userEvent.click(await screen.findByRole("tab", { name: new RegExp(`^${name}`) }));
}

async function startOn(name: string) {
  render(<App />);
  await openWorkspace(name);
}

describe("the tenant's settings (white label A3)", () => {
  it("names the product, the owner and the zone from the saved settings, everywhere at once", async () => {
    settingsAnswer = {
      ...DEFAULT_SETTINGS_ANSWER,
      switches: true,
      time_zone: "America/New_York",
      owner_display_name: "Founder",
      product_name: "Acme Ops",
      changed_at: "2026-12-01T09:00:00Z",
    };
    render(<App />);
    const nav = await screen.findByRole("complementary", { name: "Main navigation" });
    expect(await within(nav).findByText("Acme Ops")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { level: 1, name: /New York\.$/ })).toBeInTheDocument();
    expect(document.title).toBe("Acme Ops");
  });

  it("keeps today's names when the settings cannot be read", async () => {
    serve((path) => (path === "/api/settings" ? new Response("{}", { status: 503 }) : undefined));
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: /Dubai\.$/ })).toBeInTheDocument();
    const nav = screen.getByRole("complementary", { name: "Main navigation" });
    expect(within(nav).getByText("Agent Zaaheen")).toBeInTheDocument();
  });
});

describe("the dashboard", () => {
  it("opens on the Board and lists every workspace on the left", async () => {
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening)\./ })).toBeInTheDocument();
    const nav = await screen.findByRole("navigation", { name: "Projects" });
    const names = within(within(nav).getByRole("list"))
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(names).toEqual([
      expect.stringContaining("Zaaheen"),
      expect.stringContaining("Sandoq Kin"),
      expect.stringContaining("Agent X"),
      expect.stringContaining("Eva"),
      expect.stringContaining("Family Check-in"),
    ]);
    expect(await openWorkspace("Zaaheen")).toBeInTheDocument();
    expect(screen.getByText(/Sample data/)).toBeInTheDocument();
    expect(screen.getByRole("article", { name: "Support email" })).toHaveTextContent("Responded23");
  });

  it("switches project when one is clicked", async () => {
    render(<App />);
    await openWorkspace("Zaaheen");
    expect(await openWorkspace("Agent X")).toBeInTheDocument();
    expect(screen.getByText("99.95%")).toBeInTheDocument();
  });

  it("shows unknown, never 0, for a source that is not connected", async () => {
    await startOn("Eva");
    const revenue = await screen.findByRole("article", { name: "Revenue" });
    expect(revenue).toHaveTextContent("Not connected yet");
    expect(within(revenue).getAllByText("unknown")).toHaveLength(2);
    expect(revenue).not.toHaveTextContent(/\b0\b/);
  });

  it("says so when the server cannot be reached", async () => {
    serve(() => new Response("{}", { status: 500 }));
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the workspaces");
  });

  it("refuses an answer that breaks the contract", async () => {
    serve((path) =>
      path === "/api/workspaces"
        ? new Response(JSON.stringify([{ ...sample.projects[0], email: "a@b.c" }]), { status: 200 })
        : undefined,
    );
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the workspaces");
  });
});

describe("adding a project", () => {
  const SAGE = { id: "sage", name: "Sage", summary: "", health: "unknown", escalations: 0, sample: false, live: false };
  const CONNECT = "/api/connections/sage/github/connect";
  const SAVED = { settings: { repo: "acme/sage" }, key: "", expires_at: null, attest_read_only: false, use_saved_key: true };
  const DONE = {
    accepted: true, alarm: false, code: "connect.accepted", says: "Connected.", probes: [], key_expires_at: null,
    page: { available: true, projects: [] },
  };
  const NEEDS: Answer = [409, { detail: "connect.needs_passkey" }];
  type Answer = [status: number, body: unknown];
  type Sent = { path: string; body: unknown };

  // A server that adds Sage and answers each try at connecting its repository from the queue.
  function sageServer(connects: Answer[], extra: Record<string, unknown> = {}): Sent[] {
    let added = false;
    const posts: Sent[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string, init?: RequestInit) => {
        const reply = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));
        if (init?.method === "POST" && path.endsWith("/read")) return reply({ may_decide: false, lessons: [] }); // a read, not a step
        if (init?.method === "POST") {
          posts.push({ path, body: JSON.parse(init.body as string) as unknown });
          if (path === "/api/workspaces") {
            added = true;
            return reply({ slug: "sage", name: "Sage" }, 201);
          }
          if (path === CONNECT) {
            const [status, body] = connects.shift() ?? [404, {}];
            return reply(body, status);
          }
          if (path === "/api/connections/sage/github/options") return reply({ options: { challenge: "c" } });
          return reply({ ...scoutView, state: "running", stage: "reading", started_at: "2026-10-24T20:00:00+00:00" }, 202);
        }
        if (path in extra) return reply(extra[path]);
        if (path === "/api/workspaces") return reply(added ? [...sample.projects, SAGE] : sample.projects);
        if (path === "/api/workspaces/sage") return reply({ project: SAGE, cards: [] });
        if (path === "/api/workspaces/sage/agents") return reply({ ...NO_AGENTS, switches: true });
        if (path === "/api/workspaces/sage/scout") return reply(scoutView);
        if (path === "/api/github/repos") return reply({ repos: [{ repo: "acme/sage", used_by: null }], connected: true });
        return reply(answer(path));
      }),
    );
    return posts;
  }

  // Windows Hello, answering each touch in turn: signed, or closed by the person.
  function windowsHello(...touches: ("signed" | "closed")[]) {
    class FakeCredential {
      toJSON() {
        return { id: "signed" };
      }
    }
    const get = vi.fn(() =>
      touches.shift() === "closed"
        ? Promise.reject(new DOMException("closed", "NotAllowedError"))
        : Promise.resolve(new FakeCredential()),
    );
    vi.stubGlobal(
      "PublicKeyCredential",
      Object.assign(FakeCredential, {
        parseCreationOptionsFromJSON: (o: unknown) => o,
        parseRequestOptionsFromJSON: (o: unknown) => o,
      }),
    );
    vi.stubGlobal("navigator", { credentials: { get } });
    return get;
  }

  async function addSage({ repo = true } = {}) {
    render(<App />);
    await openHomeTab("Connected projects");
    await userEvent.click(await screen.findByRole("button", { name: "Add a project" }));
    await userEvent.type(screen.getByLabelText("Project name"), "Sage");
    const select = await screen.findByLabelText("GitHub repository (read-only)");
    if (repo) await userEvent.selectOptions(select, "acme/sage");
    await userEvent.click(screen.getByRole("button", { name: "Add project" }));
  }

  async function expectScoutReading() {
    expect(await screen.findByRole("heading", { level: 1, name: "Sage" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Agents" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText(/Reading the repository/)).toBeInTheDocument();
  }

  it("connects the repository with one Windows Hello touch, then opens the Agents tab and asks the scout", async () => {
    const touch = windowsHello("signed");
    const posts = sageServer([NEEDS, [200, DONE]]);
    await addSage();
    await expectScoutReading();
    expect(touch).toHaveBeenCalledTimes(1);
    expect(posts).toEqual([
      { path: "/api/workspaces", body: { name: "Sage", repo: "acme/sage" } },
      { path: CONNECT, body: SAVED },
      { path: "/api/connections/sage/github/options", body: SAVED },
      { path: CONNECT, body: { ...SAVED, credential: { id: "signed" } } },
      { path: "/api/workspaces/sage/scout", body: {} },
    ]);
  });

  it("without a repository opens the project at once, asking for nothing", async () => {
    const touch = windowsHello();
    const posts = sageServer([]);
    await addSage({ repo: false });
    await expectScoutReading();
    expect(touch).not.toHaveBeenCalled();
    expect(posts.map((p) => p.path)).toEqual(["/api/workspaces", "/api/workspaces/sage/scout"]);
  });

  it("says so when Windows Hello is closed: the project is there, and trying again connects it", async () => {
    windowsHello("closed", "signed");
    const posts = sageServer([NEEDS, NEEDS, [200, DONE]]);
    await addSage();
    expect(await screen.findByRole("heading", { name: "Sage was added, but GitHub is not connected yet" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Windows Hello was closed before confirming, so GitHub was not connected.");
    const nav = screen.getByRole("navigation", { name: "Projects" });
    expect(await within(nav).findByRole("button", { name: /Sage/ })).toBeInTheDocument();
    expect(posts.some((p) => p.path.endsWith("/scout"))).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await expectScoutReading();
  });

  it.each<[string, Answer, RegExp]>([
    ["an admin who is not the owner", [403, { detail: "connect.not_allowed" }], /Only the owner can use a GitHub key already saved/],
    ["no key that covers it", [409, { detail: "connect.no_saved_key" }], /No GitHub key saved on this server can read this repository now/],
    ["GitHub not answering", [503, { detail: "connect.read_failed" }], /The read test did not work/],
    ["a key that can write", [200, { ...DONE, accepted: false, code: "connect.key_can_write" }], /allowed to change things, so it was not saved/],
  ])("says plainly why it is not connected: %s", async (_, refused, words) => {
    windowsHello();
    sageServer([refused]);
    await addSage();
    expect(await screen.findByRole("alert")).toHaveTextContent(words);
    await userEvent.click(screen.getByRole("button", { name: "Open Sage" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Sage" })).toBeInTheDocument();
  });

  it("offers the Connect screen for this project, with its repository filled in", async () => {
    windowsHello("closed");
    const service = {
      connector: "github", display_name: "GitHub", status: "not_connected", connected_at: null, rotated_at: null,
      status_at: null, last_read_at: null, last_read_code: null, last_probe_at: null, last_probe_codes: [],
      key_expires_at: null, settings: {}, write_proof: "probe", needs_key: true,
    };
    const guide = {
      connector: "github", display_name: "GitHub", steps: ["Make a token."], deep_link: null,
      required_read_permissions: ["Metadata: Read-only"],
      settings: [{ name: "repo", label: "Repository (owner/name)", kind: "string", required: true, pattern: null }],
      key_label: "GitHub token", key_format: "^github_pat_", key_prefix: "github_pat_", expiry: "header",
      default_days: null, write_proof: "probe", unverified_reason: null, saved_key: true,
    };
    sageServer([NEEDS], {
      "/api/registry": { ...sample.registry, switches: true },
      "/api/connections": { available: true, projects: [{ slug: "sage", name: "Sage", services: [service] }] },
      "/api/connections/sage/github/guide": guide,
    });
    await addSage();
    await userEvent.click(await screen.findByRole("button", { name: "Connect GitHub" }));
    expect(await screen.findByRole("heading", { name: "Make a read-only key at GitHub" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "I have the key" }));
    expect(screen.getByLabelText("Repository (owner/name)")).toHaveValue("acme/sage");
    expect(screen.getByRole("radio", { name: "Use the GitHub key already saved on this server" })).toBeChecked();
  });
});

const scoutView = {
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

describe("real and sample cards side by side", () => {
  it("tags sample cards and says the others are real", async () => {
    const zaaheen = sample.details.zaaheen;
    const mixed = {
      ...zaaheen,
      cards: zaaheen.cards.map((card) => (card.id === "paddle" ? { ...card, sample: false } : card)),
    };
    serve((path) =>
      path === "/api/workspaces/zaaheen" ? new Response(JSON.stringify(mixed), { status: 200 }) : undefined,
    );
    await startOn("Zaaheen");
    expect(await screen.findByText(/The others are real/)).toBeInTheDocument();
    const revenue = screen.getAllByRole("article", { name: "Revenue" });
    expect(revenue[0]).not.toHaveTextContent(/sample/i);
    expect(revenue[0]).toHaveTextContent("LIVE");
    expect(revenue[1]).toHaveTextContent("SAMPLE DATA");
  });
});

describe("the UI enforces the API's rules too", () => {
  const zaaheen = sample.details.zaaheen;

  it("refuses a stale card that carries a number", async () => {
    const stale = {
      ...zaaheen,
      cards: zaaheen.cards.map((card) => (card.id === "paddle" ? { ...card, freshness: "stale" } : card)),
    };
    serve((path) =>
      path === "/api/workspaces/zaaheen" ? new Response(JSON.stringify(stale), { status: 200 }) : undefined,
    );
    render(<App />);
    const nav = await screen.findByRole("navigation", { name: "Projects" });
    await userEvent.click(within(nav).getByRole("button", { name: /Zaaheen/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load this workspace");
    expect(screen.queryByText("$1,240")).not.toBeInTheDocument();
  });

  it("reads a workspace again after a read that failed", async () => {
    let broken = true;
    serve((path) =>
      path === "/api/workspaces/zaaheen" && broken ? new Response("{}", { status: 502 }) : undefined,
    );
    render(<App />);
    const nav = await screen.findByRole("navigation", { name: "Projects" });
    await userEvent.click(within(nav).getByRole("button", { name: /Zaaheen/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load this workspace");
    broken = false;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("tab", { name: /Overview/ })).toBeInTheDocument();
    expect(screen.queryByText(/Could not load this workspace/)).not.toBeInTheDocument();
  });

  it("refuses a card that never synced but claims a last success", async () => {
    const eva = sample.details.eva;
    const odd = {
      ...eva,
      cards: eva.cards.map((card) => ({ ...card, last_success_at: "2026-10-18T11:00:00Z" })),
    };
    serve((path) => (path === "/api/workspaces/eva" ? new Response(JSON.stringify(odd), { status: 200 }) : undefined));
    render(<App />);
    const nav = await screen.findByRole("navigation", { name: "Projects" });
    await userEvent.click(within(nav).getByRole("button", { name: /Eva/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load this workspace");
  });

  it.each([
    ["a cloud default", (m: { id: string }) => ({ default: m.id === "cloud-claude" })],
    ["no default", () => ({ default: false })],
  ])("refuses a model list with %s and never pre-selects a cloud model", async (_name, change) => {
    const models = { models: sample.models.models.map((m) => ({ ...m, ...change(m) })) };
    serve((path) => (path === "/api/models" ? new Response(JSON.stringify(models), { status: 200 }) : undefined));
    render(<App />);
    await screen.findByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening)\./ });
    expect(screen.queryByRole("option", { name: /Claude/ })).not.toBeInTheDocument();
    expect(screen.getByText(/No model list yet/)).toBeInTheDocument();
  });

  it("says so when there are no workspaces", async () => {
    serve((path) => (path === "/api/workspaces" ? new Response("[]", { status: 200 }) : undefined));
    render(<App />);
    expect(await screen.findAllByText("No workspaces yet.")).not.toHaveLength(0);
  });
});

describe("the chat", () => {
  it("defaults to the local model and lists cloud ones as not connected", async () => {
    render(<App />);
    await screen.findByRole("option", { name: /Gemma/ });
    expect(screen.getByLabelText("Model")).toHaveDisplayValue(/Gemma \(local\) · default/);
    expect(screen.getByRole("option", { name: /Claude \(cloud\) · not connected/ })).toBeInTheDocument();
  });

  it("answers honestly that no model is connected yet", async () => {
    await startOn("Zaaheen");
    await userEvent.type(screen.getByLabelText("Message"), "Summarise yesterday's actions{Enter}");
    expect(screen.getByText("Summarise yesterday's actions")).toBeInTheDocument();
    expect(screen.getByText(/so I can.t answer for real/)).toHaveTextContent("Zaaheen");
    expect(screen.getByLabelText("Message")).toHaveValue("");
  });

  it("follows the model picked in the menu", async () => {
    render(<App />);
    await screen.findByRole("option", { name: /Claude/ });
    await userEvent.selectOptions(screen.getByLabelText("Model"), "cloud-claude");
    await userEvent.type(screen.getByLabelText("Message"), "hello{Enter}");
    expect(screen.getByText(/^Claude \(cloud\) is not connected yet/)).toBeInTheDocument();
  });

  it("sends a suggestion with one click and keeps voice switched off", async () => {
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "What is escalated to me?" }));
    expect(screen.getByText("What is escalated to me?")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Voice (coming later)" })).toBeDisabled();
  });

  it("ignores an empty message", async () => {
    render(<App />);
    const input = await screen.findByLabelText("Message");
    await userEvent.type(input, "   {Enter}");
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    expect(screen.queryByText(/so I can.t answer for real/)).not.toBeInTheDocument();
  });

  it("shows text exactly as written, never as HTML", async () => {
    await startOn("Zaaheen");
    await userEvent.type(screen.getByLabelText("Message"), "<b>bold</b>{Enter}");
    expect(screen.getByText("<b>bold</b>")).toBeInTheDocument();
    expect(document.querySelector("b")).toBeNull();
  });

  it("words the reply without a model or a project", () => {
    expect(notConnectedReply(undefined, null)).toMatch(/^The model is not connected yet.*all your workspaces/);
  });
});

describe("the chat with the local model connected", () => {
  const connected = { models: sample.models.models.map((m) => ({ ...m, available: m.id === "local-gemma" })) };

  function reply(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), { status });
  }

  function serveChat(chat: () => Promise<Response>): RequestInit[] {
    const calls: RequestInit[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string, init?: RequestInit) => {
        if (path === "/api/workspaces/zaaheen/chat") {
          calls.push(init ?? {});
          return chat();
        }
        return Promise.resolve(reply(path === "/api/models" ? connected : answer(path)));
      }),
    );
    return calls;
  }

  async function ask(question: string) {
    await startOn("Zaaheen");
    await screen.findByRole("option", { name: /Gemma \(local\) · default$/ });
    await userEvent.type(screen.getByLabelText("Message"), `${question}{Enter}`);
  }

  it("asks the model about the open project and shows its answer", async () => {
    const calls = serveChat(() =>
      Promise.resolve(reply({ model_id: "local-gemma", answer: "MRR is $1,240.", from_sample: false, used: [] })),
    );
    await ask("How is revenue?");
    expect(await screen.findByText("MRR is $1,240.")).toBeInTheDocument();
    expect(calls[0]?.method).toBe("POST");
    expect(calls[0]?.headers).toMatchObject({ "Content-Type": "application/json", "X-AgentZaaheen-Request": "1" });
    expect(JSON.parse(calls[0]?.body as string)).toEqual({
      model_id: "local-gemma",
      question: "How is revenue?",
    });
  });

  it("says when an answer leans on sample data", async () => {
    serveChat(() =>
      Promise.resolve(reply({ model_id: "local-gemma", answer: "There are 2 escalations.", from_sample: true, used: [] })),
    );
    await ask("What is escalated to me?");
    expect(bubbleOf(await screen.findByText(/There are 2 escalations\./))).toHaveTextContent(SAMPLE_NOTE);
  });

  it("says the documents are real when an answer quoted them on a sample project", async () => {
    const used = ["Document: site/src/pages/pricing.astro"];
    serveChat(() =>
      Promise.resolve(reply({ model_id: "local-gemma", answer: "Pro is on the pricing page.", from_sample: true, used })),
    );
    await ask("How much is Pro?");
    const shown = bubbleOf(await screen.findByText(/Pro is on the pricing page\./));
    expect(shown).toHaveTextContent(DOCUMENT_SAMPLE_NOTE);
    expect(shown).not.toHaveTextContent(SAMPLE_NOTE);
  });

  it("keeps the plain sample note when no document was used", async () => {
    const used = ["Skill: triage-failing-build"];
    serveChat(() =>
      Promise.resolve(reply({ model_id: "local-gemma", answer: "Two escalations.", from_sample: true, used })),
    );
    await ask("What is escalated to me?");
    const shown = bubbleOf(await screen.findByText(/Two escalations\./));
    expect(shown).toHaveTextContent(SAMPLE_NOTE);
    expect(shown).not.toHaveTextContent(DOCUMENT_SAMPLE_NOTE);
  });

  it("says which skill and reads an answer used", async () => {
    const used = ["Skill: triage-failing-build", "Build log: eva"];
    serveChat(() =>
      Promise.resolve(reply({ model_id: "local-gemma", answer: "A test broke.", from_sample: false, used })),
    );
    await ask("Why is Eva red?");
    expect(bubbleOf(await screen.findByText(/A test broke\./))).toHaveTextContent(
      "Used: Skill: triage-failing-build · Build log: eva",
    );
  });

  it("shows a placeholder and blocks a second question while the model thinks", async () => {
    let finish: (response: Response) => void = () => undefined;
    serveChat(
      () =>
        new Promise<Response>((resolve) => {
          finish = resolve;
        }),
    );
    await ask("How is revenue?");
    expect(screen.getByText("Thinking…")).toHaveAttribute("aria-busy", "true");
    await userEvent.type(screen.getByLabelText("Message"), "again{Enter}"); // Enter sends nothing while thinking
    expect(screen.queryByRole("button", { name: "Send" })).not.toBeInTheDocument(); // Stop takes its place
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
    expect(screen.getByLabelText("Message")).toHaveValue("again"); // kept in the box, not sent
    finish(reply({ model_id: "local-gemma", answer: "Done.", from_sample: false, used: [] }));
    expect(await screen.findByText("Done.")).toBeInTheDocument();
    expect(screen.queryByText("Thinking…")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  });

  it.each([
    ["net.unavailable", 502, /model server isn't running/],
    ["net.timeout", 502, /took too long/],
    ["chat.busy", 429, /Several questions are already waiting/],
    ["chat.not_connected", 503, /so I can.t answer for real/],
    ["net.bad_response", 502, /went wrong asking the model \(net\.bad_response\)\. Nothing was changed\./],
  ])("explains %s in words", async (code, status, words) => {
    serveChat(() => Promise.resolve(reply({ detail: code }, status)));
    await ask("How is revenue?");
    expect(await screen.findByText(words)).toBeInTheDocument();
  });

  it("refuses an answer that does not match the contract", async () => {
    serveChat(() => Promise.resolve(reply({ answer: "<script>" })));
    await ask("How is revenue?");
    expect(await screen.findByText(/^Something went wrong asking the model\. Nothing was changed\.$/)).toBeInTheDocument();
  });

  it("explains an error with no code", () => {
    expect(failureReply(new Error("boom"), undefined, null)).toBe(
      "Something went wrong asking the model. Nothing was changed.",
    );
  });
});

describe("the Board and the workspace pages (ADR-039)", () => {
  it("lists what needs action from every workspace, and opens one from its card", async () => {
    render(<App />);
    await openHomeTab("Action required");
    const needs = await screen.findByRole("region", { name: "Action required" });
    const escalated = sample.projects.filter((p) => p.escalations > 0);
    for (const project of escalated) {
      expect(within(needs).getByRole("button", { name: `Open ${project.name}` })).toBeInTheDocument();
    }
    await openHomeTab("Connected projects");
    const cards = screen.getByRole("region", { name: "Project health" });
    await userEvent.click(within(cards).getByRole("button", { name: /Sandoq Kin/ }));
    expect(await screen.findByRole("heading", { level: 1, name: "Sandoq Kin" })).toBeInTheDocument();
  });

  it("shows a waiting Customize request under Action required and opens Customize to review it", async () => {
    const asked = {
      ...sample.registry,
      requests: [
        {
          id: "8f2d7c1e-2b3a-4c5d-8e9f-0a1b2c3d4e5f",
          kind: "skill",
          item_id: "triage-failing-build",
          requested_at: "2026-10-18T11:00:00Z",
          stale: false,
        },
      ],
    };
    serve((path) => (path === "/api/registry" ? new Response(JSON.stringify(asked), { status: 200 }) : undefined));
    render(<App />);
    await openHomeTab("Action required");
    const needs = await screen.findByRole("region", { name: "Action required" });
    expect(await within(needs).findByText(/switch on the skill “triage-failing-build”/)).toBeInTheDocument();
    await userEvent.click(within(needs).getByRole("button", { name: "Review" }));
    expect(screen.getByRole("button", { name: "Customize" })).toHaveAttribute("aria-current", "page");
  });

  it("opens the Logs page from the left column, with the projects to filter by", async () => {
    render(<App />);
    await screen.findAllByText("Zaaheen");
    await userEvent.click(screen.getByRole("button", { name: /Chairman/ }));
    await userEvent.click(screen.getByRole("button", { name: "Logs" }));
    expect(screen.getByRole("heading", { level: 1, name: "Logs" })).toBeInTheDocument();
    expect(await screen.findByText(/Logs are not kept yet/)).toBeInTheDocument();
    expect(within(screen.getByLabelText("Project")).getByRole("option", { name: "Zaaheen" })).toBeInTheDocument();
  });

  it("says plainly what is not set up yet, never made-up agents or summaries", async () => {
    render(<App />);
    await openHomeTab("Daily summary");
    const cards = await screen.findByRole("region", { name: "Last 24 hours" });
    expect(await within(cards).findAllByText("Agents: none yet")).toHaveLength(sample.projects.length);
    expect(within(cards).getAllByText("Daily summary: not set up yet")).toHaveLength(sample.projects.length);
  });

  it("shows each workspace's summary line on its Board card, and the summary on its own tab", async () => {
    const line = { day: "2026-10-25", made_at: "2026-10-25T01:00:00Z", health: "warn", line: "Needs a look." };
    const lines = { connected: true, workspaces: { zaaheen: line } };
    const days = { connected: true, days: [{ day: "2026-10-25", made_at: line.made_at, line: "Needs a look.", summary: null }] };
    serve((path) => {
      if (path === "/api/summaries") return new Response(JSON.stringify(lines), { status: 200 });
      if (path === "/api/workspaces/zaaheen/summaries") return new Response(JSON.stringify(days), { status: 200 });
      return undefined;
    });
    render(<App />);
    await openHomeTab("Daily summary");
    const cards = await screen.findByRole("region", { name: "Last 24 hours" });
    expect(await within(cards).findByText("Sun 25 Oct: Needs a look.")).toBeInTheDocument();
    expect(within(cards).getAllByText("Daily summary: none yet (made at 05:00)")).toHaveLength(
      sample.projects.length - 1,
    );
    await openWorkspace("Zaaheen");
    expect(screen.queryByRole("region", { name: "Daily summary" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Daily summary" }));
    const summary = await screen.findByRole("region", { name: "Daily summary" });
    expect(await within(summary).findByRole("alert")).toHaveTextContent("could not be read");
  });

  it("keeps a line that never colours the project (failed payments) on its card, out of the open alerts", async () => {
    const shown = sample.details.zaaheen;
    const [first, ...others] = shown.cards;
    const entries = [
      { text: "Failed payments this month: 3", tone: "warn", at: null, colours: false },
      { text: "Disputes (open): 1", tone: "warn", at: null },
    ];
    const details = { ...shown, cards: [{ ...first, entries }, ...others] };
    serve((path) => (path === "/api/workspaces/zaaheen" ? new Response(JSON.stringify(details), { status: 200 }) : undefined));
    await startOn("Zaaheen");
    const open = await screen.findByRole("region", { name: "Open alerts" });
    expect(open).toHaveTextContent("Disputes (open): 1");
    expect(open).not.toHaveTextContent("Failed payments");
    expect(screen.getByRole("tabpanel")).toHaveTextContent("Failed payments this month: 3");
  });

  it("has tabs: the cards with the open alerts, no agents yet, the message board, and the tech stack with what is read", async () => {
    await startOn("Zaaheen");
    expect(screen.getByText("Everything on this page belongs to Zaaheen only.")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("tab", { name: "Alerts" })).not.toBeInTheDocument();
    const alerts = sample.details.zaaheen.cards.flatMap((c) =>
      c.entries.filter((e) => (e.tone === "alert" || e.tone === "warn") && !("colours" in e)),
    );
    const overview = screen.getByRole("tabpanel");
    if (alerts.length === 0) expect(screen.queryByRole("region", { name: "Open alerts" })).not.toBeInTheDocument();
    for (const alert of alerts) expect(overview).toHaveTextContent(alert.text);

    await userEvent.click(screen.getByRole("tab", { name: "Agents" }));
    expect(screen.getByRole("heading", { name: "No agents yet" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Message board" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: "Messages" }));
    expect(screen.getByRole("tabpanel")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: "Tech stack" }));
    const used = sample.registry.connectors.filter((c) => c.uses.some((u) => u.project_id === "zaaheen"));
    const sources = screen.getByRole("region", { name: "What Agent Zaaheen reads for this project" });
    if (used.length === 0) expect(sources).toHaveTextContent("No services connected yet.");
    for (const connector of used) expect(sources).toHaveTextContent(connector.name);
  });

  it("shows the Email tab only in a workspace with a connected mailbox", async () => {
    const service = {
      connector: "gmail",
      display_name: "Gmail",
      status: "live",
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
    };
    const mailbox = {
      address: "support@example.com",
      read_today: 0,
      last_poll_at: null,
      last_poll_code: null,
      needs_reconnecting: false,
    };
    const page = {
      available: true,
      projects: [
        { slug: "zaaheen", name: "Zaaheen", services: [{ ...service, mailbox }] },
        { slug: "agent-x", name: "Agent X", services: [{ ...service, mailbox: null }] },
      ],
    };
    serve((path) => (path === "/api/connections" ? new Response(JSON.stringify(page), { status: 200 }) : undefined));
    await startOn("Zaaheen");
    await userEvent.click(await screen.findByRole("tab", { name: "Email" }));
    expect(screen.getByRole("tab", { name: "Email" })).toHaveAttribute("aria-selected", "true");

    await openWorkspace("Agent X");
    await screen.findByRole("tab", { name: "Overview" });
    await vi.waitFor(() => {
      expect(screen.queryByRole("tab", { name: "Email" })).not.toBeInTheDocument();
    });
  });

  it("lists only this workspace's sources, never another's", async () => {
    await startOn("Agent X");
    await userEvent.click(screen.getByRole("tab", { name: "Tech stack" }));
    const sources = screen.getByRole("region", { name: "What Agent Zaaheen reads for this project" });
    expect(sources).toHaveTextContent("GitHub");
    expect(sources).not.toHaveTextContent("Paddle"); // Zaaheen's, not Agent X's
  });

  it("starts a fresh chat in each workspace, so one workspace's talk never shows in another", async () => {
    await startOn("Zaaheen");
    await userEvent.type(screen.getByLabelText("Message"), "Only about Zaaheen{Enter}");
    expect(screen.getByText("Only about Zaaheen")).toBeInTheDocument();
    await openWorkspace("Eva");
    expect(screen.queryByText("Only about Zaaheen")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Home" }));
    expect(screen.queryByText("Only about Zaaheen")).not.toBeInTheDocument();
  });
});

describe("the chat asks at the open workspace's own address", () => {
  const connected = { models: sample.models.models.map((m) => ({ ...m, available: m.id === "local-gemma" })) };

  function serveAsked(): string[] {
    const asked: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string, init?: RequestInit) => {
        if (init?.method === "POST" && path.endsWith("/chat")) {
          asked.push(path);
          const body = { model_id: "local-gemma", answer: "Done.", from_sample: false, used: [] };
          return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
        }
        const body = path === "/api/models" ? connected : answer(path);
        return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
      }),
    );
    return asked;
  }

  it("asks Eva's chat at Eva's address and the Board's at the Board's", async () => {
    const asked = serveAsked();
    await startOn("Eva");
    await screen.findByRole("option", { name: /Gemma \(local\) · default$/ });
    await userEvent.type(screen.getByLabelText("Message"), "Why red?{Enter}");
    await screen.findByText("Done.");
    await userEvent.click(screen.getByRole("button", { name: "Home" }));
    await screen.findByRole("option", { name: /Gemma \(local\) · default$/ });
    await userEvent.type(screen.getByLabelText("Message"), "Any news?{Enter}");
    await screen.findByText("Done.");
    expect(asked).toEqual(["/api/workspaces/eva/chat", "/api/chat"]);
  });
});

describe("Home refreshes itself (V1 review, item 3)", () => {
  // Every read of the workspace list; ``hold`` keeps the answers waiting until ``release`` is called.
  function serveCounted() {
    const reads: string[] = [];
    let held: ((r: Response) => void)[] | null = null;
    let names = sample.projects;
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string) => {
        if (path === "/api/workspaces") {
          reads.push(path);
          const body = JSON.stringify(names);
          if (held !== null) {
            const waiting = held;
            return new Promise<Response>((resolve) => {
              waiting.push(resolve);
            }).then(() => new Response(body, { status: 200 }));
          }
          return Promise.resolve(new Response(body, { status: 200 }));
        }
        return Promise.resolve(new Response(JSON.stringify(answer(path)), { status: 200 }));
      }),
    );
    return {
      reads,
      rename(name: string) {
        names = sample.projects.map((p) => (p.id === "eva" ? { ...p, name } : p));
      },
      hold() {
        held = [];
      },
      release() {
        const waiting = held ?? [];
        held = null;
        for (const resolve of waiting) resolve(new Response("{}"));
      },
    };
  }

  async function tick(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  }

  function setVisibility(state: DocumentVisibilityState) {
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
  }

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  afterEach(() => {
    vi.useRealTimers();
    Reflect.deleteProperty(document, "visibilityState");
  });

  it("reads the projects again every minute, keeping the old ones on screen until the new ones arrive", async () => {
    const server = serveCounted();
    render(<App />);
    const nav = await screen.findByRole("navigation", { name: "Projects" });
    expect(server.reads).toHaveLength(1);
    server.rename("Eva Renamed");
    server.hold();
    await tick(HOME_REFRESH_MS);
    expect(server.reads).toHaveLength(2);
    // Still loading: the old list stays, nothing blanks out.
    expect(within(nav).getByRole("button", { name: /^Eva/ })).toBeInTheDocument();
    expect(screen.queryByText("Loading workspaces…")).not.toBeInTheDocument();
    server.release();
    expect(await within(nav).findByRole("button", { name: /Eva Renamed/ })).toBeInTheDocument();
  });

  it("reads again when the browser tab is shown again, but never while a read is still going", async () => {
    const server = serveCounted();
    render(<App />);
    await screen.findByRole("navigation", { name: "Projects" });
    setVisibility("hidden");
    await tick(HOME_REFRESH_MS);
    expect(server.reads).toHaveLength(1); // a hidden tab is not read every minute
    server.hold();
    setVisibility("visible");
    expect(server.reads).toHaveLength(2);
    setVisibility("visible");
    await tick(HOME_REFRESH_MS);
    expect(server.reads).toHaveLength(2); // the first read has not answered: no second one on top
    server.release();
    await tick(0);
    await tick(HOME_REFRESH_MS);
    expect(server.reads).toHaveLength(3);
  });

  it("stops reading when Home is left or the dashboard closes", async () => {
    const server = serveCounted();
    const { unmount } = render(<App />);
    await openWorkspace("Eva");
    await tick(HOME_REFRESH_MS * 2);
    expect(server.reads).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Home" }));
    await tick(HOME_REFRESH_MS);
    expect(server.reads).toHaveLength(2);
    unmount();
    await tick(HOME_REFRESH_MS * 3);
    expect(server.reads).toHaveLength(2);
  });
});
