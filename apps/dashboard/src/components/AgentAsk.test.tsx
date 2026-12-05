import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentAnswers, AgentOut } from "../api";
import { AgentAsk } from "./AgentAsk";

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
const answered: AgentAnswers = {
  working: false,
  runs: [
    {
      run_id: "22222222-2222-4333-8444-555555555555",
      started_at: "2026-12-02T09:00:00Z",
      outcome: "ok",
      code: null,
      answers: [
        {
          title: "Two status pages",
          body: "Upptime [1] and <b>Cachet</b> [2].",
          sources: ["https://github.com/upptime/upptime", "https://github.com/cachethq/cachet"],
          untrusted: true,
        },
      ],
    },
    {
      run_id: "33333333-2222-4333-8444-555555555555",
      started_at: "2026-12-02T08:00:00Z",
      outcome: "could_not_run",
      code: "loop.unseen_source",
      answers: [],
    },
  ],
};

function serve(answers: AgentAnswers[], ask: [number, unknown] = [202, { verdict: "ask.started" }]) {
  const queue = [...answers];
  const fetch = vi.fn((_path: string, init?: RequestInit) => {
    if (init?.method === "POST") return Promise.resolve(new Response(JSON.stringify(ask[1]), { status: ask[0] }));
    const next = queue.length > 1 ? queue.shift() : queue[0];
    return Promise.resolve(new Response(JSON.stringify(next), { status: 200 }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("asking an agent", () => {
  it("shows its answers as plain text, sources not as links, and how a failed run ended", async () => {
    serve([answered]);
    render(<AgentAsk slug="eva" agent={agent} />);
    expect(await screen.findByText("Two status pages")).toBeInTheDocument();
    expect(screen.getByText("Upptime [1] and <b>Cachet</b> [2].")).toBeInTheDocument();
    const heading = screen.getByText("Sources (plain text for safety, not clickable)");
    // Numbered in evidence order, so [n] in the answer is the n-th line here.
    const list = heading.nextElementSibling as HTMLElement;
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "[1] https://github.com/upptime/upptime",
      "[2] https://github.com/cachethq/cachet",
    ]);
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(document.querySelector("a")).toBeNull();
    expect(screen.getByText(/cited a link it never read/)).toBeInTheDocument();
    expect(screen.getByText(/Check before relying on it/)).toBeInTheDocument();
  });

  it("asks with the typed task, then says it is working", async () => {
    const fetch = serve([{ working: false, runs: [] }, { working: true, runs: [] }]);
    render(<AgentAsk slug="eva" agent={agent} />);
    const ask = await screen.findByRole("button", { name: "Send task" });
    expect(ask).toBeDisabled(); // nothing typed yet
    await userEvent.type(screen.getByLabelText("Ask Research & Competitors to…"), "  Find status pages.  ");
    await userEvent.click(ask);
    expect(await screen.findByRole("status")).toHaveTextContent("Working on it");
    const asked = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(
      ([, init]) => init?.method === "POST",
    );
    expect(asked?.[0]).toBe(`${PATH}/ask`);
    expect(JSON.parse(asked?.[1]?.body as string)).toEqual({ task: "Find status pages." });
    // One task at a time: even with a new task typed, Ask stays off while it works.
    await userEvent.type(screen.getByLabelText("Ask Research & Competitors to…"), "And another.");
    expect(screen.getByRole("button", { name: "Send task" })).toBeDisabled();
  });

  it("says in words why an ask was refused", async () => {
    serve([{ working: false, runs: [] }], [409, { detail: "run.agent_off" }]);
    render(<AgentAsk slug="eva" agent={agent} />);
    await userEvent.type(await screen.findByLabelText(/Ask Research/), "Look.");
    await userEvent.click(screen.getByRole("button", { name: "Send task" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Switch this agent on first.");
  });

  it("looks again while it works, and shows the answer when it comes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serve([{ working: true, runs: [] }, answered]);
    render(<AgentAsk slug="eva" agent={agent} />);
    expect(await screen.findByRole("status")).toHaveTextContent("Working on it");
    await vi.advanceTimersByTimeAsync(5000);
    expect(await screen.findByText("Two status pages")).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });
});
