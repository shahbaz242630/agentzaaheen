import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { BoardMessage } from "../api";
import { BoardPanel } from "./BoardPanel";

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
  it("reads the project's own channel and shows who wrote what, newest first", async () => {
    const fetch = serve(200, { messages: [note, request] });
    render(<BoardPanel slug="eva" name="Eva" />);
    const talks = [...(await screen.findByRole("list", { name: "Conversations" })).children];
    expect(fetch).toHaveBeenCalledWith("/api/workspaces/eva/board", expect.anything());
    expect(talks).toHaveLength(2);
    expect(talks[0]).toHaveTextContent("Help");
    expect(talks[0]).toHaveTextContent("You · Discussion");
    expect(talks[0]).toHaveTextContent("Thanks, noted.");
    expect(talks[1]).toHaveTextContent("Research competitors agent · Request");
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
    expect(talks[0]).toHaveTextContent("Board Secretary (weekly minutes) · Discussion");
  });

  it("shows an agent's words as plain text, never as markup", async () => {
    serve(200, { messages: [request] });
    const { container } = render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/<img src=x onerror=alert\(1\)>/)).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
  });

  it("says when there are no messages yet", async () => {
    serve(200, { messages: [] });
    render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("No messages yet.")).toBeInTheDocument();
    expect(screen.getByText(/never orders/)).toBeInTheDocument();
  });

  it("says plainly when the board cannot be read", async () => {
    serve(503, { detail: "board.store_unavailable" });
    render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("status")).toHaveTextContent("The laptop database did not answer.");
  });

  it("keeps a conversation together, oldest first, and says when it is closed", async () => {
    serve(200, { messages: [answer, note, request] });
    render(<BoardPanel slug="eva" name="Eva" />);
    const list = await screen.findByRole("list", { name: "Conversations" });
    const first = list.firstElementChild as HTMLElement;
    expect(first).toHaveTextContent("Closed to agents");
    const lines = within(first).getAllByRole("listitem");
    expect(lines.map((line) => line.textContent)).toEqual([
      expect.stringContaining("Research competitors agent · Request"),
      expect.stringContaining("Monitoring agent · Discussion"),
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

  it("shows one channel at a time when asked", async () => {
    serve(200, { messages: [note, request] });
    render(<BoardPanel slug="eva" name="Eva" />);
    const channels = await screen.findByRole("group", { name: "Channels" });
    fireEvent.click(within(channels).getByRole("button", { name: "Help" }));
    expect(within(channels).getByRole("button", { name: "Help" })).toHaveAttribute("aria-pressed", "true");
    const list = screen.getByRole("list", { name: "Conversations" });
    expect(list.children).toHaveLength(1);
    expect(list).toHaveTextContent("Thanks, noted.");
    fireEvent.click(within(channels).getByRole("button", { name: "All channels" }));
    expect(screen.getByRole("list", { name: "Conversations" }).children).toHaveLength(2);
  });

  it("posts your message to the channel you pick, as a request when ticked, and shows it", async () => {
    const kept = { ...note, id: "44444444-2222-4333-8444-555555555555", body: "Who can check sign-in?" };
    const fetch = vi.fn((_path: string, init?: RequestInit) =>
      Promise.resolve(
        new Response(JSON.stringify(init?.method === "POST" ? { message: kept } : { messages: [request] }), {
          status: init?.method === "POST" ? 201 : 200,
        }),
      ),
    );
    vi.stubGlobal("fetch", fetch);
    render(<BoardPanel slug="eva" name="Eva" />);
    const form = await screen.findByRole("form", { name: "Write to the board" });
    fireEvent.change(within(form).getByRole("combobox"), { target: { value: "help" } });
    fireEvent.change(within(form).getByRole("textbox", { name: "Your message" }), {
      target: { value: "  Who can check sign-in?  " },
    });
    fireEvent.click(within(form).getByRole("checkbox"));
    fireEvent.click(within(form).getByRole("button", { name: "Post" }));
    expect(await screen.findByText("Who can check sign-in?")).toBeInTheDocument();
    const [path, init] = fetch.mock.calls[1] as [string, RequestInit];
    expect(path).toBe("/api/workspaces/eva/board");
    expect(JSON.parse(init.body as string)).toEqual({
      channel: "help",
      kind: "request",
      body: "Who can check sign-in?",
      reply_to: null,
    });
    expect(within(form).getByRole("textbox", { name: "Your message" })).toHaveValue("");
  });

  it("answers a conversation in its own channel and says a closed one reopens", async () => {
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
    fireEvent.click(await screen.findByRole("button", { name: "Answer" }));
    const form = screen.getByRole("form", { name: "Write to the board" });
    expect(within(form).queryByRole("combobox")).toBeNull();
    expect(form).toHaveTextContent("Your answer reopens it for agents.");
    fireEvent.change(within(form).getByRole("textbox", { name: "Your message" }), { target: { value: "Thanks." } });
    fireEvent.click(within(form).getByRole("button", { name: "Post answer" }));
    await screen.findByRole("button", { name: "Post" });
    const sent: unknown = JSON.parse((fetch.mock.calls[1] as [string, RequestInit])[1].body as string);
    expect(sent).toEqual({ channel: "project", kind: "discussion", body: "Thanks.", reply_to: request.id });
  });

  it("says plainly when your message held something private, and keeps your words to fix", async () => {
    const fetch = vi.fn((_path: string, init?: RequestInit) =>
      Promise.resolve(
        init?.method === "POST"
          ? new Response(JSON.stringify({ detail: "board.held_back" }), { status: 422 })
          : new Response(JSON.stringify({ messages: [] }), { status: 200 }),
      ),
    );
    vi.stubGlobal("fetch", fetch);
    render(<BoardPanel slug="eva" name="Eva" />);
    const form = await screen.findByRole("form", { name: "Write to the board" });
    const box = within(form).getByRole("textbox", { name: "Your message" });
    fireEvent.change(box, { target: { value: "write to fatima@example.com" } });
    fireEvent.click(within(form).getByRole("button", { name: "Post" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not kept: it held a key");
    expect(box).toHaveValue("write to fatima@example.com");
  });

  it("never posts an empty message", async () => {
    const fetch = serve(200, { messages: [] });
    render(<BoardPanel slug="eva" name="Eva" />);
    const form = await screen.findByRole("form", { name: "Write to the board" });
    fireEvent.change(within(form).getByRole("textbox", { name: "Your message" }), { target: { value: "   " } });
    expect(within(form).getByRole("button", { name: "Post" })).toBeDisabled();
    fireEvent.submit(form);
    expect(fetch).toHaveBeenCalledTimes(1);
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
  const full: BoardMessage = {
    ...counts,
    body: 'Email report, Tue 8 Dec, for Eva.\n\nWaiting for a person:\n- L4 · 7 Dec 09:00 · customer@example.com · "<b>Refund</b>"',
    detail_hidden: false,
  };

  it("names the morning email report and shows the waiting emails to an owner who asks, as plain text", async () => {
    const fetch = vi.fn((path: string) =>
      Promise.resolve(
        new Response(JSON.stringify({ messages: path.endsWith("/email-reports/read") ? [full] : [counts, request] }), {
          status: 200,
        }),
      ),
    );
    vi.stubGlobal("fetch", fetch);
    const { container } = render(<BoardPanel slug="eva" name="Eva" />);
    const talks = await screen.findByRole("list", { name: "Conversations" });
    expect(talks).toHaveTextContent("Email report (written by code) · Discussion");
    expect(talks).not.toHaveTextContent("customer@example.com");
    fireEvent.click(screen.getByRole("button", { name: "Show the waiting emails" }));
    expect(await screen.findByText(/customer@example\.com/)).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith("/api/workspaces/eva/board/email-reports/read", expect.anything());
    expect(container.querySelector("b")).toBeNull(); // a subject's markup stays text
    expect(screen.queryByRole("button", { name: "Show the waiting emails" })).toBeNull();
  });

  it("tells a member that only owners and admins see which emails wait", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string) =>
        Promise.resolve(
          path.endsWith("/email-reports/read")
            ? new Response(JSON.stringify({ detail: "board.not_allowed" }), { status: 403 })
            : new Response(JSON.stringify({ messages: [counts] }), { status: 200 }),
        ),
      ),
    );
    render(<BoardPanel slug="eva" name="Eva" />);
    fireEvent.click(await screen.findByRole("button", { name: "Show the waiting emails" }));
    expect(await screen.findByText("Only the project's owners and admins see which emails wait.")).toBeInTheDocument();
    expect(screen.getByText(/2 waiting for a person/)).toBeInTheDocument();
  });

  it("refuses a reply that is not a board", async () => {
    serve(200, { messages: [{ ...request, kind: "order" }] });
    render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("status")).toHaveTextContent("could not be read");
  });
});
