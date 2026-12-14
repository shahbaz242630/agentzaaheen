import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { BoardMessage, NeedsYou, NeedsYouRow } from "../api";
import { EmailTab } from "./EmailTab";

// Every address is example.com and made up here.
const SEVERE: NeedsYouRow = {
  id: "00000000-0000-4000-8000-00000000e001",
  mail_class: "L4",
  received_at: "2026-12-12T08:00:00Z",
  sender: "billing@example.com",
  subject: "<b>Refund</b> please",
  why: ["mentions a payment or money"],
  repeats: 1,
  provider: "Gmail",
  open_url: "https://mail.google.com/mail/?authuser=support%40example.com#all/18c2f0a1b2c3d4e5",
  mailbox: "support@example.com",
};
const ALERT: NeedsYouRow = {
  id: "00000000-0000-4000-8000-00000000e002",
  mail_class: "L3",
  received_at: "2026-12-12T07:50:00Z",
  sender: "alerts@example.com",
  subject: "Cloud alert at 7:50 AM",
  why: ["says it is urgent"],
  repeats: 94,
  provider: null,
  open_url: null,
  mailbox: null,
};
const page = (changes: Partial<NeedsYou> = {}): NeedsYou => ({
  may_read: true,
  may_mark: true,
  window_days: 7,
  waiting_today: 2,
  severe_today: 1,
  total: 2,
  rows: [SEVERE, ALERT],
  marked: 0,
  unmarked: 0,
  marked_at: null,
  ...changes,
});
const report = (id: string, at: string, body: string): BoardMessage => ({
  id,
  author: "email-report",
  role: null,
  kind: "discussion",
  body,
  posted_at: at,
  channel: "team-customers",
  thread_id: id,
  answers: false,
  thread_closed: false,
  customer_side: true,
});
const NEWER = report("00000000-0000-4000-8000-0000000000a2", "2026-12-12T12:00:00Z", "Email report, Sat 12 Dec.");
const OLDER = report("00000000-0000-4000-8000-0000000000a1", "2026-12-10T12:00:00Z", "Email report, Thu 10 Dec.");

type Route = [status: number, body: unknown];

