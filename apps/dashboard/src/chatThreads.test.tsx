import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import { ChatThreads, IDLE_ENDED, IDLE_MS, LOAD_FAILED, NEW_FAILED, SAMPLE_NOTE, STOP_FAILED } from "./chatThreads";
import sample from "./contract/sample.json";

// The whole chat bubble a piece of an answer sits in (the answer's markdown splits it into paragraphs).
function bubbleOf(element: HTMLElement): HTMLElement {
  const bubble = element.closest<HTMLElement>("[data-message]");
  if (bubble === null) throw new Error("not inside a chat message");
  return bubble;
}

// A conversation per project (F19 slice 3): read back on opening, kept while switching, New chat.

const connected = { models: sample.models.models.map((m) => ({ ...m, available: m.id === "local-gemma" })) };
const NO_AGENTS = { enabled: false, cap_minor: null, spent_minor: 0, agents: [], switches: false };
const KEPT = { kept: true, turns: [] as unknown[] };
const TURN = {
  question: "How is revenue?",
  answer: "MRR is up.",
  model_id: "local-gemma",
  from_sample: true,
  at: "2026-12-01T09:00:00Z",
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

function basic(path: string): unknown {
  if (path === "/api/workspaces") return sample.projects;
  if (path === "/api/models") return connected;
  if (path === "/api/registry") return sample.registry;
  if (path === "/api/roles") return [];
  if (path.endsWith("/agents")) return NO_AGENTS;
  if (path === "/api/summaries") return { connected: false, workspaces: {} };
  if (path === "/api/briefings") return { connected: false, briefings: [] };
  if (path.endsWith("/summaries")) return { connected: false, days: [] };
  if (path.endsWith("/chat/conversation")) return { kept: true, turns: [] };
  const id = decodeURIComponent(path.replace("/api/workspaces/", ""));
  return (sample.details as Record<string, unknown>)[id];
}

type Handler = (path: string, init?: RequestInit) => Promise<Response> | undefined;

function serve(handler: Handler): { posts: string[] } {
  const posts: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) => {
      if (init?.method === "POST") posts.push(path);
      return handler(path, init) ?? Promise.resolve(json(basic(path)));
    }),
  );
  return { posts };
}

function withTurn(): Promise<Response> {
  return Promise.resolve(json({ ...KEPT, turns: [TURN] }));
}

function answered(text: string): Promise<Response> {
  return Promise.resolve(json({ model_id: "local-gemma", answer: text, from_sample: false, used: [] }));
}

async function open(name: string) {
  const nav = await screen.findByRole("navigation", { name: "Projects" });
  await userEvent.click(within(nav).getByRole("button", { name: new RegExp(name) }));
  await screen.findByRole("heading", { level: 1, name });
}

