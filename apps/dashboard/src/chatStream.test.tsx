import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api, type ModelChoice } from "./api";
import { ChatThreads, STOPPING, THINKING } from "./chatThreads";
import { ChatPanel } from "./components/ChatPanel";

// The chat's answer as it is written (streamed chat): the words grow as the server sends them, Stop still
// works part way, and the checked answer the server ends with replaces the words streamed before it.

const MODELS: ModelChoice[] = [
  {
    id: "local-gemma",
    label: "Gemma (local)",
    where: "local",
    available: true,
    default: true,
    note: "On this laptop.",
    provider: null,
    needs_key: false,
    needs_notice: false,
  },
];

const ANSWER = { model_id: "local-gemma", answer: "MRR is up 4% this week.", from_sample: false, used: [] };

// A response whose events the test sends one by one, as the server would while the model writes.
function wire() {
  let controller: ReadableStreamDefaultController<Uint8Array> | undefined;
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
  });
  const encoder = new TextEncoder();
  const raw = (text: string) => {
    controller?.enqueue(encoder.encode(text));
  };
  return {
    response: new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
    raw,
    send: (event: string, data: unknown) => {
      raw(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
    },
    close: () => {
      controller?.close();
    },
  };
}

type Wire = ReturnType<typeof wire>;

function serve(stream: Wire): { posts: string[]; accepts: (string | null)[] } {
  const posts: string[] = [];
  const accepts: (string | null)[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        posts.push(path);
        accepts.push(new Headers(init.headers).get("Accept"));
      }
      if (path === "/api/chat") return Promise.resolve(stream.response);
      if (path === "/api/chat/stop") return Promise.resolve(new Response(JSON.stringify({ stopped: 1 })));
      return Promise.resolve(new Response(JSON.stringify({ kept: true, turns: [] })));
    }),
  );
  return { posts, accepts };
}

async function ask(question: string) {
  render(<ChatPanel models={MODELS} projectId={null} projectName={null} threads={new ChatThreads()} />);
  await userEvent.type(screen.getByLabelText("Message"), `${question}{Enter}`);
}

