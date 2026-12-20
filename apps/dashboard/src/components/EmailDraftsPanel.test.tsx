import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { EmailDraft, EmailDrafts, EmailSend, EmailSends } from "../api";
import { EmailDraftGrant, EmailDraftsPanel } from "./EmailDraftsPanel";

const ID = "11111111-2222-4333-8444-555555555555";
const EMAIL = "33333333-2222-4333-8444-555555555555";
const AGENT = "44444444-2222-4333-8444-555555555555";
const BASE = `/api/workspaces/eva/email-drafts/${ID}`;
const SENDING =
  "Approve and send needs a sender added to this mailbox on the Connectors tab; without one, copy the text and send it yourself from Gmail or Outlook.";
const draft: EmailDraft = {
  id: ID,
  created_at: "2026-12-07T09:00:00Z",
  to: "customer@example.com",
  body: "Hi, it ships today. <img src=x onerror=alert(1)> https://example.com",
  edited_by: null,
  written_by: null,
  tainted: true,
  held: false,
  leak_hits: [],
  email: {
    id: EMAIL,
    received_at: "2026-12-07T08:00:00Z",
    sender: "customer@example.com",
    subject: "Where is my order?",
    body: "<script>alert(1)</script> Please help.",
    attachments: 1,
    mail_class: "L4",
    category: "money",
    rule_ids: ["severe.money"],
    connector: "gmail",
    shared: false,
  },
};
const page = (drafts: EmailDraft[], may_read = true): EmailDrafts => ({
  waiting: drafts.length || 1,
  may_read,
  sending: SENDING,
  drafts,
});

type Route = [status: number, body: unknown];

const SENDS_PATH = "/api/workspaces/eva/email-sends/read";

function serve(count: number, read: EmailDrafts, replies: Record<string, Route[]> = {}, sends?: EmailSends) {
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    if (init?.method !== "POST") {
      const body = path.endsWith("/email-draft-grants")
        ? { agents: [] }
        : { waiting: count, may_read: false, sending: SENDING, drafts: [] };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    }
    if (path.endsWith("/email-drafts/read")) return Promise.resolve(new Response(JSON.stringify(read), { status: 200 }));
    if (path === SENDS_PATH) {
      return Promise.resolve(new Response(JSON.stringify(sends ?? { detail: "email_send.not_available" }), { status: sends ? 200 : 503 }));
    }
    const [status, body] = replies[path]?.shift() ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posts(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][])
    .filter(([path, init]) => init?.method === "POST" && path !== SENDS_PATH)
    .map(([path, init]) => ({ path, body: JSON.parse((init?.body as string | undefined) ?? "{}") as unknown }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("EmailDraftsPanel", () => {
  it("shows the email and the draft as plain text, with no send button", async () => {
    serve(1, page([draft]));
    const { container } = render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Where is my order?")).toBeInTheDocument();
    expect(screen.getByText(draft.body)).toBeInTheDocument(); // the words, not markup
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("a")).toBeNull(); // no auto-links
    expect(screen.getByText(/L4 severe \(money\)/)).toBeInTheDocument();
    expect(screen.getByText("Rules: severe.money")).toBeInTheDocument();
    expect(screen.getByText(/drafted by its agents, or written by an owner or admin on the Email tab/)).toBeInTheDocument();
    expect(screen.getByText(/Approve and send needs a sender added/)).toBeInTheDocument();
    expect(screen.queryByText(/later step/)).toBeNull();
    expect(screen.queryByRole("button", { name: /approve|send/i })).toBeNull();
    expect(screen.getByRole("button", { name: "Copy text" })).toBeInTheDocument();
  });

  it("tells members the count only and asks for no drafts when none wait", async () => {
    const fetch = serve(2, page([], false));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/Only owners and admins can read/)).toBeInTheDocument();
    cleanup();
    const none = serve(0, page([]));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("No reply drafts waiting.")).toBeInTheDocument();
    expect(screen.getByText(/sends one with approve and send and their passkey/)).toBeInTheDocument(); // the page's own words
    expect(posts(none)).toEqual([]); // nothing was asked for the drafts themselves
    expect(posts(fetch).map((p) => p.path)).toEqual(["/api/workspaces/eva/email-drafts/read"]);
  });

  it("copies the text and counts the copy, and hides Copy for a held draft", async () => {
    const writeText = vi.fn(() => Promise.resolve());
    const fetch = serve(1, page([draft]), { [`${BASE}/copied`]: [[200, { verdict: "email_draft.copied", detail: null, page: page([draft]) }]] });
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Copy text" }));
    expect(writeText).toHaveBeenCalledWith(draft.body);
    expect(await screen.findByText(/Copied. Paste it/)).toBeInTheDocument();
    expect(posts(fetch).map((p) => p.path)).toContain(`${BASE}/copied`);
    cleanup();
    serve(1, page([{ ...draft, held: true, leak_hits: ["email"] }]));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/Held by the leak check: email/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Copy text" })).toBeNull();
  });

  it("says so when the browser will not copy", async () => {
    serve(1, page([draft]));
    vi.stubGlobal("navigator", { clipboard: { writeText: () => Promise.reject(new Error("no")) } });
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Copy text" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/copy it by hand/);
  });

  it("saves an edit as a new draft and says why a refused one was refused", async () => {
    const edited = { ...draft, id: EMAIL, body: "My own words.", edited_by: "user:x" };
    const fetch = serve(1, page([draft]), {
      [`${BASE}/edit`]: [
        [409, { detail: "email.link_not_allowed" }],
        [200, { verdict: "email_draft.edited", detail: null, page: page([edited]) }],
      ],
    });
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const box = screen.getByLabelText(/Your reply/);
    await userEvent.clear(box);
    await userEvent.type(box, "My own words.");
    await userEvent.click(screen.getByRole("button", { name: "Save as a new draft" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Links are not allowed/);
    await userEvent.click(screen.getByRole("button", { name: "Save as a new draft" }));
    expect(await screen.findByText("Edited by a person")).toBeInTheDocument();
    expect(posts(fetch).filter((p) => p.path === `${BASE}/edit`)[0]?.body).toEqual({ body: "My own words." });
  });

  it("cancels an edit and rejects a draft at once", async () => {
    const fetch = serve(1, page([draft]), {
      [`${BASE}/reject`]: [[200, { verdict: "email_draft.rejected", detail: null, page: { ...page([]), waiting: 0 } }]],
    });
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(await screen.findByText("Rejected. Nothing was sent.")).toBeInTheDocument();
    expect(posts(fetch).map((p) => p.path)).toContain(`${BASE}/reject`);
  });

  it("shows why the drafts could not be read", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: "email_draft.store_unavailable" }), { status: 503 }))),
    );
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/did not answer/)).toBeInTheDocument();
  });
});

