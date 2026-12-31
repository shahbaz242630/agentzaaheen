import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentOut, AgentTask, AgentTasks } from "../api";
import { AgentTaskBox, SEEN_EVENT } from "./AgentTasks";

const AGENT_ID = "11111111-2222-4333-8444-555555555555";
const PATH = `/api/workspaces/eva/agents/${AGENT_ID}`;
const agent: AgentOut = {
  id: AGENT_ID,
  role_id: "research-competitors",
  title: "Research & Competitors",
  enabled: true,
  model: "local-gemma",
  cap_minor: 500,
  spent_minor: 0,
  newer_version: false,
  tools: [],
};
const base = {
  asked_at: "2026-12-12T08:00:00Z",
  started_at: null,
  finished_at: null,
  outcome: null,
  code: null,
  seen: false,
  answers: [],
};
const finished: AgentTask = {
  ...base,
  task_id: "22222222-2222-4333-8444-555555555555",
  task: "Find open-source status pages.",
  state: "finished",
  started_at: "2026-12-12T08:00:01Z",
  finished_at: "2026-12-12T08:02:00Z",
  outcome: "ok",
  answers: [
    {
      title: "Two status pages",
      body: "Upptime [1] and <b>Cachet</b> [2].",
      sources: ["https://github.com/upptime/upptime", "https://github.com/cachethq/cachet"],
      untrusted: true,
    },
  ],
};
const failed: AgentTask = {
  ...base,
  task_id: "33333333-2222-4333-8444-555555555555",
  task: "Look again.",
  state: "failed",
  finished_at: "2026-12-12T08:03:00Z",
  code: "task.interrupted",
  seen: true,
};
const queued: AgentTask = { ...base, task_id: "44444444-2222-4333-8444-555555555555", task: "Next one.", state: "queued" };

