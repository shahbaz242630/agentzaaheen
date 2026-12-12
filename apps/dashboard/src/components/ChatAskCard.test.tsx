import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, type ChatAsk } from "../api";
import { PasskeyProblem } from "../passkey";
import { askProblem, ChatAskCard } from "./ChatAskCard";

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
