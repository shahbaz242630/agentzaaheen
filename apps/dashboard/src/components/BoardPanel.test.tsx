import { cleanup, render, screen } from "@testing-library/react";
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
};
const note: BoardMessage = {
  id: "22222222-2222-4333-8444-555555555555",
  author: "chairman",
  role: null,
  kind: "discussion",
  body: "Thanks, noted.",
  posted_at: "2026-12-03T10:00:00Z",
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
    const items = await screen.findAllByRole("listitem");
    expect(fetch).toHaveBeenCalledWith("/api/workspaces/eva/board", expect.anything());
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("You · Discussion");
    expect(items[0]).toHaveTextContent("Thanks, noted.");
    expect(items[1]).toHaveTextContent("Research competitors agent · Request");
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

  it("refuses a reply that is not a board", async () => {
    serve(200, { messages: [{ ...request, kind: "order" }] });
    render(<BoardPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("status")).toHaveTextContent("could not be read");
  });
});
