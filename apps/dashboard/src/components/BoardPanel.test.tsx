import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { BoardMessage } from "../api";
import { BoardPanel, askingCount } from "./BoardPanel";

const request: BoardMessage = {
  id: "11111111-2222-4333-8444-555555555555",
  author: "agent",
  role: "research-competitors",
  kind: "request",
  body: "Could Monitoring check whether <img src=x onerror=alert(1)> the status page is slow?",
  posted_at: "2026-12-03T09:00:00Z",
  channel: "project",
  thread_id: "11111111-2222-4333-8444-555555555555",
  answers: false,
  thread_closed: false,
  customer_side: false,
};
const note: BoardMessage = {
  id: "22222222-2222-4333-8444-555555555555",
  author: "chairman",
  role: null,
  kind: "discussion",
  body: "Thanks, noted.",
  posted_at: "2026-12-03T10:00:00Z",
  channel: "help",
  thread_id: "22222222-2222-4333-8444-555555555555",
  answers: false,
  thread_closed: false,
  customer_side: false,
};
const answer: BoardMessage = {
  ...request,
  id: "33333333-2222-4333-8444-555555555555",
  role: "monitoring",
  kind: "discussion",
  body: "Checked: 4 s at 09:00.",
  posted_at: "2026-12-03T11:00:00Z",
  answers: true,
  thread_closed: true,
};