async function ask(question: string) {
  await screen.findByRole("option", { name: /Gemma \(local\) · default$/ });
  await userEvent.type(screen.getByLabelText("Message"), `${question}{Enter}`);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a conversation per project", () => {
  it("reads back the conversation going on when a project's chat opens", async () => {
    serve((path) => (path === "/api/workspaces/zaaheen/chat/conversation" ? withTurn() : undefined));
    render(<App />);
    await open("Zaaheen");
    expect(await screen.findByText("How is revenue?")).toBeInTheDocument();
    expect(bubbleOf(screen.getByText(/MRR is up\./))).toHaveTextContent(SAMPLE_NOTE);
    await open("Eva");
    expect(screen.queryByText("How is revenue?")).not.toBeInTheDocument(); // Eva's chat is Eva's own
  });

  it("keeps each project's conversation when switching away and back", async () => {
    serve((path) => (path.endsWith("/chat") ? answered("All well.") : undefined));
    render(<App />);
    await open("Zaaheen");
    await ask("Only about Zaaheen");
    expect(await screen.findByText("All well.")).toBeInTheDocument();
    await open("Sandoq Kin");
    expect(screen.queryByText("Only about Zaaheen")).not.toBeInTheDocument();
    await open("Zaaheen");
    expect(screen.getByText("Only about Zaaheen")).toBeInTheDocument();
    expect(screen.getByText("All well.")).toBeInTheDocument();
  });

  it("lets another project ask while one answer is coming, and the first answer is there on return", async () => {
    let finish: (response: Response) => void = () => undefined;
    serve((path) => {
      if (path === "/api/workspaces/zaaheen/chat")
        return new Promise<Response>((resolve) => {
          finish = resolve;
        });
      if (path === "/api/workspaces/eva/chat") return answered("Eva is fine.");
      return undefined;
    });
    render(<App />);
    await open("Zaaheen");
    await ask("Slow question");
    expect(screen.getByText("Thinking…")).toBeInTheDocument();
    await open("Eva");
    await ask("Quick question");
    expect(await screen.findByText("Eva is fine.")).toBeInTheDocument();
    finish(json({ model_id: "local-gemma", answer: "The slow answer.", from_sample: false, used: [] }));
    await open("Zaaheen");
    expect(await screen.findByText("The slow answer.")).toBeInTheDocument();
    expect(screen.queryByText("Thinking…")).not.toBeInTheDocument();
  });

  it("starts a new chat: the server ends the conversation and this chat clears", async () => {
    const { posts } = serve((path) => {
      if (path === "/api/workspaces/zaaheen/chat/conversation") return withTurn();
      if (path.endsWith("/chat/new")) return Promise.resolve(json({ ended: true }));
      return undefined;
    });
    render(<App />);
    await open("Zaaheen");
    await screen.findByText("How is revenue?");
    await userEvent.click(screen.getByRole("button", { name: "New chat" }));
    await waitFor(() => {
      expect(screen.queryByText("How is revenue?")).not.toBeInTheDocument();
    });
    expect(posts).toContain("/api/workspaces/zaaheen/chat/new");
    expect(screen.getByRole("button", { name: "New chat" })).toBeDisabled(); // nothing to end now
  });

  it("keeps the conversation and says so when a new chat cannot be started", async () => {
    serve((path) => {
      if (path === "/api/chat/conversation") return Promise.resolve(json({ kept: true, turns: [TURN] }));
      if (path === "/api/chat/new") return Promise.resolve(json({ detail: "chat.store_unavailable" }, 503));
      return undefined;
    });
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "New chat" }));
    expect(await screen.findByText(NEW_FAILED)).toBeInTheDocument();
    expect(screen.getByText("How is revenue?")).toBeInTheDocument();
  });

  it("still answers when the earlier conversation cannot be loaded", async () => {
    serve((path) => {
      if (path === "/api/chat/conversation") return Promise.resolve(json({ detail: "chat.record_unreadable" }, 503));
      if (path === "/api/chat") return answered("Still here.");
      return undefined;
    });
    render(<App />);
    expect(await screen.findByText(LOAD_FAILED)).toBeInTheDocument();
    await ask("Anyone there?");
    expect(await screen.findByText("Still here.")).toBeInTheDocument();
  });

  it("stops an answer: the server drops the question and the chat says it was stopped", async () => {
    let finish: (response: Response) => void = () => undefined;
    const { posts } = serve((path) => {
      if (path === "/api/workspaces/zaaheen/chat")
        return new Promise<Response>((resolve) => {
          finish = resolve;
        });
      if (path === "/api/workspaces/zaaheen/chat/stop") {
        finish(json({ detail: "chat.stopped" }, 409)); // the server's answer to the dropped question
        return Promise.resolve(json({ stopped: 1 }));
      }
      return undefined;
    });
    render(<App />);
    await open("Zaaheen");
    await ask("A long question");
    expect(screen.queryByRole("button", { name: "Send" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(await screen.findByText("Stopped. Nothing from this question was kept.")).toBeInTheDocument();
    expect(posts).toContain("/api/workspaces/zaaheen/chat/stop");
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument(); // ready for the next question
  });

  it("keeps New chat on while the model is thinking: it stops the question, then starts afresh", async () => {
    let finish: (response: Response) => void = () => undefined;
    const { posts } = serve((path) => {
      if (path === "/api/workspaces/zaaheen/chat")
        return new Promise<Response>((resolve) => {
          finish = resolve;
        });
      if (path.endsWith("/chat/stop")) return Promise.resolve(json({ stopped: 1 }));
      if (path.endsWith("/chat/new")) return Promise.resolve(json({ ended: true }));
      return undefined;
    });
    render(<App />);
    await open("Zaaheen");
    await ask("A long question");
    const fresh = screen.getByRole("button", { name: "New chat" });
    expect(fresh).toBeEnabled();
    await userEvent.click(fresh);
    await waitFor(() => {
      expect(screen.queryByText("A long question")).not.toBeInTheDocument();
    });
    expect(posts.filter((p) => p.startsWith("/api/workspaces/zaaheen/chat/"))).toEqual([
      "/api/workspaces/zaaheen/chat/stop",
      "/api/workspaces/zaaheen/chat/new",
    ]);
    finish(json({ model_id: "local-gemma", answer: "A late answer.", from_sample: false, used: [] }));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByText("A late answer.")).not.toBeInTheDocument(); // never shown in the new chat
  });

  it("says so when a question could not be stopped, and keeps waiting for it", async () => {
    serve((path) => {
      if (path === "/api/workspaces/zaaheen/chat") return new Promise<Response>(() => undefined);
      if (path.endsWith("/chat/stop")) return Promise.resolve(json({ detail: "x" }, 500));
      return undefined;
    });
    render(<App />);
    await open("Zaaheen");
    await ask("A long question");
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(await screen.findByText(STOP_FAILED)).toBeInTheDocument();
  });

  it("keeps New chat off while the chat is empty", async () => {
    serve(() => undefined);
    render(<App />);
    expect(await screen.findByRole("button", { name: "New chat" })).toBeDisabled();
  });
});

