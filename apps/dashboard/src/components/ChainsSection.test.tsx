import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentOut, ChainOut, ChainsOut } from "../api";
import { ChainsSection } from "./ChainsSection";

// Made-up agents and chains only.
const agent = (n: number, title: string): AgentOut => ({
  id: `${String(n).repeat(8)}-2222-4333-8444-555555555555`,
  role_id: title.toLowerCase(),
  title,
  enabled: true,
  model: "local-gemma",
  cap_minor: 500,
  spent_minor: 0,
  newer_version: false,
  tools: [],
});
const RESEARCHER = agent(1, "Researcher");
const WRITER = agent(2, "Writer");
const REVIEWER = agent(3, "Reviewer");
const AGENTS = [RESEARCHER, WRITER, REVIEWER];
const CHAIN_ID = "99999999-2222-4333-8444-555555555555";
const TASK_ID = "88888888-2222-4333-8444-555555555555";
const BASE = "/api/workspaces/eva/chains";
const CHAIN_PATH = `${BASE}/${CHAIN_ID}`;
const SIGNED = { id: "cred", response: { signature: "sig" } };
const step = (a: AgentOut) => ({ agent_id: a.id, title: a.title });
const NEWS: ChainOut = {
  id: CHAIN_ID,
  name: "Morning news",
  task: "Find three stories about gardening.",
  steps: [step(RESEARCHER), step(WRITER), step(REVIEWER)],
  state: "on",
  last_run: null,
  schedule: null,
  last_review: null,
};
const MAY_ALL = { may_run: true, may_pause: true, may_change: true };
const list = (...chains: ChainOut[]): ChainsOut => ({ connected: true, chains, zone: "Asia/Dubai", ...MAY_ALL });

type Route = [status: number, body: unknown];

// A pretend server: a GET answers the chains as they stand; each POST, PATCH or PUT answers the next reply queued
// for its path (and a 200 list becomes what later GETs answer).
function serve(start: ChainsOut, replies: Record<string, Route[]> = {}) {
  let now = start;
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    if (init?.method === undefined || init.method === "GET") {
      return Promise.resolve(new Response(JSON.stringify(now), { status: 200 }));
    }
    const [status, body] = replies[`${init.method} ${path}`]?.shift() ?? [404, { detail: "nope" }];
    if (status === 200 && typeof body === "object" && body !== null && "chains" in body) now = body as ChainsOut;
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function sent(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][])
    .filter(([, init]) => init?.method === "POST" || init?.method === "PATCH" || init?.method === "PUT")
    .map(([path, init]) => ({
      call: `${init?.method ?? ""} ${path}`,
      body: JSON.parse(init?.body as string) as Record<string, unknown>,
    }));
}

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

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const minutesAgo = (m: number) => new Date(Date.now() - m * 60_000).toISOString();