function serve(status: number, body: unknown) {
  const fetch = vi.fn(() => Promise.resolve(new Response(JSON.stringify(body), { status })));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("BoardPanel", () => {
  it("shows a task's started and finished notes as one conversation that opens the task", async () => {
    const task = { task_id: "44444444-2222-4333-8444-555555555555", agent_id: "55555555-2222-4333-8444-555555555555" };
    const started: BoardMessage = {
      ...request,
      id: "66666666-2222-4333-8444-555555555555",
      thread_id: "66666666-2222-4333-8444-555555555555",
      role: "research",
      kind: "discussion",
      body: "Research started: Find open-source status pages.",
      task,
    };
    const finished: BoardMessage = {
      ...started,
      id: "77777777-2222-4333-8444-555555555555",
      body: "Research finished: Status pages",
      posted_at: "2026-12-03T09:05:00Z",
      answers: true,
    };
    serve(200, { messages: [finished, started, { ...note, task: null }] });
    const onOpenTask = vi.fn();
    render(<BoardPanel slug="eva" name="Eva" onOpenTask={onOpenTask} />);
    const talks = [...(await screen.findByRole("list", { name: "Conversations" })).children];
    expect(talks[0]).toHaveTextContent("Research agent → everyone on the project");
    expect(talks[0]).toHaveTextContent("Research started: Find open-source status pages.");
    expect(talks[0]).toHaveTextContent("Research finished: Status pages");
    expect(screen.getByText("Nothing needs your answer.")).toBeInTheDocument(); // a note is never a request
    const open = within(talks[0] as HTMLElement).getAllByRole("button", { name: "Open the task" });
    expect(open).toHaveLength(2);
    fireEvent.click(open[1] as HTMLElement);
    expect(onOpenTask).toHaveBeenCalledWith(task.agent_id);
    expect(within(talks[1] as HTMLElement).queryByRole("button", { name: "Open the task" })).toBeNull();
  });

  it("shows no task link without a way to open it", async () => {
    const task = { task_id: "44444444-2222-4333-8444-555555555555", agent_id: "55555555-2222-4333-8444-555555555555" };
    serve(200, { messages: [{ ...request, kind: "discussion", task }] });
    render(<BoardPanel slug="eva" name="Eva" />);
    await screen.findByRole("list", { name: "Conversations" });
    expect(screen.queryByRole("button", { name: "Open the task" })).toBeNull();
  });

  it("reads every channel and shows each conversation by name, newest first", async () => {
    const fetch = serve(200, { messages: [note, request] });
    render(<BoardPanel slug="eva" name="Eva" />);
    const talks = [...(await screen.findByRole("list", { name: "Conversations" })).children];
    expect(fetch).toHaveBeenCalledWith("/api/workspaces/eva/board", expect.anything());
    expect(talks).toHaveLength(2);
    expect(talks[0]).toHaveTextContent("You → anyone who can help");
    expect(talks[0]).toHaveTextContent("Help");
    expect(talks[0]).toHaveTextContent("Thanks, noted.");
    expect(talks[1]).toHaveTextContent("Research competitors agent → everyone on the project");
    expect(talks[1]).toHaveTextContent("Research competitors agent · asks");
  });

  it("names agents as the Agents page does, and shows an agent's bold as bold but yours as typed", async () => {
    const agent = {
      id: "55555555-2222-4333-8444-555555555555",
      role_id: "research-competitors",
      title: "Research & Competitors",
      enabled: true,
      model: "local",
      cap_minor: null,
      spent_minor: 0,
      newer_version: false,
      tools: [],
    };
    const agents = { enabled: true, cap_minor: null, spent_minor: 0, agents: [agent], switches: true };
    const messages = [{ ...note, body: "My **own** words" }, { ...request, body: "Is **this** slow?" }];
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        Promise.resolve(new Response(JSON.stringify(url.endsWith("/agents") ? agents : { messages }))),
      ),
    );
    render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Research & Competitors agent → everyone on the project")).toBeInTheDocument();
    for (const bold of screen.getAllByText("this")) expect(bold.tagName).toBe("STRONG");
    expect(screen.getByText("My **own** words")).toBeInTheDocument();
  });

  it("puts an agent's open request at the top, waiting for your answer, and tells the tab", async () => {
    serve(200, { messages: [note, request] });
    const onAsking = vi.fn();
    render(<BoardPanel slug="eva" name="Eva" onAsking={onAsking} />);
    const waiting = await screen.findByRole("list", { name: "Waiting for your answer" });
    expect(waiting.children).toHaveLength(1);
    expect(waiting).toHaveTextContent("Could Monitoring check");
    expect(within(waiting).getByRole("button", { name: "Reply" })).toBeInTheDocument();
    await waitFor(() => {
      expect(onAsking).toHaveBeenLastCalledWith(1);
    });
  });

  it("says nothing needs your answer once someone has answered, or in a team's own channel", async () => {
    const team: BoardMessage = {
      ...request,
      id: "66666666-2222-4333-8444-555555555555",
      thread_id: "66666666-2222-4333-8444-555555555555",
      channel: "team-engineering",
    };
    serve(200, { messages: [team, answer, request] });
    const onAsking = vi.fn();
    render(<BoardPanel slug="eva" name="Eva" onAsking={onAsking} />);
    expect(await screen.findByText("Nothing needs your answer.")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Waiting for your answer" })).toBeNull();
    await waitFor(() => {
      expect(onAsking).toHaveBeenLastCalledWith(0);
    });
  });

  it("has no write box at the top: you reply on a conversation", async () => {
    serve(200, { messages: [note] });
    render(<BoardPanel slug="eva" name="Eva" />);
    await screen.findByRole("list", { name: "Conversations" });
    expect(screen.queryByRole("form")).toBeNull();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByText(/never an order/)).toBeNull();
  });

  it("names the Board Secretary's weekly minutes", async () => {
    const minutes: BoardMessage = {
      ...note,
      id: "44444444-2222-4333-8444-555555555555",
      thread_id: "44444444-2222-4333-8444-555555555555",
      author: "secretary",
      channel: "board",
      body: "Weekly meeting minutes for Eva.",
    };
    serve(200, { messages: [minutes] });
    render(<BoardPanel slug="eva" name="Eva" />);
    const talks = [...(await screen.findByRole("list", { name: "Conversations" })).children];
    expect(talks[0]).toHaveTextContent("Board Secretary → the Board");
    expect(talks[0]).toHaveTextContent("Weekly meeting minutes for Eva.");
  });

  it("shows an agent's words as plain text, never as markup", async () => {
    serve(200, { messages: [request] });
    const { container } = render(<BoardPanel slug="eva" name="Eva" />);
    expect((await screen.findAllByText(/<img src=x onerror=alert\(1\)>/)).length).toBeGreaterThan(0);
    expect(container.querySelector("img")).toBeNull();
  });

  it("says when there are no messages yet, in one line with a ? for more", async () => {
    serve(200, { messages: [] });
    render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("No messages yet.")).toBeInTheDocument();
    expect(screen.getByText("Nothing needs your answer.")).toBeInTheDocument();
    expect(screen.getByText("What Eva's agents say to each other and to you.")).toBeInTheDocument();
    const help = screen.getByRole("button", { name: "What is this?" });
    expect(help).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/checked for keys/)).toBeNull();
    fireEvent.click(help);
    expect(help).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/checked for keys, passwords and customer details/)).toBeInTheDocument();
  });

  it("says plainly when the board cannot be read, and tells the tab nothing", async () => {
    serve(503, { detail: "board.store_unavailable" });
    const onAsking = vi.fn();
    render(<BoardPanel slug="eva" name="Eva" onAsking={onAsking} />);
    expect(await screen.findByRole("status")).toHaveTextContent("The database did not answer.");
    expect(onAsking).not.toHaveBeenCalled();
  });

  it("keeps a conversation together, oldest first, names who answered, and says when it is closed", async () => {
    serve(200, { messages: [answer, note, request] });
    render(<BoardPanel slug="eva" name="Eva" />);
    const list = await screen.findByRole("list", { name: "Conversations" });
    const first = list.firstElementChild as HTMLElement;
    expect(first).toHaveTextContent("Research competitors agent → Monitoring agent");
    expect(first).toHaveTextContent("Closed to agents");
    const lines = within(first).getAllByRole("listitem");
    expect(lines.map((line) => line.textContent)).toEqual([
      expect.stringContaining("Research competitors agent · asks"),
      expect.stringContaining("Monitoring agent ·"),
    ]);
    expect(list.children).toHaveLength(2);
  });

  it("says when a conversation's first message is older than those shown, and marks customer side", async () => {
    serve(200, { messages: [{ ...answer, customer_side: true, channel: "team-customers" }] });
    render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Earlier messages are not shown.")).toBeInTheDocument();
    expect(screen.getByText(/Customer side/)).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Conversations" })).getByText("Customers team")).toBeInTheDocument();
  });

  it("offers a filter button only for channels that have messages", async () => {
    serve(200, { messages: [note, request] });
    render(<BoardPanel slug="eva" name="Eva" />);
    const channels = await screen.findByRole("group", { name: "Channels" });
    expect(within(channels).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "All channels",
      "Help",
      "Project",
    ]);
    fireEvent.click(within(channels).getByRole("button", { name: "Help" }));
    expect(within(channels).getByRole("button", { name: "Help" })).toHaveAttribute("aria-pressed", "true");
    const list = screen.getByRole("list", { name: "Conversations" });
    expect(list.children).toHaveLength(1);
    expect(list).toHaveTextContent("Thanks, noted.");
    fireEvent.click(within(channels).getByRole("button", { name: "All channels" }));
    expect(screen.getByRole("list", { name: "Conversations" }).children).toHaveLength(2);
  });

  it("shows no filter buttons with one channel", async () => {
    serve(200, { messages: [note] });
    render(<BoardPanel slug="eva" name="Eva" />);
    await screen.findByRole("list", { name: "Conversations" });
    expect(screen.queryByRole("group", { name: "Channels" })).toBeNull();
  });

  it("replies to a waiting request in its own channel, and the request leaves the top", async () => {
    const kept = { ...note, id: "55555555-2222-4333-8444-555555555555", answers: true, channel: "project", thread_id: request.id, body: "Yes, please check." };
    const fetch = vi.fn((_path: string, init?: RequestInit) =>
      Promise.resolve(
        new Response(JSON.stringify(init?.method === "POST" ? { message: kept } : { messages: [request] }), {
          status: init?.method === "POST" ? 201 : 200,
        }),
      ),
    );
    vi.stubGlobal("fetch", fetch);
    const onAsking = vi.fn();
    render(<BoardPanel slug="eva" name="Eva" onAsking={onAsking} />);
    const waiting = await screen.findByRole("list", { name: "Waiting for your answer" });
    fireEvent.click(within(waiting).getByRole("button", { name: "Reply" }));
    const form = screen.getByRole("form", { name: "Your reply" });
    expect(form).toHaveTextContent("In Project.");
    fireEvent.change(within(form).getByRole("textbox", { name: "Your message" }), {
      target: { value: "  Yes, please check.  " },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Send reply" }));
    expect(await screen.findByText("Nothing needs your answer.")).toBeInTheDocument();
    expect(screen.queryByRole("form")).toBeNull();
    const [path, init] = fetch.mock.calls.find(([, i]) => i?.method === "POST") as [string, RequestInit];
    expect(path).toBe("/api/workspaces/eva/board");
    expect(JSON.parse(init.body as string)).toEqual({
      channel: "project",
      kind: "discussion",
      body: "Yes, please check.",
      reply_to: request.id,
    });
    expect(screen.getByRole("list", { name: "Conversations" })).toHaveTextContent("Yes, please check.");
    await waitFor(() => {
      expect(onAsking).toHaveBeenLastCalledWith(0);
    });
  });

  it("replies to a conversation below and says a closed one reopens; Cancel closes the box", async () => {
    const fetch = vi.fn((_path: string, init?: RequestInit) =>
      Promise.resolve(
        new Response(
          JSON.stringify(
            init?.method === "POST"
              ? { message: { ...note, id: "55555555-2222-4333-8444-555555555555", answers: true, channel: "project", thread_id: request.id } }
              : { messages: [answer, request] },
          ),
          { status: init?.method === "POST" ? 201 : 200 },
        ),
      ),
    );
    vi.stubGlobal("fetch", fetch);
    render(<BoardPanel slug="eva" name="Eva" />);
    const list = await screen.findByRole("list", { name: "Conversations" });
    fireEvent.click(within(list).getByRole("button", { name: "Reply" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form")).toBeNull();
    fireEvent.click(within(list).getByRole("button", { name: "Reply" }));
    const form = screen.getByRole("form", { name: "Your reply" });
    expect(form).toHaveTextContent("Your reply reopens it for agents.");
    fireEvent.change(within(form).getByRole("textbox", { name: "Your message" }), { target: { value: "Thanks." } });
    fireEvent.click(within(form).getByRole("button", { name: "Send reply" }));
    await waitFor(() => {
      expect(screen.queryByRole("form")).toBeNull();
    });
    const sent: unknown = JSON.parse(fetch.mock.calls.find(([, i]) => i?.method === "POST")?.[1]?.body as string);
    expect(sent).toEqual({ channel: "project", kind: "discussion", body: "Thanks.", reply_to: request.id });
  });

  it.each([
    [422, "board.held_back", "Not kept: it held a key"],
    [404, "board.no_such_message", "no longer on this board"],
    [503, "board.store_unavailable", "The database did not answer."],
    [500, "boom", "Your reply could not be kept."],
  ])("says plainly why a reply was not kept (%i), and keeps your words to fix", async (status, detail, words) => {
    const fetch = vi.fn((_path: string, init?: RequestInit) =>
      Promise.resolve(
        init?.method === "POST"
          ? new Response(JSON.stringify({ detail }), { status })
          : new Response(JSON.stringify({ messages: [note] }), { status: 200 }),
      ),
    );
    vi.stubGlobal("fetch", fetch);
    render(<BoardPanel slug="eva" name="Eva" />);
    fireEvent.click(await screen.findByRole("button", { name: "Reply" }));
    const form = screen.getByRole("form", { name: "Your reply" });
    const box = within(form).getByRole("textbox", { name: "Your message" });
    fireEvent.change(box, { target: { value: "write to someone@example.com" } });
    fireEvent.click(within(form).getByRole("button", { name: "Send reply" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(words);
    expect(box).toHaveValue("write to someone@example.com");
  });

  it("never sends an empty reply", async () => {
    const fetch = serve(200, { messages: [note] });
    render(<BoardPanel slug="eva" name="Eva" />);
    fireEvent.click(await screen.findByRole("button", { name: "Reply" }));
    const form = screen.getByRole("form", { name: "Your reply" });
    fireEvent.change(within(form).getByRole("textbox", { name: "Your message" }), { target: { value: "   " } });
    expect(within(form).getByRole("button", { name: "Send reply" })).toBeDisabled();
    fireEvent.submit(form);
    expect(fetch).not.toHaveBeenCalledWith(expect.anything(), expect.objectContaining({ method: "POST" }));
  });

  it("counts what waits for the tab, leaving the email report out", () => {
    expect(askingCount([note, request])).toBe(1);
    expect(askingCount([answer, request])).toBe(0);
    expect(askingCount([{ ...request, author: "email-report" }])).toBe(0);
  });

  const counts: BoardMessage = {
    ...note,
    id: "55555555-2222-4333-8444-555555555555",
    thread_id: "55555555-2222-4333-8444-555555555555",
    author: "email-report",
    channel: "team-customers",
    customer_side: true,
    body: "Email report, Tue 8 Dec, for Eva.\n\n2 waiting for a person.\n\nWhich emails wait is shown to owners and admins.",
    detail_hidden: true,
  };

  it("leaves the morning email report out and says it is on the Email tab", async () => {
    serve(200, { messages: [counts, request] });
    render(<BoardPanel slug="eva" name="Eva" />);
    const talks = await screen.findByRole("list", { name: "Conversations" });
    expect(talks).not.toHaveTextContent("Email report");
    expect(screen.getByText("The daily email report is on the Email tab.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show the waiting emails" })).toBeNull();
  });

  it("refuses a reply that is not a board", async () => {
    serve(200, { messages: [{ ...request, kind: "order" }] });
    render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("status")).toHaveTextContent("could not be read");
  });
});