describe("the chat store", () => {
  it("starts afresh after 3 idle hours, as the server does", async () => {
    let now = Date.parse("2026-12-01T09:00:00Z");
    serve((path) => (path === "/api/chat/conversation" ? withTurn() : undefined));
    const threads = new ChatThreads(() => now);
    threads.open(null);
    await waitFor(() => {
      expect(threads.get(null).messages).toHaveLength(2);
    });
    now += IDLE_MS;
    threads.send(null, "Next morning", () => Promise.resolve("Fresh answer."));
    await waitFor(() => {
      expect(threads.get(null).waiting).toBe(false);
    });
    expect(threads.get(null).messages.map((m) => m.text)).toEqual(["Next morning", "Fresh answer."]);
    expect(threads.get(null).note).toBe(IDLE_ENDED);
  });

  it("never brings old turns back when New chat beats the read-back", async () => {
    let load: (response: Response) => void = () => undefined;
    serve((path) => {
      if (path === "/api/chat/conversation")
        return new Promise<Response>((resolve) => {
          load = resolve;
        });
      if (path === "/api/chat/new") return Promise.resolve(json({ ended: true }));
      return undefined;
    });
    const threads = new ChatThreads();
    threads.open(null);
    await threads.newChat(null);
    load(json({ kept: true, turns: [TURN] }));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(threads.get(null).messages).toEqual([]);
  });

  it("puts a question asked while loading after the earlier turns", async () => {
    let load: (response: Response) => void = () => undefined;
    serve((path) =>
      path === "/api/chat/conversation"
        ? new Promise<Response>((resolve) => {
            load = resolve;
          })
        : undefined,
    );
    const threads = new ChatThreads();
    threads.open(null);
    threads.say(null, "Early", "Not connected.");
    load(json({ kept: true, turns: [TURN] }));
    await waitFor(() => {
      expect(threads.get(null).loading).toBe(false);
    });
    expect(threads.get(null).messages.map((m) => m.text)).toEqual([
      "How is revenue?",
      `MRR is up.\n\n${SAMPLE_NOTE}`,
      "Early",
      "Not connected.",
    ]);
  });

  it("reads each chat back only once", async () => {
    const { posts } = serve(() => undefined);
    const threads = new ChatThreads();
    threads.open("zaaheen");
    threads.open("zaaheen");
    await waitFor(() => {
      expect(threads.get("zaaheen").loading).toBe(false);
    });
    const reads = vi.mocked(fetch).mock.calls.filter(([path]) => path === "/api/workspaces/zaaheen/chat/conversation");
    expect(reads).toHaveLength(1);
    expect(posts).toEqual([]);
  });
});