describe("the Chains section", () => {
  it("lists each chain with its steps, state and last run", async () => {
    serve(
      list(
        NEWS,
        { ...NEWS, id: "77777777-2222-4333-8444-555555555555", name: "Weekly digest", state: "paused",
          last_run: { state: "running", step: 2, at: minutesAgo(5) } },
        { ...NEWS, id: "66666666-2222-4333-8444-555555555555", name: "Draft check",
          last_run: { state: "stopped", step: 2, at: minutesAgo(120) } },
        { ...NEWS, id: "55555555-2222-4333-8444-555555555555", name: "Evening news",
          last_run: { state: "finished", step: 3, at: minutesAgo(0) } },
      ), // prettier-ignore
    );
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    const rows = within(await screen.findByRole("list", { name: "Chains in this project" })).getAllByRole("listitem");
    expect(rows).toHaveLength(4);
    const [news, weekly, draft, evening] = rows as [HTMLElement, HTMLElement, HTMLElement, HTMLElement];
    expect(within(news).getByText("Researcher → Writer → Reviewer")).toBeInTheDocument();
    expect(within(news).getByText("On")).toBeInTheDocument();
    expect(within(news).getByText("Never run")).toBeInTheDocument();
    expect(within(news).getByText("Find three stories about gardening.")).toBeInTheDocument();
    expect(within(news).getByRole("button", { name: "Run now: Morning news" })).toBeInTheDocument();
    expect(within(news).getByRole("button", { name: "Pause: Morning news" })).toBeInTheDocument();
    expect(within(weekly).getByText("Paused")).toBeInTheDocument();
    expect(within(weekly).getByText("Last run: running at step 2 · 5 min ago")).toBeInTheDocument();
    expect(within(weekly).queryByRole("button", { name: /Run now/ })).not.toBeInTheDocument();
    expect(within(weekly).getByRole("button", { name: "Resume: Weekly digest" })).toBeInTheDocument();
    expect(within(draft).getByText("Last run: stopped at step 2 · 2 h ago")).toBeInTheDocument();
    expect(within(evening).getByText("Last run: finished · just now")).toBeInTheDocument();
  });

  it("shows the Board reviewer's last note in one line, as plain text, with the decision if there is one", async () => {
    const review = {
      verdict: "ready" as const,
      summary: "Three short stories, <b>well sourced</b>.",
      points: ["Check the second date."],
      skipped: null,
      reason: null,
      model: "claude-sonnet-5-5",
      cost_usd: "0.0123",
      at: minutesAgo(3),
      decision: "accepted" as const,
      decided_by: "user:00000000-0000-4000-8000-000000000001",
      decided_at: minutesAgo(1),
      decided_by_board: false,
      board_reason: null,
    };
    const skipped = {
      ...review,
      verdict: null,
      summary: null,
      points: [],
      skipped: "review.no_model",
      reason: "Not reviewed: no Claude key is saved for the Board reviewer.",
      model: null,
      cost_usd: "0",
      decision: null,
      decided_by: null,
      decided_at: null,
    };
    serve(
      list(
        { ...NEWS, last_review: review },
        { ...NEWS, id: "77777777-2222-4333-8444-555555555555", name: "Weekly digest", last_review: skipped },
        { ...NEWS, id: "66666666-2222-4333-8444-555555555555", name: "Draft check",
          last_review: { ...review, verdict: "do_not_use", summary: null, decision: "set_aside" } },
      ), // prettier-ignore
    );
    const { container } = render(<ChainsSection slug="eva" agents={AGENTS} />);
    const rows = within(await screen.findByRole("list", { name: "Chains in this project" })).getAllByRole("listitem");
    const [news, weekly, draft] = rows as [HTMLElement, HTMLElement, HTMLElement];
    expect(within(news).getByText("Last review: Ready · Accepted — Three short stories, <b>well sourced</b>.")).toBeInTheDocument();
    expect(container.querySelector("b")).toBeNull();
    expect(
      within(weekly).getByText("Last review: Not reviewed: no Claude key is saved for the Board reviewer."),
    ).toBeInTheDocument();
    expect(within(draft).getByText("Last review: Do not use · Set aside")).toBeInTheDocument();
  });

  it("shows no review line before a chain's first finished run", async () => {
    serve(list(NEWS));
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await screen.findByRole("list", { name: "Chains in this project" });
    expect(screen.queryByText(/Last review/)).not.toBeInTheDocument();
  });

  it("shows nothing when the server has no chains store", async () => {
    const fetch = serve({ connected: false, chains: [], zone: null, ...MAY_ALL });
    const { container } = render(<ChainsSection slug="eva" agents={AGENTS} />);
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalled();
    });
    expect(container).toBeEmptyDOMElement();
  });

  it("shows a viewer the chains with no button at all", async () => {
    serve({ ...list(NEWS, { ...NEWS, id: "77777777-2222-4333-8444-555555555555", name: "Weekly", state: "paused" }),
      may_run: false, may_pause: false, may_change: false }); // prettier-ignore
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    const chains = await screen.findByRole("list", { name: "Chains in this project" });
    expect(within(chains).getByText("Morning news")).toBeInTheDocument();
    expect(screen.getAllByText("No schedule")).toHaveLength(2); // the words stay
    expect(screen.queryAllByRole("button")).toEqual([]);
  });

  it("shows a member Run now and Pause only: no signed change", async () => {
    serve({ ...list(NEWS, { ...NEWS, id: "77777777-2222-4333-8444-555555555555", name: "Weekly", state: "paused" }),
      may_change: false }); // prettier-ignore
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    expect(await screen.findByRole("button", { name: "Run now: Morning news" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pause: Morning news" })).toBeInTheDocument();
    for (const name of ["New chain", "Edit: Morning news", "Remove: Morning news", "Resume: Weekly"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.queryByRole("button", { name: /Change the schedule/ })).not.toBeInTheDocument();
  });

  it("while a chain runs, looks again on the poll and tells the page each time; stops once it is idle", async () => {
    const running = list({ ...NEWS, last_run: { state: "running", step: 1, at: minutesAgo(0) } });
    const done = list({ ...NEWS, last_run: { state: "finished", step: 3, at: minutesAgo(0) } });
    const fetch = serve(running);
    const onRefresh = vi.fn();
    render(<ChainsSection slug="eva" agents={AGENTS} pollMs={20} onRefresh={onRefresh} />);
    await screen.findByText(/Last run: running at step 1/);
    await vi.waitFor(() => {
      expect(onRefresh).toHaveBeenCalled();
    });
    fetch.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(done), { status: 200 })));
    expect(await screen.findByText(/Last run: finished/)).toBeInTheDocument();
    const seen = onRefresh.mock.calls.length;
    const asked = fetch.mock.calls.length;
    await new Promise((wait) => setTimeout(wait, 100));
    expect(fetch.mock.calls.length).toBe(asked); // idle: no more looks
    expect(onRefresh.mock.calls.length).toBe(seen);
  });

  it("with fewer than 2 agents gives a hint instead of the form", async () => {
    serve(list());
    render(<ChainsSection slug="eva" agents={[RESEARCHER]} />);
    expect(await screen.findByText(/A chain needs at least 2 agents/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New chain" })).not.toBeInTheDocument();
  });

  it("Run now starts step 1 and says with whom; a refusal is said in words", async () => {
    const fetch = serve(list(NEWS), {
      [`POST ${CHAIN_PATH}/run`]: [
        [202, { verdict: "chain.started", task_id: TASK_ID }],
        [409, { detail: "chain.busy" }],
      ],
    });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "Run now: Morning news" }));
    expect(await screen.findByText("Started: step 1 is with Researcher.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Run now: Morning news" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This chain is running now.");
    expect(sent(fetch).map((s) => s.call)).toEqual([`POST ${CHAIN_PATH}/run`, `POST ${CHAIN_PATH}/run`]);
  });

  it("shows an unknown code itself", async () => {
    serve(list(NEWS), { [`POST ${CHAIN_PATH}/run`]: [[409, { detail: "chain.something_new" }]] });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "Run now: Morning news" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That did not work (chain.something_new).");
  });

  it("Pause never asks Windows Hello", async () => {
    const credentials = windowsHello();
    const fetch = serve(list(NEWS), { [`POST ${CHAIN_PATH}/pause`]: [[200, list({ ...NEWS, state: "paused" })]] });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "Pause: Morning news" }));
    expect(await screen.findByRole("button", { name: "Resume: Morning news" })).toBeInTheDocument();
    expect(screen.getByText("Morning news is paused.")).toBeInTheDocument();
    expect(credentials.get).not.toHaveBeenCalled();
    expect(sent(fetch)).toEqual([{ call: `POST ${CHAIN_PATH}/pause`, body: {} }]);
  });

  it("Resume asks Windows Hello to sign that change, then sends it again signed", async () => {
    const credentials = windowsHello();
    const fetch = serve(list({ ...NEWS, state: "paused" }), {
      [`POST ${CHAIN_PATH}/resume`]: [
        [409, { detail: "chain.needs_passkey" }],
        [200, list(NEWS)],
      ],
      [`POST ${BASE}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "Resume: Morning news" }));
    expect(await screen.findByRole("button", { name: "Run now: Morning news" })).toBeInTheDocument();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(sent(fetch)).toEqual([
      { call: `POST ${CHAIN_PATH}/resume`, body: {} },
      { call: `POST ${BASE}/options`, body: { change: "resume", chain_id: CHAIN_ID } },
      { call: `POST ${CHAIN_PATH}/resume`, body: { credential: SIGNED } },
    ]);
  });

  it("Remove asks first, then Windows Hello", async () => {
    const credentials = windowsHello();
    const fetch = serve(list(NEWS), {
      [`POST ${CHAIN_PATH}/remove`]: [
        [409, { detail: "chain.needs_passkey" }],
        [200, list()],
      ],
      [`POST ${BASE}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "Remove: Morning news" }));
    const ask = screen.getByRole("group", { name: "Remove Morning news?" });
    await userEvent.click(within(ask).getByRole("button", { name: "Keep it" }));
    expect(sent(fetch)).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Remove: Morning news" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove with Windows Hello" }));
    expect(await screen.findByText("No chains yet.")).toBeInTheDocument();
    expect(screen.getByText("Removed Morning news.")).toBeInTheDocument();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(sent(fetch)).toEqual([
      { call: `POST ${CHAIN_PATH}/remove`, body: {} },
      { call: `POST ${BASE}/options`, body: { change: "remove", chain_id: CHAIN_ID } },
      { call: `POST ${CHAIN_PATH}/remove`, body: { credential: SIGNED } },
    ]);
  });

  it("New chain: Save waits for a name, a task and 2 agents; then saves with Windows Hello", async () => {
    const credentials = windowsHello();
    const made = { ...NEWS, steps: [step(WRITER), step(RESEARCHER)] };
    const fetch = serve(list(), {
      [`POST ${BASE}`]: [
        [409, { detail: "chain.needs_passkey" }],
        [200, list(made)],
      ],
      [`POST ${BASE}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "New chain" }));
    const save = screen.getByRole("button", { name: "Save with Windows Hello" });
    expect(save).toBeDisabled();
    expect(screen.getByText("Give the chain a name.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Name"), "Morning news");
    await userEvent.type(screen.getByLabelText("Task for step 1"), "Find three stories about gardening.");
    expect(screen.getByText("Pick at least 2 agents.")).toBeInTheDocument();
    const add = async (title: string) => {
      await userEvent.selectOptions(screen.getByLabelText("Add a step"), title);
      await userEvent.click(screen.getByRole("button", { name: "Add step" }));
    };
    await add("Researcher");
    expect(save).toBeDisabled();
    await add("Writer");
    await userEvent.click(screen.getByRole("button", { name: "Move Writer up" }));
    const order = within(screen.getByRole("list", { name: "Steps" })).getAllByRole("listitem");
    expect(order.map((li) => li.textContent)).toEqual(["1.Writer", "2.Researcher"]);
    await userEvent.clear(screen.getByLabelText("Name"));
    expect(save).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Name"), "Morning news");
    expect(save).toBeEnabled();
    await userEvent.click(save);
    expect(await screen.findByText("Saved Morning news.")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "New chain" })).not.toBeInTheDocument();
    expect(screen.getByText("Writer → Researcher")).toBeInTheDocument();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    const chain = { name: "Morning news", task: "Find three stories about gardening.", steps: [WRITER.id, RESEARCHER.id] };
    expect(sent(fetch)).toEqual([
      { call: `POST ${BASE}`, body: chain },
      { call: `POST ${BASE}/options`, body: { change: "create", chain } },
      { call: `POST ${BASE}`, body: { ...chain, credential: SIGNED } },
    ]);
  });

  it("Edit opens the form filled in and saves the change with Windows Hello", async () => {
    windowsHello();
    const changed = { ...NEWS, name: "Morning digest", steps: [step(RESEARCHER), step(WRITER)] };
    const fetch = serve(list(NEWS), {
      [`PATCH ${CHAIN_PATH}`]: [
        [409, { detail: "chain.needs_passkey" }],
        [200, list(changed)],
      ],
      [`POST ${BASE}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit: Morning news" }));
    const form = screen.getByRole("form", { name: "Change Morning news" });
    expect(within(form).getByLabelText("Name")).toHaveValue("Morning news");
    await userEvent.click(within(form).getByRole("button", { name: "Take Reviewer out" }));
    await userEvent.clear(within(form).getByLabelText("Name"));
    await userEvent.type(within(form).getByLabelText("Name"), "Morning digest");
    await userEvent.click(within(form).getByRole("button", { name: "Save with Windows Hello" }));
    expect(await screen.findByText("Researcher → Writer")).toBeInTheDocument();
    const chain = { name: "Morning digest", task: NEWS.task, steps: [RESEARCHER.id, WRITER.id] };
    expect(sent(fetch)).toEqual([
      { call: `PATCH ${CHAIN_PATH}`, body: chain },
      { call: `POST ${BASE}/options`, body: { change: "edit", chain_id: CHAIN_ID, chain } },
      { call: `PATCH ${CHAIN_PATH}`, body: { ...chain, credential: SIGNED } },
    ]);
  });

  it("says a server refusal of a new chain in words and keeps the form", async () => {
    serve(list(), { [`POST ${BASE}`]: [[409, { detail: "chain.bad_name" }]] });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "New chain" }));
    await userEvent.type(screen.getByLabelText("Name"), "Morning news");
    await userEvent.type(screen.getByLabelText("Task for step 1"), "Find stories.");
    for (const title of ["Researcher", "Writer"]) {
      await userEvent.selectOptions(screen.getByLabelText("Add a step"), title);
      await userEvent.click(screen.getByRole("button", { name: "Add step" }));
    }
    await userEvent.click(screen.getByRole("button", { name: "Save with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A chain's name must be 1 to 80");
    expect(screen.getByRole("form", { name: "New chain" })).toBeInTheDocument();
  });

  it("shows a chain's name and task as plain text, never as HTML", async () => {
    serve(list({ ...NEWS, name: "<b>Bold</b>", task: "<img src=x onerror=alert(1)>" }));
    const { container } = render(<ChainsSection slug="eva" agents={AGENTS} />);
    expect(await screen.findByText("<b>Bold</b>")).toBeInTheDocument();
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(container.querySelector("img, b")).toBeNull();
  });

  it("shows each chain's schedule in the tenant's zone, or that it has none", async () => {
    const weekdays = { time: "06:00", days: ["monday", "tuesday", "wednesday", "thursday", "friday"] } as const;
    serve(
      list(
        { ...NEWS, schedule: { ...weekdays, days: [...weekdays.days] } },
        { ...NEWS, id: "77777777-2222-4333-8444-555555555555", name: "Weekly digest" },
      ),
    );
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    const rows = within(await screen.findByRole("list", { name: "Chains in this project" })).getAllByRole("listitem");
    const [news, weekly] = rows as [HTMLElement, HTMLElement];
    expect(within(news).getByText("Runs at 06:00 on Mon-Fri (Asia/Dubai)")).toBeInTheDocument();
    expect(within(news).getByRole("button", { name: "Change the schedule: Morning news" })).toHaveTextContent("Change");
    expect(within(weekly).getByText("No schedule")).toBeInTheDocument();
    expect(within(weekly).getByRole("button", { name: "Change the schedule: Weekly digest" })).toHaveTextContent(
      "Set a schedule",
    );
  });

  it("sets a schedule with Windows Hello for exactly that time and those days", async () => {
    const credentials = windowsHello();
    const wanted = { time: "07:30", days: ["monday", "wednesday", "friday"] };
    const fetch = serve(list(NEWS), {
      [`PUT ${CHAIN_PATH}/schedule`]: [
        [409, { detail: "chain.needs_passkey" }],
        [200, list({ ...NEWS, schedule: { time: "07:30", days: ["monday", "wednesday", "friday"] } })],
      ],
      [`POST ${BASE}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "Change the schedule: Morning news" }));
    const form = screen.getByRole("form", { name: "Schedule for Morning news" });
    const time = within(form).getByLabelText("Time (Asia/Dubai)");
    await userEvent.clear(time);
    await userEvent.type(time, "07:30");
    for (const day of ["Tue", "Thu"]) await userEvent.click(within(form).getByRole("checkbox", { name: day }));
    expect(within(form).queryByRole("button", { name: /Clear schedule/ })).not.toBeInTheDocument();
    await userEvent.click(within(form).getByRole("button", { name: "Save schedule with Windows Hello" }));
    expect(await screen.findByText("Runs at 07:30 on Mon, Wed, Fri (Asia/Dubai)")).toBeInTheDocument();
    expect(screen.getByText("Morning news: Runs at 07:30 on Mon, Wed, Fri (Asia/Dubai).")).toBeInTheDocument();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(sent(fetch)).toEqual([
      { call: `PUT ${CHAIN_PATH}/schedule`, body: { schedule: wanted } },
      { call: `POST ${BASE}/options`, body: { change: "schedule", chain_id: CHAIN_ID, schedule: wanted } },
      { call: `PUT ${CHAIN_PATH}/schedule`, body: { schedule: wanted, credential: SIGNED } },
    ]);
  });

  it("waits for a time and a day, and Cancel changes nothing", async () => {
    const fetch = serve(list(NEWS));
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    await userEvent.click(await screen.findByRole("button", { name: "Change the schedule: Morning news" }));
    const form = screen.getByRole("form", { name: "Schedule for Morning news" });
    for (const day of ["Mon", "Tue", "Wed", "Thu", "Fri"]) {
      await userEvent.click(within(form).getByRole("checkbox", { name: day }));
    }
    expect(within(form).getByText("Tick at least one day.")).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Save schedule with Windows Hello" })).toBeDisabled();
    await userEvent.click(within(form).getByRole("checkbox", { name: "Sun" }));
    await userEvent.clear(within(form).getByLabelText("Time (Asia/Dubai)"));
    expect(within(form).getByText("Pick a time of day.")).toBeInTheDocument();
    await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form", { name: "Schedule for Morning news" })).not.toBeInTheDocument();
    expect(sent(fetch)).toEqual([]);
  });

  it("clears a schedule with Windows Hello; a refusal keeps the editor open and says why", async () => {
    windowsHello();
    const timed = { ...NEWS, schedule: { time: "06:00", days: ["saturday", "sunday"] } } satisfies ChainOut;
    const fetch = serve(list(timed), {
      [`PUT ${CHAIN_PATH}/schedule`]: [
        [409, { detail: "chain.bad_schedule" }],
        [409, { detail: "chain.needs_passkey" }],
        [200, list(NEWS)],
      ],
      [`POST ${BASE}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<ChainsSection slug="eva" agents={AGENTS} />);
    expect(await screen.findByText("Runs at 06:00 on Sat, Sun (Asia/Dubai)")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Change the schedule: Morning news" }));
    const form = screen.getByRole("form", { name: "Schedule for Morning news" });
    await userEvent.click(within(form).getByRole("button", { name: "Save schedule with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A schedule needs a time of day");
    expect(screen.getByRole("form", { name: "Schedule for Morning news" })).toBeInTheDocument();
    await userEvent.click(within(form).getByRole("button", { name: "Clear schedule" }));
    expect(await screen.findByText("No schedule")).toBeInTheDocument();
    expect(screen.getByText("Morning news has no schedule now.")).toBeInTheDocument();
    expect(sent(fetch).slice(1)).toEqual([
      { call: `PUT ${CHAIN_PATH}/schedule`, body: { schedule: null } },
      { call: `POST ${BASE}/options`, body: { change: "schedule", chain_id: CHAIN_ID, schedule: null } },
      { call: `PUT ${CHAIN_PATH}/schedule`, body: { schedule: null, credential: SIGNED } },
    ]);
  });
});
