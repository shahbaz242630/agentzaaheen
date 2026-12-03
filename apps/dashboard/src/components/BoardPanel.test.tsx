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
    expect(screen.getByText("Customers team")).toBeInTheDocument();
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

  it("refuses a reply that is not a board", async () => {
    serve(200, { messages: [{ ...request, kind: "order" }] });
    render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("status")).toHaveTextContent("could not be read");
  });
});