// A pretend server: each path answers the next reply queued for it (the last one again once they run out).
function serve(replies: Record<string, Route[]>) {
  const fetch = vi.fn((path: string) => {
    const queue = replies[path];
    const [status, body] = (queue && queue.length > 1 ? queue.shift() : queue?.[0]) ?? [500, {}];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

const NEEDS = "/api/workspaces/eva/emails/needs-you/read";
const REPORTS = "/api/workspaces/eva/board/email-reports/read";

function show() {
  render(<EmailTab slug="eva" name="Eva" drafts={2} onOpenProposals={() => undefined} />);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the Email tab", () => {
  it("lists what needs you, severe first, as plain text, with why and the repeats grouped", async () => {
    serve({ [NEEDS]: [[200, page()]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    const list = await screen.findByRole("list", { name: "Emails that need you" });
    const items = within(list).getAllByRole("listitem");
    const first = items[0] as HTMLElement;
    const second = items[1] as HTMLElement;
    expect(first).toHaveTextContent("Severe");
    expect(first).toHaveTextContent("<b>Refund</b> please"); // a subject's markup stays text
    expect(first).toHaveTextContent("Why: mentions a payment or money");
    const open = within(first).getByRole("link", { name: "Open in Gmail (support@example.com)" });
    expect(open).toHaveAttribute("href", SEVERE.open_url);
    expect(open).toHaveAttribute("title", "Opens in support@example.com"); // the full address when it is cut short
    expect(
      screen.getByText(/Opens in your browser's signed-in account: sign in to support@example.com there first/),
    ).toBeInTheDocument();
    expect(second).toHaveTextContent("× 94");
    expect(within(second).queryByRole("link")).toBeNull(); // no usable id: no link
    expect(screen.getByRole("region", { name: "Mailbox" })).toHaveTextContent("2 need you");
    expect(screen.getByText("2 reply drafts waiting in Proposals.")).toBeInTheDocument();
  });

  it("names the mailbox each link opens in, and the hint names every mailbox once", async () => {
    const personal: NeedsYouRow = {
      ...SEVERE,
      id: "00000000-0000-4000-8000-00000000e003",
      provider: "Outlook",
      open_url: "https://outlook.live.com/owa/?ItemID=AAMkAGI2-_x%3D&exvsurl=1&viewmodel=ReadMessageItem",
      mailbox: "someone@outlook.example",
    };
    serve({ [NEEDS]: [[200, page({ rows: [SEVERE, personal, { ...SEVERE, id: "00000000-0000-4000-8000-00000000e004" }] })]], [REPORTS]: [[200, { messages: [] }]] }); // prettier-ignore
    show();
    const open = await screen.findByRole("link", { name: "Open in Outlook (someone@outlook.example)" });
    expect(open).toHaveAttribute("href", personal.open_url);
    expect(
      screen.getByText(/sign in to support@example.com and someone@outlook.example there first, or the email won't be found/),
    ).toBeInTheDocument();
  });

  it("gives no sign-in hint when no email has a link", async () => {
    serve({ [NEEDS]: [[200, page({ rows: [ALERT], total: 1 })]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    await screen.findByRole("list", { name: "Emails that need you" });
    expect(screen.queryByText(/signed-in account/)).toBeNull();
  });

  it("takes a group off the list when it is dealt with", async () => {
    const fetch = serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [`/api/workspaces/eva/emails/${ALERT.id}/mark`]: [
        [200, page({ rows: [SEVERE], total: 1, marked: 94, marked_at: "2026-12-13T09:00:00Z" })],
      ],
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Dealt with: Cloud alert at 7:50 AM" }));
    expect(await screen.findByText(/94 emails marked dealt with/)).toBeInTheDocument();
    expect(screen.queryByText("Cloud alert at 7:50 AM")).toBeNull();
    const call = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(([p]) => p.endsWith("/mark"));
    expect(JSON.parse((call?.[1]?.body as string | undefined) ?? "{}")).toEqual({ mark: "dealt_with" });
  });

  it("undoes a mark right after the click: only that click comes back", async () => {
    const fetch = serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [`/api/workspaces/eva/emails/${ALERT.id}/mark`]: [
        [200, page({ rows: [SEVERE], total: 1, marked: 94, marked_at: "2026-12-13T09:00:00.123456Z" })],
      ],
      [`/api/workspaces/eva/emails/${ALERT.id}/unmark`]: [[200, page({ unmarked: 94 })]],
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Not important: Cloud alert at 7:50 AM" }));
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }));
    expect(await screen.findByText("94 emails back on the list and in Home's Action required.")).toBeInTheDocument();
    expect(screen.getByText("Cloud alert at 7:50 AM")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    const call = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(([p]) => p.endsWith("/unmark"));
    expect(JSON.parse((call?.[1]?.body as string | undefined) ?? "{}")).toEqual({ marked_at: "2026-12-13T09:00:00.123456Z" });
  });

  it("says so when an undo fails, and keeps the Undo to try again", async () => {
    serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [`/api/workspaces/eva/emails/${ALERT.id}/mark`]: [
        [200, page({ rows: [SEVERE], total: 1, marked: 94, marked_at: "2026-12-13T09:00:00Z" })],
      ],
      [`/api/workspaces/eva/emails/${ALERT.id}/unmark`]: [[503, { detail: "email_marks.store_unavailable" }]],
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Dealt with: Cloud alert at 7:50 AM" }));
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }));
    expect(await screen.findByText("The database did not answer. Is it running?")).toBeInTheDocument();
  });

  it("lists the marked emails when opened, and Unmark puts one back", async () => {
    const MARKED = "/api/workspaces/eva/emails/marked/read";
    const row = {
      id: ALERT.id,
      mail_class: "L3",
      received_at: ALERT.received_at,
      sender: "alerts@example.com",
      subject: "Cloud alert at 7:50 AM",
      mark: "not_important",
      marked_by: "user:owner",
      marked_at: "2026-12-12T09:00:00Z",
      repeats: 94,
    };
    const fetch = serve({
      [NEEDS]: [[200, page({ rows: [SEVERE], total: 1 })]],
      [REPORTS]: [[200, { messages: [] }]],
      [MARKED]: [
        [200, { may_read: true, may_mark: true, window_days: 7, total: 1, rows: [row] }],
        [200, { may_read: true, may_mark: true, window_days: 7, total: 0, rows: [] }],
      ],
      [`/api/workspaces/eva/emails/${ALERT.id}/unmark`]: [[200, page({ unmarked: 94 })]],
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Marked emails" }));
    const list = await screen.findByRole("list", { name: "Marked emails" });
    expect(list).toHaveTextContent("× 94");
    expect(list).toHaveTextContent("Not important");
    await userEvent.click(within(list).getByRole("button", { name: "Unmark: Cloud alert at 7:50 AM" }));
    expect(await screen.findByText("Nothing marked from the last 7 days.")).toBeInTheDocument();
    expect(screen.getByText("94 emails back on the list and in Home's Action required.")).toBeInTheDocument();
    const unmark = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(([p]) => p.endsWith("/unmark"));
    expect(JSON.parse((unmark?.[1]?.body as string | undefined) ?? "")).toEqual({}); // the list's window, no click
    const needs = screen.getByRole("list", { name: "Emails that need you" });
    expect(needs).toHaveTextContent("Cloud alert at 7:50 AM");
  });

  it("shows a member the counts only, and nothing to press", async () => {
    serve({ [NEEDS]: [[200, page({ may_read: false, may_mark: false, rows: [], total: 0 })]], [REPORTS]: [[403, { detail: "board.not_allowed" }]] });
    show();
    expect(await screen.findByText(/Only the project's owners and admins see which emails wait/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Dealt with/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Marked emails" })).toBeNull();
  });

  it("shows the daily email report one day at a time, the newest first", async () => {
    serve({ [NEEDS]: [[200, page()]], [REPORTS]: [[200, { messages: [NEWER, OLDER] }]] });
    show();
    expect(await screen.findByText("Email report, Sat 12 Dec.")).toBeInTheDocument();
    expect(screen.getByLabelText("Report day")).toHaveValue("2026-12-12");
    await userEvent.click(screen.getByRole("button", { name: "Previous day" }));
    expect(await screen.findByText("No email report was written that day.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Previous day" }));
    expect(await screen.findByText("Email report, Thu 10 Dec.")).toBeInTheDocument();
  });

  it("gives anyone else the reports' counts", async () => {
    serve({
      [NEEDS]: [[200, page({ may_read: false, may_mark: false, rows: [], total: 0 })]],
      [REPORTS]: [[403, { detail: "board.not_allowed" }]],
      "/api/workspaces/eva/board/email-reports": [[200, { messages: [{ ...NEWER, body: "Email report, counts only.", detail_hidden: true }] }]],
    });
    show();
    expect(await screen.findByText("Email report, counts only.")).toBeInTheDocument();
  });

  it("folds the settings behind one button, and the look-again tool shows only when there is something to look at", async () => {
    serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      "/api/workspaces/eva/email-retriage/read": [[200, { may_read: true, may_ask: true, unread: 0, asked: 0, marked: 0 }]],
    });
    show();
    expect(screen.queryByText("Emails the model missed")).toBeNull();
    await userEvent.click(await screen.findByRole("button", { name: "Email settings" }));
    expect(screen.getByRole("button", { name: "Hide email settings" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.queryByText("Emails the model missed")).toBeNull();
  });
});
