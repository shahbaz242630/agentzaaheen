import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, type AllWaiting, type BoardMessage, type NeedsYou, type NeedsYouRow, type SharedMailboxes } from "../api";
import { PasskeyProblem } from "../passkey";
import { EmailTab } from "./EmailTab";

const passkey = vi.hoisted(() => ({ markAll: vi.fn() }));
vi.mock("../passkey", async (original) => ({
  ...(await original<typeof import("../passkey")>()),
  markAllWithPasskey: passkey.markAll,
}));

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
  shared: false,
  shared_reply: false,
  reply_ready: false,
  suggestion: null,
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
  shared: false,
  shared_reply: false,
  reply_ready: false,
  suggestion: null,
};
const page = (changes: Partial<NeedsYou> = {}): NeedsYou => ({
  may_read: true,
  may_mark: true,
  may_write: true,
  window_days: 7,
  waiting_today: 2,
  severe_today: 1,
  total: 2,
  rows: [SEVERE, ALERT],
  marked: 0,
  unmarked: 0,
  marked_at: null,
  may_mark_all: false,
  all_waiting: null,
  ...changes,
});
// What Mark all would take: the moment the list was read keeps its microseconds (sent back exactly as written).
const WAITING: AllWaiting = {
  as_of: "2026-12-19T09:00:00.123456Z",
  total: 813,
  recent: 241,
  older: 572,
  severe: 595,
  limit: 5000,
};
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
const SHARED = "/api/workspaces/eva/emails/shared/read";
// An Outlook connection that chose "Also read shared mailboxes", with two shared mailboxes (all made up here).
const HELP = {
  address: "help@example.com",
  display_name: null as string | null,
  added_at: "2026-12-14T08:00:00Z",
  last_checked_at: "2026-12-14T09:00:00Z",
  problem: null,
};
const OUTLOOK = {
  connector: "outlook",
  address: "team@example.com",
  opted_in: true,
  live: true,
  replies: false,
  mailboxes: [
    HELP,
    { ...HELP, address: "sales@example.com", problem: "Microsoft refused to open it: the signed-in account may have lost Full Access to it in Exchange." },
  ],
};
const shared = (changes: Partial<SharedMailboxes> = {}): SharedMailboxes => ({
  may_read: true,
  may_change: true,
  limit: 10,
  connections: [OUTLOOK],
  ...changes,
});
const REPORTS = "/api/workspaces/eva/board/email-reports/read";