// The answer's bubble: the last message of Agent Zaaheen.
function answer(): HTMLElement {
  const all = screen.getAllByText("Agent Zaaheen:");
  const last = all.at(-1);
  if (last === undefined) throw new Error("no answer bubble");
  return last.parentElement ?? last;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("a streamed answer", () => {
  it("grows word by word, then shows the checked answer the server ends with", async () => {
    const stream = wire();
    const { accepts } = serve(stream);
    await ask("How is revenue?");
    expect(accepts[0]).toContain("text/event-stream");
    expect(answer()).toHaveTextContent(THINKING);
    await act(async () => {
      stream.send("start", { model_id: "local-gemma", chat: "board" });
      stream.raw(": still working\n\n");
      stream.send("delta", { text: "MRR " });
      await Promise.resolve();
    });
    expect(await screen.findByText("MRR", { exact: false })).toBeInTheDocument();
    expect(answer()).toHaveAttribute("aria-busy", "true");
    expect(answer()).not.toHaveClass("animate-pulse"); // words being written are not greyed out
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
    await act(async () => {
      // One event split over two reads, as a network may deliver it.
      stream.raw('event: delta\ndata: {"te');
      await Promise.resolve();
      stream.raw('xt":"is up."}\n\n');
      await Promise.resolve();
    });
    expect(await screen.findByText(/MRR is up\.$/)).toBeInTheDocument();
    const open = {
      kind: "connect.open",
      says: "Open the Connect screen for Example Pay in Shop. You type any key there.",
      screen: "connect",
      project: "shop",
      connector: "examplepay",
    };
    await act(async () => {
      stream.send("done", { ...ANSWER, opens: [open] });
      stream.close();
      await Promise.resolve();
    });
    expect(await screen.findByText(/MRR is up 4% this week\./)).toBeInTheDocument();
    expect(screen.queryByText(/MRR is up\.$/)).toBeNull();
    // The cards of the answer come with done, exactly as with the plain answer (ADR-SEC-021).
    expect(screen.getByRole("group", { name: "Agent Zaaheen offers a screen" })).toHaveTextContent(open.says);
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument();
  });

  it("takes back words that were not the answer (the model asked for a tool)", async () => {
    const stream = wire();
    serve(stream);
    await ask("How is revenue?");
    await act(async () => {
      stream.send("delta", { text: "Let me check." });
      await Promise.resolve();
    });
    expect(await screen.findByText(/Let me check\./)).toBeInTheDocument();
    await act(async () => {
      stream.send("reset", {});
      await Promise.resolve();
    });
    expect(await screen.findByText(new RegExp(THINKING))).toBeInTheDocument();
    expect(screen.queryByText(/Let me check\./)).toBeNull();
  });

  it("stops part way: words still arriving are not shown, and it says nothing was kept", async () => {
    const stream = wire();
    const { posts } = serve(stream);
    await ask("How is revenue?");
    await act(async () => {
      stream.send("delta", { text: "Half an " });
      await Promise.resolve();
    });
    expect(await screen.findByText(/Half an/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(posts).toContain("/api/chat/stop");
    expect(await screen.findByText(new RegExp(STOPPING))).toBeInTheDocument();
    await act(async () => {
      stream.send("delta", { text: "answer" });
      await Promise.resolve();
    });
    expect(screen.queryByText(/Half an answer/)).toBeNull();
    await act(async () => {
      stream.send("error", { code: "chat.stopped", status: 409 });
      stream.close();
      await Promise.resolve();
    });
    expect(await screen.findByText(/Stopped\. Nothing from this question was kept\./)).toBeInTheDocument();
  });

  it("shows an error the stream ends with in the same words as before", async () => {
    const stream = wire();
    serve(stream);
    await ask("How is revenue?");
    await act(async () => {
      stream.send("delta", { text: "Revenue" });
      stream.send("error", { code: "model.declined", status: 409 });
      stream.close();
      await Promise.resolve();
    });
    expect(await screen.findByText(/declined to answer this one/)).toBeInTheDocument();
    expect(screen.queryByText(/^Revenue$/)).toBeNull();
  });
});

describe("api.askStream", () => {
  it("fails when the stream ends with no answer, and reads a refusal before the stream", async () => {
    const cut = wire();
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(cut.response)),
    );
    const seen: string[] = [];
    const asked = api.askStream(null, "local-gemma", "How is revenue?", (text) => seen.push(text));
    cut.send("delta", { text: "Cut " });
    cut.raw("event: delta\ndata: not json\n\n");
    cut.close();
    await expect(asked).rejects.toMatchObject({ status: null, code: null });
    expect(seen).toEqual(["Cut "]);

    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: "chat.key_in_question" }), { status: 422 }))),
    );
    const refused = api.askStream("zaaheen", "local-gemma", "a key", () => undefined);
    await expect(refused).rejects.toBeInstanceOf(ApiError);
    await expect(refused).rejects.toMatchObject({ status: 422, code: "chat.key_in_question" });
  });

  it("reads a server that answers in one JSON the plain way", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(JSON.stringify(ANSWER), { status: 200 }))),
    );
    const seen: string[] = [];
    expect(await api.askStream(null, "local-gemma", "How is revenue?", (text) => seen.push(text))).toEqual({
      ...ANSWER,
      asks: [],
      done: [],
      opens: [],
    });
    expect(seen).toEqual([]);
  });

  it("refuses a done answer that breaks the contract", async () => {
    const stream = wire();
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(stream.response)),
    );
    const asked = api.askStream(null, "local-gemma", "How is revenue?", () => undefined);
    stream.send("done", { answer: "" });
    stream.close();
    await expect(asked).rejects.toMatchObject({ status: null });
  });
});
