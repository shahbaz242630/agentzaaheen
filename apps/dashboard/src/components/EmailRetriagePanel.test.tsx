import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { EmailRetriage } from "../api";
import { EmailRetriagePanel } from "./EmailRetriagePanel";

const BASE = "/api/workspaces/eva/email-retriage";
const page = (changes: Partial<EmailRetriage> = {}): EmailRetriage => ({
  may_read: true,
  may_ask: true,
  unread: 3,
  asked: 0,
  marked: 0,
  ...changes,
});

type Route = [status: number, body: unknown];

// A pretend server: each POST answers the next reply queued for its path.
function serve(replies: Record<string, Route[]>) {
  const fetch = vi.fn((path: string) => {
    const [status, body] = replies[path]?.shift() ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("EmailRetriagePanel", () => {
  it("loads nothing until asked, then shows the counts and asks for another look", async () => {
    const fetch = serve({
      [`${BASE}/read`]: [[200, page()]],
      [BASE]: [[200, page({ unread: 0, asked: 3, marked: 3 })]],
    });
    render(<EmailRetriagePanel slug="eva" name="Eva" />);
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.getByText(/can only raise an email's class, never lower it/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show emails the model missed" }));
    expect(await screen.findByText("3 not looked at by the model · 0 waiting for another look")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Ask the model to look again" }));
    expect(await screen.findByRole("status")).toHaveTextContent("3 emails will be looked at again");
    expect(screen.getByText("0 not looked at by the model · 3 waiting for another look")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ask the model to look again" })).toBeDisabled(); // none left to ask
    expect(fetch.mock.calls.map(([path]) => path)).toEqual([`${BASE}/read`, BASE]);
  });

  it("says when nothing needed another look, in the singular too", async () => {
    serve({
      [`${BASE}/read`]: [[200, page({ unread: 1 })], [200, page({ unread: 1 })]],
      [BASE]: [[200, page({ unread: 0, marked: 0 })], [200, page({ unread: 0, asked: 1, marked: 1 })]],
    });
    render(<EmailRetriagePanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show emails the model missed" }));
    await userEvent.click(await screen.findByRole("button", { name: "Ask the model to look again" }));
    expect(await screen.findByRole("status")).toHaveTextContent("No email needs another look.");
    cleanup();
    render(<EmailRetriagePanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show emails the model missed" }));
    await userEvent.click(await screen.findByRole("button", { name: "Ask the model to look again" }));
    expect(await screen.findByRole("status")).toHaveTextContent("1 email will be looked at again");
  });

  it("shows a member the counts without the button, and a viewer nothing", async () => {
    serve({ [`${BASE}/read`]: [[200, page({ may_ask: false })]] });
    render(<EmailRetriagePanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show emails the model missed" }));
    expect(await screen.findByText("Only owners and admins can ask for another look.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ask the model to look again" })).toBeNull();
    cleanup();
    serve({ [`${BASE}/read`]: [[200, page({ may_read: false, may_ask: false, unread: 0 })]] });
    render(<EmailRetriagePanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show emails the model missed" }));
    expect(await screen.findByText("Only members, admins and owners can see this.")).toBeInTheDocument();
  });

  it("says why in plain words when the server refuses", async () => {
    serve({
      [`${BASE}/read`]: [[200, page()]],
      [BASE]: [[409, { detail: "email_retriage.not_allowed" }]],
    });
    render(<EmailRetriagePanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show emails the model missed" }));
    await userEvent.click(await screen.findByRole("button", { name: "Ask the model to look again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only owners and admins can ask for this.");
    cleanup();
    serve({ [`${BASE}/read`]: [[503, { detail: "something.else" }]] });
    render(<EmailRetriagePanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show emails the model missed" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That did not work. Please try again.");
  });
});
