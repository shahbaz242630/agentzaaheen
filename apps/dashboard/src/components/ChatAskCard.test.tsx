import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, type ChatAsk, type ChatOpen } from "../api";
import { PasskeyProblem } from "../passkey";
import { askProblem, ChatAskCard, ChatOpenCard } from "./ChatAskCard";

const ID = "00000000-0000-4000-8000-0000000060e0";
const PATH = `/api/chat/asks/${ID}`;
const SIGNED = { id: "signed" };
const ASK: ChatAsk = {
  ask_id: ID,
  kind: "test.note",
  says: 'Write the test note "first" to the audit log. Nothing else changes.',
  may_always: true,
  once_needs_passkey: false,
  expires_at: "2026-12-12T09:10:00Z",
};

type Route = [status: number, body: unknown];

function serve(replies: Record<string, Route[]>) {
  const fetch = vi.fn((path: string) => {
    const [status, body] = replies[path]?.shift() ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posts(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).map(([path, init]) => ({
    path,
    body: JSON.parse((init?.body as string | undefined) ?? "{}") as Record<string, unknown>,
  }));
}

function windowsHello() {
  class FakeCredential {
    toJSON() {
      return SIGNED;
    }
  }
  vi.stubGlobal(
    "PublicKeyCredential",
    Object.assign(FakeCredential, {
      parseCreationOptionsFromJSON: (o: unknown) => ({ parsed: o }),
      parseRequestOptionsFromJSON: (o: unknown) => ({ parsed: o }),
    }),
  );
  vi.stubGlobal("navigator", { credentials: { get: vi.fn(() => Promise.resolve(new FakeCredential())) } });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ChatAskCard", () => {
  it("shows what would happen in the server's words, with three buttons, and nothing is sent until a click", () => {
    const fetch = serve({});
    render(<ChatAskCard ask={ASK} />);
    expect(screen.getByRole("group", { name: "Agent Zaaheen asks before acting" })).toHaveTextContent(ASK.says);
    expect(screen.getByRole("button", { name: "Deny" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Allow once" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Always allow" })).toBeInTheDocument();
    expect(screen.getByText("Nothing happens until you choose.")).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("allows once with a click and says what it did", async () => {
    const fetch = serve({ [PATH]: [[200, { verdict: "chat_allow.allowed_once", result: "Written." }]] });
    render(<ChatAskCard ask={ASK} />);
    await userEvent.click(screen.getByRole("button", { name: "Allow once" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Written.");
    expect(screen.queryByRole("button", { name: "Allow once" })).toBeNull();
    expect(posts(fetch)).toEqual([{ path: PATH, body: { answer: "once" } }]);
  });

  it("denies and says nothing was done", async () => {
    serve({ [PATH]: [[200, { verdict: "chat_allow.denied", result: null }]] });
    render(<ChatAskCard ask={ASK} />);
    await userEvent.click(screen.getByRole("button", { name: "Deny" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Denied. Nothing was done.");
  });

  it("asks Windows Hello for Always allow, then sends the signed answer", async () => {
    windowsHello();
    const fetch = serve({
      [PATH]: [
        [409, { detail: "chat_allow.needs_passkey" }],
        [200, { verdict: "chat_allow.always_allowed", result: "Written." }],
      ],
      [`${PATH}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<ChatAskCard ask={ASK} />);
    await userEvent.click(screen.getByRole("button", { name: "Always allow" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Written. It will run without asking");
    expect(posts(fetch)).toEqual([
      { path: PATH, body: { answer: "always" } },
      { path: `${PATH}/options`, body: { answer: "always" } },
      { path: PATH, body: { answer: "always", credential: SIGNED } },
    ]);
  });

  it("offers no Always allow where it may never be given, and says allowing needs Windows Hello", () => {
    serve({});
    render(<ChatAskCard ask={{ ...ASK, may_always: false, once_needs_passkey: true }} />);
    expect(screen.queryByRole("button", { name: "Always allow" })).toBeNull();
    expect(screen.getByText(/Allowing needs Windows Hello/)).toBeInTheDocument();
  });

  it("keeps the question open after a failed Windows Hello, and closes it when it expired", async () => {
    serve({
      [PATH]: [
        [409, { detail: "chat_allow.store_unavailable" }],
        [409, { detail: "chat_allow.expired" }],
      ],
    });
    render(<ChatAskCard ask={{ ...ASK, may_always: false }} />);
    await userEvent.click(screen.getByRole("button", { name: "Allow once" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The database did not answer");
    await userEvent.click(screen.getByRole("button", { name: "Allow once" }));
    expect(await screen.findByRole("status")).toHaveTextContent("expired after 10 minutes");
  });

  it("puts every refusal in plain words", () => {
    expect(askProblem(new ApiError("/x", 409, "chat_allow.not_yours"))).toMatch(/Only the person who asked/);
    expect(askProblem(new ApiError("/x", 409, "chat_allow.something_new"))).toMatch(/nothing was done/);
    expect(askProblem(new Error("boom"))).toMatch(/nothing was done/);
    expect(askProblem(new PasskeyProblem("cancelled"))).not.toBe("");
  });
});

describe("the setup helper's cards (ADR-SEC-021)", () => {
  const ADD: ChatAsk = {
    ...ASK,
    kind: "agent.add",
    says: "Add the Researcher agent to Shop and switch it on. Monthly cap: Shop has no monthly cap yet.",
    may_always: false,
    once_needs_passkey: true,
  };
  const OPEN: ChatOpen = {
    kind: "connect.open",
    says: "Open the Connect screen for Paddle in Shop. You type any key or sign in there, with Windows Hello.",
    screen: "connect",
    project: "shop",
    connector: "paddle",
  };

  it("adding an agent offers no Always allow and says it needs Windows Hello", () => {
    serve({});
    render(<ChatAskCard ask={ADD} />);
    expect(screen.getByRole("group", { name: "Agent Zaaheen asks before acting" })).toHaveTextContent(ADD.says);
    expect(screen.queryByRole("button", { name: "Always allow" })).toBeNull();
    expect(screen.getByText(/Allowing needs Windows Hello\./)).toBeInTheDocument();
  });

  it("an allowed action that failed says why in the server's own words", async () => {
    serve({ [PATH]: [[200, { verdict: "chat_allow.failed", result: "That project already has this agent, so nothing changed." }]] });
    render(<ChatAskCard ask={ASK} />);
    await userEvent.click(screen.getByRole("button", { name: "Allow once" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Allowed, but: That project already has this agent, so nothing changed.",
    );
  });

  it("the Connect card opens the screen and sends nothing", async () => {
    const fetch = serve({});
    const onOpen = vi.fn();
    render(<ChatOpenCard open={OPEN} onOpen={onOpen} />);
    const card = screen.getByRole("group", { name: "Agent Zaaheen offers a screen" });
    expect(card).toHaveTextContent(OPEN.says);
    expect(card).toHaveTextContent("Keys and sign-ins are never typed into the chat.");
    expect(screen.queryByRole("button", { name: "Allow once" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Open the Connect screen" }));
    expect(onOpen).toHaveBeenCalledWith(OPEN);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("without a way to open it, the Connect card says where to go", () => {
    serve({});
    render(<ChatOpenCard open={OPEN} />);
    expect(screen.queryByRole("button", { name: "Open the Connect screen" })).toBeNull();
    expect(screen.getByText("Open Customize, Connectors to connect it.")).toBeInTheDocument();
  });
});

describe("the chat's email reply draft (ADR-SEC-002 amendment e)", () => {
  const REPLY: ChatAsk = {
    ...ASK,
    kind: "email.reply_draft",
    says: 'Write a reply draft to jane@example.com, from the mailbox support@example.com, answering their email of 20 Dec 2026, 09:00 UTC in Shop: "Order <b>help</b>". Nothing is sent.',
    may_always: false,
    quote: "Hello,\n<b>Thanks</b> for writing.\nKind regards",
  };

  it("shows the exact body, the recipient and the mailbox as plain text before Allow, with no Always allow", async () => {
    const fetch = serve({ [PATH]: [[200, { verdict: "chat_allow.allowed_once", result: "The reply draft is in Email reply drafts." }]] });
    render(<ChatAskCard ask={REPLY} />);
    const exact = screen.getByRole("region", { name: "The exact text" });
    expect(exact.querySelector("pre")?.textContent).toBe("Hello,\n<b>Thanks</b> for writing.\nKind regards");
    expect(exact.querySelector("b")).toBeNull(); // never markup
    expect(screen.getByText(/jane@example\.com, from the mailbox support@example\.com/)).toBeInTheDocument();
    expect(screen.getByText(/"Order <b>help<\/b>"/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Always allow" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Allow once" }));
    expect(await screen.findByText("The reply draft is in Email reply drafts.")).toBeInTheDocument();
    expect(posts(fetch)).toEqual([{ path: PATH, body: { answer: "once" } }]); // no passkey: it only makes a draft
  });

  it("shows no exact-text box for a kind without one", () => {
    render(<ChatAskCard ask={{ ...ASK, quote: null }} />);
    expect(screen.queryByRole("region", { name: "The exact text" })).toBeNull();
  });
});