describe("EmailDraftsPanel approve and send", () => {
  class FakeCredential {
    toJSON() {
      return { id: "cred" };
    }
  }
  function passkeys() {
    vi.stubGlobal(
      "PublicKeyCredential",
      Object.assign(FakeCredential, {
        parseCreationOptionsFromJSON: (o: unknown) => o,
        parseRequestOptionsFromJSON: (o: unknown) => o,
      }),
    );
    vi.stubGlobal("navigator", { credentials: { get: () => Promise.resolve(new FakeCredential()) } });
    vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
  }
  const routine = { ...draft, email: draft.email && { ...draft.email, mail_class: "L2", category: null, rule_ids: [] } };
  const one = (state: string, says: string, action = ID): EmailSend => ({
    action_id: action,
    connector: "gmail",
    email_id: EMAIL,
    state,
    reached: state === "maybe" ? "maybe" : null,
    code: null,
    says,
    approved_at: "2026-12-07T09:30:00Z",
    finished_at: null,
  });
  const sends = (live: boolean, list: EmailSend[] = [], shared = false): EmailSends => ({
    may_read: true,
    senders: { gmail: live },
    sends: list,
    shared_senders: { gmail: live && shared },
  });

  it("offers Approve and send only with a live sender and a draft that passed the leak check", async () => {
    serve(1, page([routine]), {}, sends(true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("button", { name: "Approve and send" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy text" })).toBeInTheDocument(); // still there
    cleanup();
    serve(1, page([routine]), {}, sends(false));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("button", { name: "Copy text" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve and send" })).toBeNull();
    cleanup();
    serve(1, page([{ ...routine, held: true }]), {}, sends(true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/Held by the leak check/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve and send" })).toBeNull();
  });

  it("marks a reply a person wrote themselves and offers it the same Approve and send", async () => {
    serve(1, page([{ ...routine, written_by: "user:x", tainted: false }]), {}, sends(true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Written by a person")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve and send" })).toBeInTheDocument();
    expect(screen.queryByText("Edited by a person")).toBeNull();
  });

  it("marks a reply the chat wrote with the person it wrote it for (ADR-SEC-002 amendment e)", async () => {
    const byChat: EmailDraft = { ...routine, written_by: "user:x", via: "chat", writer_name: "Sam Example", tainted: true };
    serve(1, page([byChat]), {}, sends(true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Written by the chat for Sam Example")).toBeInTheDocument();
    expect(screen.getByText("Made after reading outside text")).toBeInTheDocument();
    expect(screen.queryByText("Written by a person")).toBeNull();
    expect(screen.getByRole("button", { name: "Approve and send" })).toBeInTheDocument();
    cleanup();
    serve(1, page([{ ...byChat, writer_name: null }]), {}, sends(true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Written by the chat for a person")).toBeInTheDocument();
  });

  it("offers Approve and send for a shared mailbox's email only when the sender may reply from shared mailboxes", async () => {
    const fromShared: EmailDraft = { ...routine, email: routine.email && { ...routine.email, shared: true } };
    serve(1, page([fromShared]), {}, sends(true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("button", { name: "Copy text" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve and send" })).toBeNull();
    cleanup();
    serve(1, page([fromShared]), {}, sends(true, [], true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("button", { name: "Approve and send" })).toBeInTheDocument();
  });

  it("says a severe draft is the owner's to approve, with the rules that fired", async () => {
    serve(1, page([draft]), {}, sends(true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/Severe: only the owner can approve/)).toHaveTextContent("severe.money");
  });

  it("shows why a reply cannot be sent, and signs nothing", async () => {
    const get = vi.fn();
    serve(1, page([routine]), {
      [`${BASE}/send/options`]: [[200, { ready: false, options: null, code: "email.names_check_off", says: "The customer-name check is off." }]],
    }, sends(true));
    vi.stubGlobal("navigator", { credentials: { get } });
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve and send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The customer-name check is off.");
    expect(get).not.toHaveBeenCalled();
  });

  it("signs exactly that reply with Windows Hello, sends it and shows the result", async () => {
    passkeys();
    const after = sends(true, [one("sent", "Sent.")]);
    const fetch = serve(1, page([routine]), {
      [`${BASE}/send/options`]: [[200, { ready: true, options: { challenge: "c" }, code: null, says: null }]],
      [`${BASE}/send`]: [[200, { sent: true, code: "email.sent", says: "Sent.", reached: "yes", sends: after }]],
    }, sends(true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve and send" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Sent.");
    expect(posts(fetch).find((p) => p.path === `${BASE}/send`)?.body).toEqual({ credential: { id: "cred" } });
    expect(screen.getByRole("region", { name: "Recent sends" })).toHaveTextContent("Sent");
  });

  it("shows a refusal at send time as plain words", async () => {
    passkeys();
    serve(1, page([routine]), {
      [`${BASE}/send/options`]: [[200, { ready: true, options: { challenge: "c" }, code: null, says: null }]],
      [`${BASE}/send`]: [
        [200, { sent: false, code: "email.already_answered", says: "Someone already replied.", reached: null, sends: sends(true) }],
      ],
    }, sends(true));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve and send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Someone already replied.");
  });

  it("badges each send's state", async () => {
    const list = [
      one("sending", "Being sent.", "a1111111-2222-4333-8444-555555555555"),
      one("sent", "Sent.", "a2111111-2222-4333-8444-555555555555"),
      one("failed", "Not sent.", "a3111111-2222-4333-8444-555555555555"),
      one("maybe", "It may have been sent.", "a4111111-2222-4333-8444-555555555555"),
    ];
    serve(1, page([routine]), {}, sends(true, list));
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    const region = await screen.findByRole("region", { name: "Recent sends" });
    for (const label of ["Sending", "Sent", "Failed", "May have been sent, checking"]) {
      expect(region).toHaveTextContent(label);
    }
    expect(region).toHaveTextContent("It may have been sent.");
  });
});

describe("EmailDraftGrant", () => {
  function grants(given: string[], replies: Record<string, Route[]> = {}) {
    const fetch = vi.fn((path: string, init?: RequestInit) => {
      if (init?.method !== "POST") return Promise.resolve(new Response(JSON.stringify({ agents: given }), { status: 200 }));
      const [status, body] = replies[path]?.shift() ?? [404, { detail: "nope" }];
      return Promise.resolve(new Response(JSON.stringify(body), { status }));
    });
    vi.stubGlobal("fetch", fetch);
    return fetch;
  }
  const PATH = `/api/workspaces/eva/agents/${AGENT}/email-draft`;

  it("asks for Windows Hello to allow drafts, and stops them at once", async () => {
    class FakeCredential {
      toJSON() {
        return { id: "cred" };
      }
    }
    vi.stubGlobal(
      "PublicKeyCredential",
      Object.assign(FakeCredential, {
        parseCreationOptionsFromJSON: (o: unknown) => o,
        parseRequestOptionsFromJSON: (o: unknown) => o,
      }),
    );
    vi.stubGlobal("navigator", { credentials: { get: () => Promise.resolve(new FakeCredential()) } });
    vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
    const fetch = grants([], {
      [PATH]: [
        [409, { detail: "tool_grant.needs_passkey" }],
        [200, { agents: [AGENT] }],
      ],
      [`${PATH}/options`]: [[200, { options: { challenge: "c" } }]],
      [`${PATH}/remove`]: [[200, { agents: [] }]],
    });
    render(<EmailDraftGrant slug="eva" agentId={AGENT} title="Support" />);
    await userEvent.click(await screen.findByRole("button", { name: /Allow email drafts/ }));
    expect(await screen.findByText(/Support may draft email replies/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Stop email drafts" }));
    expect(await screen.findByText(/may not draft email replies yet/)).toBeInTheDocument();
    expect(posts(fetch).map((p) => p.path)).toEqual([PATH, `${PATH}/options`, PATH, `${PATH}/remove`]);
  });

  it("says why a grant was refused, and shows nothing when grants cannot be read", async () => {
    grants([AGENT], { [`${PATH}/remove`]: [[409, { detail: "tool_grant.not_allowed" }]] });
    render(<EmailDraftGrant slug="eva" agentId={AGENT} title="Support" />);
    await userEvent.click(await screen.findByRole("button", { name: "Stop email drafts" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Only owners and admins/);
    cleanup();
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(new Response("{}", { status: 503 }))));
    const { container } = render(<EmailDraftGrant slug="eva" agentId={AGENT} title="Support" />);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(container).toBeEmptyDOMElement();
  });
});

describe("EmailDraftsPanel and the customer-name check (white label G24)", () => {
  const held: EmailDraft = { ...draft, held: true, leak_hits: ["no_name_list"] };

  it("says the check is not set up, why drafts are held, and links to where it is set up", async () => {
    const setUp = vi.fn();
    serve(1, { ...page([held]), name_check: false });
    render(<EmailDraftsPanel slug="eva" name="Eva" onSetUpNames={setUp} />);
    expect(await screen.findByText("The customer-name check is not set up, so every draft is held.")).toBeInTheDocument();
    expect(screen.getByText("Held by the leak check: the customer-name check is not set up")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Set up the customer-name check" }));
    expect(setUp).toHaveBeenCalledOnce();
  });

  it("with the check on, says names could not be read, or that an old hold needs an edit", async () => {
    serve(1, { ...page([held, { ...held, id: EMAIL, leak_hits: [] }]), name_check: true });
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Held by the leak check: the customer names could not be read")).toBeInTheDocument();
    expect(screen.getByText(/held when it was drafted; edit it to check it again/)).toBeInTheDocument();
    expect(screen.queryByText(/is not set up, so every draft is held/)).toBeNull();
  });

  it("says an empty list holds every reply and links to Customer names (8 Dec 2026)", async () => {
    const setUp = vi.fn();
    serve(1, { ...page([held]), name_check: true, names: "empty" });
    render(<EmailDraftsPanel slug="eva" name="Eva" onSetUpNames={setUp} />);
    expect(await screen.findByText(/The customer-name list is empty, so every email reply is held/)).toBeInTheDocument();
    expect(screen.getByText("Held by the leak check: the customer-name list is empty")).toBeInTheDocument();
    expect(screen.queryByText(/is not set up, so every draft is held/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Open Customer names" }));
    expect(setUp).toHaveBeenCalledOnce();
  });

  it("says nothing about an empty list once the owner confirmed there are no customer names", async () => {
    serve(1, { ...page([draft]), name_check: true, names: "confirmed_none", no_names_at: "2026-12-08T10:00:00+00:00" });
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Leak check passed")).toBeInTheDocument();
    expect(screen.queryByText(/customer-name list is empty/)).toBeNull();
  });

  it("shows the banner without a link when there is nowhere to go", async () => {
    serve(1, { ...page([held]), name_check: false });
    render(<EmailDraftsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/is not set up, so every draft is held/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Set up the customer-name check" })).toBeNull();
  });
});