function serve(pages: AgentTasks[], ask: [number, unknown] = [202, { verdict: "ask.started", task_id: queued.task_id }]) {
  const queue = [...pages];
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    if (init?.method === "POST" && path.endsWith("/ask")) {
      return Promise.resolve(new Response(JSON.stringify(ask[1]), { status: ask[0] }));
    }
    if (init?.method === "POST") return Promise.resolve(new Response(JSON.stringify({ marked: 1 }), { status: 200 }));
    const next = queue.length > 1 ? queue.shift() : queue[0];
    return Promise.resolve(new Response(JSON.stringify(next), { status: 200 }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posts(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][])
    .filter(([, init]) => init?.method === "POST")
    .map(([path, init]) => ({ path, body: JSON.parse(init?.body as string) as unknown }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("an agent's tasks", () => {
  it("shows each task with its answers as plain text, sources not as links, and why one did not finish", async () => {
    serve([{ connected: true, tasks: [finished, failed] }]);
    render(<AgentTaskBox slug="eva" agent={agent} />);
    expect(await screen.findByText("Two status pages")).toBeInTheDocument();
    expect(screen.getByText("Find open-source status pages.")).toBeInTheDocument();
    expect(screen.getByText("Upptime [1] and <b>Cachet</b> [2].")).toBeInTheDocument();
    const heading = screen.getByText("Sources (plain text for safety, not clickable)");
    const list = heading.nextElementSibling as HTMLElement;
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "[1] https://github.com/upptime/upptime",
      "[2] https://github.com/cachethq/cachet",
    ]);
    expect(document.querySelector("a")).toBeNull();
    expect(screen.getByText(/Untrusted:/)).toBeInTheDocument();
    expect(screen.getByText("Could not finish")).toBeInTheDocument();
    expect(screen.getByText(/The dashboard stopped while it worked/)).toBeInTheDocument();
  });

  it("says why a task's answers kept being refused, from its last refusal when it has one", async () => {
    const marked = { ...failed, task_id: "55555555-2222-4333-8444-555555555555", task: "Marked.", code: "run.needs_a_look.loop.bad_marker" };
    const other = { ...failed, task_id: "66666666-2222-4333-8444-555555555555", task: "Other.", code: "run.needs_a_look.loop.made_up" };
    serve([{ connected: true, tasks: [marked, other] }]);
    render(<AgentTaskBox slug="eva" agent={agent} />);
    expect(await screen.findByText(/Its source numbers did not match the links it listed/)).toBeInTheDocument();
    expect(screen.getByText(/It kept answering in the wrong shape/)).toBeInTheDocument();
  });

  it("says a scheduled task found nothing new, not that it gave no answer", async () => {
    serve([{ connected: true, tasks: [{ ...finished, answers: [], outcome: "nothing_found", code: "run.nothing_new" }] }]);
    render(<AgentTaskBox slug="eva" agent={agent} />);
    expect(await screen.findByText(/It found the same as in its last finding/)).toBeInTheDocument();
    expect(screen.queryByText(/No answer/)).toBeNull();
  });

  it("shows bold and lists in an answer as formatting, and its sources and links as plain text", async () => {
    const body = "**Two** good ones [1]:\n- **Upptime**\n- Cachet, see [docs](https://a.example)";
    const answers = [{ title: "Status pages", body, sources: ["https://a.example/**x**"], untrusted: true }];
    serve([{ connected: true, tasks: [{ ...finished, answers }] }]);
    const { container } = render(<AgentTaskBox slug="eva" agent={agent} />);
    expect((await screen.findByText("Upptime")).tagName).toBe("STRONG");
    expect(screen.getByText("Two").tagName).toBe("STRONG");
    expect(screen.getByText("Upptime").closest("ul > li")).not.toBeNull();
    expect(screen.getByText("[1] https://a.example/**x**")).toBeInTheDocument();
    expect(container.querySelector("a")).toBeNull();
  });

  it("shows a declined task as declined in plain words, not as a failure", async () => {
    const turnedDown: AgentTask = {
      ...finished,
      task_id: "77777777-2222-4333-8444-555555555555",
      task: "Write a welcome email.",
      outcome: "declined",
      answers: [{ title: "Declined: not my job", body: "The content writer should do it.", sources: [], untrusted: true }],
    };
    serve([{ connected: true, tasks: [turnedDown, finished] }]);
    render(<AgentTaskBox slug="eva" agent={agent} />);
    expect(await screen.findByText("Declined: not this agent's job")).toBeInTheDocument();
    expect(screen.getByText(/It said this task is outside its job card/)).toBeInTheDocument();
    expect(screen.getByText("The content writer should do it.")).toBeInTheDocument();
    expect(screen.getByText("Finished")).toBeInTheDocument(); // the other task, answered as usual
    expect(screen.queryByText("Could not finish")).toBeNull();
    expect(screen.getAllByText(/outside its job card/)).toHaveLength(1);
  });

  it.each([
    ["task.not_connected.payments", /Connect a payment service, and it starts by itself/],
    ["task.not_connected.github.payments.supabase", /Connect GitHub, a payment service or Supabase, and it starts/],
    ["task.not_connected", /Nothing this agent's job needs is available here/],
  ])("says what to connect for a scheduled task that had nothing to work on (%s)", async (code, words) => {
    const waiting: AgentTask = { ...finished, outcome: "not_connected", code, answers: [] };
    serve([{ connected: true, tasks: [waiting] }]);
    render(<AgentTaskBox slug="eva" agent={agent} />);
    expect(await screen.findByText("Waiting for a connection")).toBeInTheDocument();
    expect(screen.getByText(words)).toBeInTheDocument();
    expect(screen.queryByText("Finished")).toBeNull();
    expect(screen.queryByText(/No answer/)).toBeNull();
  });

  it("marks the ended tasks shown here as seen, so the bell looks again", async () => {
    const fetch = serve([{ connected: true, tasks: [finished, failed] }]);
    const told = vi.fn();
    window.addEventListener(SEEN_EVENT, told);
    render(<AgentTaskBox slug="eva" agent={agent} />);
    await screen.findByText("Two status pages");
    await waitFor(() => {
      expect(told).toHaveBeenCalled();
    });
    window.removeEventListener(SEEN_EVENT, told);
    // Only the one not seen yet (the failed one was seen before).
    expect(posts(fetch)).toEqual([{ path: "/api/workspaces/eva/tasks/seen", body: { task_ids: [finished.task_id] } }]);
  });

  it("sends a task, says it works in the background, and shows it waiting its turn", async () => {
    const fetch = serve([
      { connected: true, tasks: [] },
      { connected: true, tasks: [queued] },
    ]);
    render(<AgentTaskBox slug="eva" agent={agent} pollMs={60_000} />);
    expect(await screen.findByText("No tasks yet. Give it one above.")).toBeInTheDocument();
    const send = screen.getByRole("button", { name: "Send task" });
    expect(send).toBeDisabled();
    await userEvent.type(screen.getByRole("textbox", { name: "Give Research & Competitors a task" }), "  Next one.  ");
    await userEvent.click(send);
    expect(await screen.findByText(/has the task\. You can close this page/)).toBeInTheDocument();
    expect(await screen.findByText("Waiting its turn")).toBeInTheDocument();
    expect(posts(fetch)).toEqual([{ path: `${PATH}/ask`, body: { task: "Next one." } }]);
    expect(screen.getByRole("textbox", { name: "Give Research & Competitors a task" })).toHaveValue("");
  });

  it("says plainly why a task was refused", async () => {
    serve([{ connected: true, tasks: [] }], [409, { detail: "ask.busy" }]);
    render(<AgentTaskBox slug="eva" agent={agent} />);
    await userEvent.type(await screen.findByRole("textbox", { name: "Give Research & Competitors a task" }), "Again");
    await userEvent.click(screen.getByRole("button", { name: "Send task" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already has 5 tasks waiting");
  });

  it("looks again while a task waits or runs, and stops once it ended", async () => {
    const running: AgentTask = { ...queued, state: "running", started_at: "2026-12-12T08:00:01Z" };
    const fetch = serve([
      { connected: true, tasks: [running] },
      { connected: true, tasks: [{ ...finished, task_id: running.task_id, task: running.task }] },
    ]);
    render(<AgentTaskBox slug="eva" agent={agent} pollMs={20} />);
    expect(await screen.findByText("Working on it")).toBeInTheDocument();
    expect(await screen.findByText("Two status pages")).toBeInTheDocument();
    const reads = () => fetch.mock.calls.filter(([, init]) => init?.method !== "POST").length;
    const after = reads();
    await new Promise((done) => setTimeout(done, 80));
    expect(reads()).toBe(after);
  });

  it("without the database says how to get tasks", async () => {
    serve([{ connected: false, tasks: [] }]);
    render(<AgentTaskBox slug="eva" agent={agent} />);
    expect(await screen.findByText(/Tasks need the database/)).toBeInTheDocument();
  });

  it("says the tasks could not be loaded when the read failed, never that the database is missing", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    render(<AgentTaskBox slug="eva" agent={agent} />);
    expect(await screen.findByText("The tasks could not be loaded.")).toBeInTheDocument();
    expect(screen.queryByText(/Tasks need the database/)).toBeNull();
    expect(screen.queryByText(/sign-in/)).toBeNull();
  });

  it("says tasks need the database when the refusal itself says so", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: "ask.not_connected" }), { status: 409 }))),
    );
    render(<AgentTaskBox slug="eva" agent={agent} />);
    expect(await screen.findByText(/Tasks need the database/)).toBeInTheDocument();
  });

  it("keeps the tasks on screen when a later read fails", async () => {
    const reads = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ connected: true, tasks: [queued] })))
      .mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", reads);
    render(<AgentTaskBox slug="eva" agent={agent} pollMs={20} />);
    expect(await screen.findByText("Waiting its turn")).toBeInTheDocument();
    await waitFor(() => {
      expect(reads.mock.calls.length).toBeGreaterThan(2);
    });
    expect(screen.getByText("Waiting its turn")).toBeInTheDocument();
    expect(screen.queryByText("The tasks could not be loaded.")).toBeNull();
  });
});