function show() {
  render(<EmailTab slug="eva" name="Eva" drafts={2} onOpenProposals={() => undefined} />);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  passkey.markAll.mockReset();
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
      mailbox: null,
      shared: false,
      reply_ready: false,
    };
    const fetch = serve({
      [NEEDS]: [[200, page({ rows: [SEVERE], total: 1 })]],
      [REPORTS]: [[200, { messages: [] }]],
      [MARKED]: [
        [200, { may_read: true, may_mark: true, may_write: true, window_days: 7, total: 1, rows: [row] }],
        [200, { may_read: true, may_mark: true, may_write: true, window_days: 7, total: 0, rows: [] }],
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

  it("says an email of a shared mailbox opens there and is answered from Outlook", async () => {
    const fromShared: NeedsYouRow = {
      ...SEVERE,
      id: "00000000-0000-4000-8000-00000000e005",
      provider: "Outlook",
      open_url: "https://outlook.office365.com/owa/help@example.com/?ItemID=AAMk&exvsurl=1&viewmodel=ReadMessageItem",
      mailbox: "help@example.com",
      shared: true,
    };
    serve({ [NEEDS]: [[200, page({ rows: [fromShared], total: 1 })]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    const open = await screen.findByRole("link", { name: "Open in Outlook (help@example.com)" });
    expect(open).toHaveAttribute("href", fromShared.open_url);
    expect(screen.getByText("Reply from Outlook: sending from this shared mailbox is not set up here.")).toBeInTheDocument();
  });

  it("points a shared mailbox's email to the normal reply flow once the connection can send from it", async () => {
    const fromShared: NeedsYouRow = {
      ...SEVERE,
      id: "00000000-0000-4000-8000-00000000e006",
      provider: "Outlook",
      open_url: "https://outlook.office365.com/owa/help@example.com/?ItemID=AAMk&exvsurl=1&viewmodel=ReadMessageItem",
      mailbox: "help@example.com",
      shared: true,
      shared_reply: true,
    };
    serve({ [NEEDS]: [[200, page({ rows: [fromShared], total: 1 })]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    expect(
      await screen.findByText("A reply goes from help@example.com: approve its draft under Email reply drafts."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Reply from Outlook/)).toBeNull();
  });

  it("lets an admin write a reply to an email whose mailbox can send, saved as a draft with the words only", async () => {
    const ready: NeedsYouRow = { ...SEVERE, reply_ready: true };
    const write = `/api/workspaces/eva/emails/${SEVERE.id}/reply-draft`;
    const stepped = {
      verdict: "email_draft.written",
      detail: null,
      page: { waiting: 1, may_read: true, sending: "", drafts: [], name_check: true, names: "listed", no_names_at: null },
    };
    const fetch = serve({
      [NEEDS]: [[200, page({ rows: [ready, ALERT] })]],
      [REPORTS]: [[200, { messages: [] }]],
      [write]: [[200, stepped]],
    });
    const opened = vi.fn();
    render(<EmailTab slug="eva" name="Eva" drafts={2} onOpenProposals={opened} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Write a reply: <b>Refund</b> please" }));
    // Only the email whose mailbox has a live sender offers it.
    expect(screen.queryByRole("button", { name: /Write a reply: Cloud alert/ })).toBeNull();
    const save = screen.getByRole("button", { name: "Save as draft" });
    expect(save).toBeDisabled(); // no words yet
    await user.type(screen.getByLabelText(/Your reply to billing@example.com/), "Hello, it is on its way.");
    await user.click(save);
    expect(
      await screen.findByText(/Saved as a draft. It is sent only when you approve it with Windows Hello/),
    ).toBeInTheDocument();
    const call = fetch.mock.calls.find(([path]) => path === write) as unknown as [string, { body: string }] | undefined;
    expect(call).toBeDefined();
    expect(JSON.parse(call?.[1].body ?? "{}")).toEqual({ body: "Hello, it is on its way." }); // never an address
    expect(screen.queryByRole("textbox")).toBeNull(); // the box closed
    await user.click(screen.getByRole("button", { name: "Open Email reply drafts" }));
    expect(opened).toHaveBeenCalledOnce();
  });

  it("says in plain words why a reply was not saved, and keeps the words", async () => {
    const ready: NeedsYouRow = { ...SEVERE, reply_ready: true };
    serve({
      [NEEDS]: [[200, page({ rows: [ready], total: 1 })]],
      [REPORTS]: [[200, { messages: [] }]],
      [`/api/workspaces/eva/emails/${SEVERE.id}/reply-draft`]: [[409, { detail: "email_draft.no_sender" }]],
    });
    show();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Write a reply: <b>Refund</b> please" }));
    await user.type(screen.getByRole("textbox"), "Hi.");
    await user.click(screen.getByRole("button", { name: "Save as draft" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Add a sender on the Connectors tab first");
    expect(screen.getByRole("textbox")).toHaveValue("Hi.");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("offers no Write a reply to a person who may not write one, or when no reply could be sent", async () => {
    const ready: NeedsYouRow = { ...SEVERE, reply_ready: true };
    serve({ [NEEDS]: [[200, page({ rows: [ready], total: 1, may_write: false })]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    await screen.findByRole("list", { name: "Emails that need you" });
    expect(screen.queryByRole("button", { name: /Write a reply/ })).toBeNull();
  });

  it("offers Write a reply on a marked email whose mailbox can send", async () => {
    const MARKED = "/api/workspaces/eva/emails/marked/read";
    const row = {
      id: ALERT.id,
      mail_class: "L3",
      received_at: ALERT.received_at,
      sender: "alerts@example.com",
      subject: "Cloud alert at 7:50 AM",
      mark: "dealt_with",
      marked_by: "user:owner",
      marked_at: "2026-12-12T09:00:00Z",
      repeats: 1,
      mailbox: null,
      shared: false,
      reply_ready: true,
    };
    const write = `/api/workspaces/eva/emails/${ALERT.id}/reply-draft`;
    const fetch = serve({
      [NEEDS]: [[200, page({ rows: [], total: 0 })]],
      [REPORTS]: [[200, { messages: [] }]],
      [MARKED]: [[200, { may_read: true, may_mark: true, may_write: true, window_days: 7, total: 1, rows: [row] }]],
      [write]: [
        [
          200,
          {
            verdict: "email_draft.written",
            detail: null,
            page: { waiting: 1, may_read: true, sending: "", drafts: [], name_check: true, names: "listed", no_names_at: null },
          },
        ],
      ],
    });
    const opened = vi.fn();
    render(<EmailTab slug="eva" name="Eva" drafts={null} onOpenProposals={opened} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Marked emails" }));
    const list = await screen.findByRole("list", { name: "Marked emails" });
    await user.click(within(list).getByRole("button", { name: "Write a reply: Cloud alert at 7:50 AM" }));
    await user.type(within(list).getByLabelText(/Your reply to alerts@example.com, from this mailbox/), "Thanks, done.");
    await user.click(within(list).getByRole("button", { name: "Save as draft" }));
    expect(await within(list).findByText(/Saved as a draft/)).toBeInTheDocument();
    const call = fetch.mock.calls.find(([path]) => path === write) as unknown as [string, { body: string }] | undefined;
    expect(JSON.parse(call?.[1].body ?? "{}")).toEqual({ body: "Thanks, done." });
    await user.click(within(list).getByRole("button", { name: "Open Email reply drafts" }));
    expect(opened).toHaveBeenCalledOnce();
  });

  it("lists recent emails, waiting or not, and offers Write a reply where a reply could be sent", async () => {
    const RECENT = "/api/workspaces/eva/emails/recent/read";
    const routine = {
      id: "00000000-0000-4000-8000-00000000e010",
      mail_class: "L1",
      received_at: "2026-12-12T08:30:00Z",
      sender: "someone@example.com",
      subject: "Thanks for the order",
      mark: null,
      provider: "Gmail",
      open_url: "https://mail.google.com/mail/#all/18c2f0a1b2c3d4e6",
      mailbox: "support@example.com",
      shared: false,
      shared_reply: false,
      reply_ready: true,
    };
    const unsorted = { ...routine, id: "00000000-0000-4000-8000-00000000e011", mail_class: null, subject: "Hello there", mark: "not_important", open_url: null, provider: null, reply_ready: false };
    const write = `/api/workspaces/eva/emails/${routine.id}/reply-draft`;
    serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [RECENT]: [[200, { may_read: true, may_write: true, window_days: 7, total: 3, rows: [routine, unsorted] }]],
      [write]: [[409, { detail: "email_draft.email_gone" }]],
    });
    show();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Recent emails" }));
    const list = await screen.findByRole("list", { name: "Recent emails" });
    expect(list).toHaveTextContent("Routine");
    expect(list).toHaveTextContent("Not sorted yet");
    expect(list).toHaveTextContent("Not important");
    expect(screen.getByText("Showing the newest 2 of 3.")).toBeInTheDocument();
    expect(within(list).queryByRole("button", { name: "Write a reply: Hello there" })).toBeNull();
    await user.click(within(list).getByRole("button", { name: "Write a reply: Thanks for the order" }));
    await user.type(within(list).getByRole("textbox"), "Hi.");
    await user.click(within(list).getByRole("button", { name: "Save as draft" }));
    expect(await within(list).findByRole("alert")).toHaveTextContent("That email is no longer stored here.");
    expect(within(list).getByRole("textbox")).toHaveValue("Hi.");
  });

  it("offers no Recent emails to a person who may not read the senders, and says when it could not be read", async () => {
    serve({ [NEEDS]: [[200, page({ may_read: false, rows: [] })]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    await screen.findByText(/Only the project's owners and admins see which emails wait/);
    expect(screen.queryByRole("button", { name: "Recent emails" })).toBeNull();
    cleanup();
    serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      ["/api/workspaces/eva/emails/recent/read"]: [[503, { detail: "email_marks.store_unavailable" }]],
    });
    show();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Recent emails" }));
    expect(await screen.findByText("The database did not answer. Is it running?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Hide recent emails" }));
  });

  it("says whether replies to the shared mailboxes go from here", async () => {
    serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [SHARED]: [[200, shared({ connections: [{ ...OUTLOOK, replies: true }] })]],
    });
    show();
    expect(await screen.findByText(/goes from that same shared mailbox once you approve and send it/)).toBeInTheDocument();
    expect(screen.queryByText(/reply from Outlook/)).toBeNull();
  });

  it("says to reply from Outlook only while a shared mailbox cannot reply from here", async () => {
    serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [SHARED]: [[200, shared({ connections: [{ ...OUTLOOK, replies: false }] })]],
    });
    show();
    expect(await screen.findByText(/Replies cannot go from these shared mailboxes yet, so reply from Outlook/)).toBeInTheDocument();
    expect(screen.queryByText(/goes from that same shared mailbox/)).toBeNull();
  });

  it("says how to let Outlook read shared mailboxes when the connection did not choose it", async () => {
    serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [SHARED]: [[200, shared({ connections: [{ ...OUTLOOK, opted_in: false, mailboxes: [] }] })]],
    });
    show();
    expect(await screen.findByText("Reconnect Outlook with 'Also read shared mailboxes' to add them.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Shared mailbox's address")).toBeNull();
  });

  it("lists the shared mailboxes with their last check or problem, in the strip too", async () => {
    serve({ [NEEDS]: [[200, page()]], [REPORTS]: [[200, { messages: [] }]], [SHARED]: [[200, shared()]] });
    show();
    const list = await screen.findByRole("list", { name: "Shared mailboxes of Outlook (team@example.com)" });
    const [help, sales] = within(list).getAllByRole("listitem") as [HTMLElement, HTMLElement];
    expect(help).toHaveTextContent("help@example.com");
    expect(help).toHaveTextContent("last checked");
    expect(sales).toHaveTextContent("Microsoft refused to open it");
    expect(screen.getByRole("region", { name: "Mailbox" })).toHaveTextContent("sales@example.com");
    expect(screen.getByRole("region", { name: "Mailbox" })).toHaveTextContent("shared · Microsoft refused to open it");
  });

  it("shows a shared mailbox's own name beside its address, as plain text, and the address alone without one", async () => {
    const named = { ...HELP, display_name: "Help <b>Desk</b> Team" };
    serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [SHARED]: [[200, shared({ connections: [{ ...OUTLOOK, mailboxes: [named, { ...HELP, address: "sales@example.com" }] }] })]],
    });
    show();
    const list = await screen.findByRole("list", { name: "Shared mailboxes of Outlook (team@example.com)" });
    const [help, sales] = within(list).getAllByRole("listitem") as [HTMLElement, HTMLElement];
    expect(within(help).getByText("Help <b>Desk</b> Team")).toBeInTheDocument(); // the words, never markup
    expect(help.querySelector("b")).toBeNull();
    expect(sales.textContent).toMatch(/^sales@example\.comlast checked/);
  });

  it("reads the shared mailboxes again on a timer, so each last check moves on without a reload", async () => {
    const later = shared({ connections: [{ ...OUTLOOK, mailboxes: [{ ...HELP, last_checked_at: null, problem: "It moved on." }] }] });
    const fetch = serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [SHARED]: [[200, shared()], [200, later]],
    });
    render(<EmailTab slug="eva" name="Eva" drafts={2} onOpenProposals={() => undefined} sharedPollMs={20} />);
    await screen.findByRole("list", { name: /Shared mailboxes of/ });
    expect(await screen.findAllByText("It moved on.")).not.toHaveLength(0);
    const reads = (fetch.mock.calls as unknown as [string][]).filter(([p]) => p === SHARED).length;
    expect(reads).toBeGreaterThanOrEqual(2);
  });

  it("adds a shared mailbox for the owner and shows the server's plain words", async () => {
    const added = shared({
      connections: [{ ...OUTLOOK, mailboxes: [...OUTLOOK.mailboxes, { ...HELP, address: "billing@example.com" }] }],
    });
    const fetch = serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [SHARED]: [[200, shared()]],
      "/api/workspaces/eva/emails/shared/add": [
        [200, { done: true, code: "email_shared.added", says: "Added. Its new emails are read from now on.", page: added }],
      ],
    });
    show();
    await userEvent.type(await screen.findByLabelText("Shared mailbox's address"), "billing@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("Added. Its new emails are read from now on.")).toBeInTheDocument();
    expect(screen.getByRole("list", { name: /Shared mailboxes of/ })).toHaveTextContent("billing@example.com");
    const call = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(([p]) => p.endsWith("/shared/add"));
    expect(JSON.parse((call?.[1]?.body as string | undefined) ?? "{}")).toEqual({
      connector: "outlook",
      address: "billing@example.com",
    });
  });

  it("shows a refusal's plain words when a shared mailbox cannot be read", async () => {
    serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [SHARED]: [[200, shared()]],
      "/api/workspaces/eva/emails/shared/add": [
        [200, { done: false, code: "email_shared.no_access", says: "The signed-in account has no Full Access.", page: shared() }],
      ],
    });
    show();
    await userEvent.type(await screen.findByLabelText("Shared mailbox's address"), "other@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The signed-in account has no Full Access.");
  });

  it("removes a shared mailbox, and an admin sees the list without changing it", async () => {
    const fetch = serve({
      [NEEDS]: [[200, page()]],
      [REPORTS]: [[200, { messages: [] }]],
      [SHARED]: [[200, shared()]],
      "/api/workspaces/eva/emails/shared/remove": [
        [200, { done: true, code: "email_shared.removed", says: "Removed.", page: shared({ connections: [{ ...OUTLOOK, mailboxes: [] }] }) }],
      ],
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Remove help@example.com" }));
    expect(await screen.findByText("Removed.")).toBeInTheDocument();
    expect(screen.getByText("No shared mailboxes are read yet.")).toBeInTheDocument();
    const call = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(([p]) => p.endsWith("/shared/remove"));
    expect(JSON.parse((call?.[1]?.body as string | undefined) ?? "{}")).toEqual({ connector: "outlook", address: "help@example.com" });
    cleanup();
    serve({ [NEEDS]: [[200, page()]], [REPORTS]: [[200, { messages: [] }]], [SHARED]: [[200, shared({ may_change: false })]] });
    show();
    expect(await screen.findByText("Only the owner can add or remove shared mailboxes.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove/ })).toBeNull();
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

describe("Mark all as Not important", () => {
  const withAll = (changes: Partial<NeedsYou> = {}) => page({ may_mark_all: true, all_waiting: WAITING, ...changes });

  it("is offered only to who may, and only when something waits", async () => {
    serve({ [NEEDS]: [[200, page()]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    await screen.findByRole("list", { name: "Emails that need you" });
    expect(screen.queryByRole("button", { name: "Mark all as Not important" })).toBeNull();
    cleanup();
    serve({ [NEEDS]: [[200, withAll({ all_waiting: { ...WAITING, total: 0, recent: 0, older: 0, severe: 0 } })]] });
    show();
    await screen.findByRole("list", { name: "Emails that need you" });
    expect(screen.queryByRole("button", { name: "Mark all as Not important" })).toBeNull();
  });

  it("asks first with the numbers, signs exactly the list's moment, and offers Undo for the whole press", async () => {
    const fetch = serve({
      [NEEDS]: [[200, withAll()]],
      [REPORTS]: [[200, { messages: [] }]],
      "/api/workspaces/eva/emails/mark-all/undo": [[200, withAll({ unmarked: 813 })]],
    });
    passkey.markAll.mockResolvedValue({
      page: page({ rows: [], total: 0 }),
      marked: 813,
      marked_at: "2026-12-19T09:01:00.654321Z",
      remaining: 0,
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Mark all as Not important" }));
    const ask = screen.getByRole("group", { name: "Mark all as Not important" });
    expect(ask).toHaveTextContent(
      "Mark all 813 waiting emails as Not important? (241 from the last 7 days, 572 older; 595 rated severe). You can undo this.",
    );
    expect(ask).not.toHaveTextContent("press again for the rest");
    await userEvent.click(within(ask).getByRole("button", { name: "Yes, mark all" }));
    expect(passkey.markAll).toHaveBeenCalledWith("eva", "2026-12-19T09:00:00.123456Z");
    expect(await screen.findByText(/813 emails marked not important: off this list/)).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Mark all as Not important" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(await screen.findByText("813 emails back on the list and in Home's Action required.")).toBeInTheDocument();
    const call = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(([p]) => p.endsWith("/mark-all/undo"));
    expect(JSON.parse((call?.[1]?.body as string | undefined) ?? "{}")).toEqual({ marked_at: "2026-12-19T09:01:00.654321Z" });
  });

  it("says how many are left over the cap, and Cancel closes the question", async () => {
    serve({
      [NEEDS]: [[200, withAll({ all_waiting: { ...WAITING, total: 6200, recent: 200, older: 6000, severe: 1 } })]],
      [REPORTS]: [[200, { messages: [] }]],
    });
    passkey.markAll.mockResolvedValue({ page: withAll(), marked: 5000, marked_at: "2026-12-19T09:01:00Z", remaining: 1200 });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Mark all as Not important" }));
    expect(screen.getByText("One press marks the oldest 5,000; press again for the rest.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("group", { name: "Mark all as Not important" })).toBeNull();
    expect(passkey.markAll).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Mark all as Not important" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, mark all" }));
    expect(
      await screen.findByText(/5,000 emails marked not important.*1,200 more emails still wait: press Mark all again/),
    ).toBeInTheDocument();
  });

  it("says plainly when nothing waited any more, when Windows Hello was closed, or when it is refused", async () => {
    serve({ [NEEDS]: [[200, withAll()]], [REPORTS]: [[200, { messages: [] }]] });
    passkey.markAll
      .mockResolvedValueOnce({ page: withAll(), marked: 0, marked_at: null, remaining: 0 })
      .mockRejectedValueOnce(new PasskeyProblem("cancelled"))
      .mockRejectedValueOnce(new ApiError("/api/workspaces/eva/emails/mark-all", 403, "email_marks.not_allowed"));
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Mark all as Not important" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, mark all" }));
    expect(await screen.findByText("Nothing was waiting any more.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Mark all as Not important" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, mark all" }));
    expect(await screen.findByText(/Windows Hello was closed before confirming/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Yes, mark all" })); // the question stays open
    expect(await screen.findByText("Only the project's owners and admins can mark emails.")).toBeInTheDocument();
  });
});

describe("a lesson's suggestion on a Needs you row (ADR-050)", () => {
  const LESSON_ID = "11111111-2222-4333-8444-555555555555";
  const HINTED: NeedsYouRow = { ...ALERT, suggestion: { lesson_id: LESSON_ID, count: 5 } };
  const MARK = `/api/workspaces/eva/emails/${ALERT.id}/mark`;
  const DISMISS = `/api/workspaces/eva/lessons/${LESSON_ID}/dismiss`;
  const bodyOf = (fetch: ReturnType<typeof serve>, path: string): unknown => {
    const call = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(([p]) => p === path);
    return JSON.parse((call?.[1]?.body as string | undefined) ?? "{}");
  };

  it("shows a quiet hint only on the row a lesson matches; the class stays as it was", async () => {
    serve({ [NEEDS]: [[200, page({ rows: [SEVERE, HINTED] })]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    expect(await screen.findByText("Likely not important: 5 like it were marked.")).toBeInTheDocument();
    expect(screen.getAllByText(/Likely not important/)).toHaveLength(1);
    expect(screen.getByText("High")).toBeInTheDocument();
  });

  it("shows no hint to someone who may not mark", async () => {
    serve({ [NEEDS]: [[200, page({ rows: [HINTED], may_mark: false })]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    await screen.findByText("Cloud alert at 7:50 AM");
    expect(screen.queryByText(/Likely not important/)).toBeNull();
  });

  it("Mark it marks it Not important with the lesson's id, and Undo still works", async () => {
    const fetch = serve({
      [NEEDS]: [[200, page({ rows: [SEVERE, HINTED] })]],
      [REPORTS]: [[200, { messages: [] }]],
      [MARK]: [[200, page({ rows: [SEVERE], total: 1, marked: 94, marked_at: "2026-12-13T09:00:00Z" })]],
      [`/api/workspaces/eva/emails/${ALERT.id}/unmark`]: [[200, page({ rows: [SEVERE, HINTED], unmarked: 94 })]],
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Mark it not important: Cloud alert at 7:50 AM" }));
    expect(await screen.findByText(/94 emails marked not important/)).toBeInTheDocument();
    expect(bodyOf(fetch, MARK)).toEqual({ mark: "not_important", lesson_id: LESSON_ID });
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(await screen.findByText("94 emails back on the list and in Home's Action required.")).toBeInTheDocument();
  });

  it("Not this one tells the lesson and hides the hint for that row only", async () => {
    const fetch = serve({
      [NEEDS]: [[200, page({ rows: [SEVERE, HINTED] })]],
      [REPORTS]: [[200, { messages: [] }]],
      [DISMISS]: [[200, { dismissed: true }]],
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Not this one: Cloud alert at 7:50 AM" }));
    expect(await screen.findByText(/The hint is gone for that email/)).toBeInTheDocument();
    expect(screen.queryByText(/Likely not important/)).toBeNull();
    expect(screen.getByText("Cloud alert at 7:50 AM")).toBeInTheDocument(); // still waits for a person
    expect(bodyOf(fetch, DISMISS)).toEqual({ message_id: ALERT.id });
    expect(fetch.mock.calls.some(([p]) => p === MARK)).toBe(false);
  });

  it("keeps the hint and says so when Not this one fails", async () => {
    serve({
      [NEEDS]: [[200, page({ rows: [HINTED] })]],
      [REPORTS]: [[200, { messages: [] }]],
      [DISMISS]: [[404, { detail: "lesson.unknown" }]],
    });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Not this one: Cloud alert at 7:50 AM" }));
    expect(await screen.findByText("That lesson is not there any more.")).toBeInTheDocument();
    expect(screen.getByText("Likely not important: 5 like it were marked.")).toBeInTheDocument();
  });

  it("reads a row without a suggestion field as no suggestion (an older server)", async () => {
    const older: Partial<NeedsYouRow> = { ...ALERT };
    delete older.suggestion;
    serve({ [NEEDS]: [[200, page({ rows: [older as NeedsYouRow] })]], [REPORTS]: [[200, { messages: [] }]] });
    show();
    expect(await screen.findByText("Cloud alert at 7:50 AM")).toBeInTheDocument();
    expect(screen.queryByText(/Likely not important/)).toBeNull();
  });
});
