import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api";
import { InviteScreen, inviteToken, joinProblem } from "./InviteScreen";

const TOKEN = "A".repeat(43);

class FakeCredential {
  constructor(readonly id: string) {}
  toJSON() {
    return { id: this.id };
  }
}

function browser(hash: string) {
  vi.stubGlobal("PublicKeyCredential", Object.assign(FakeCredential, {
    parseCreationOptionsFromJSON: (o: unknown) => o,
    parseRequestOptionsFromJSON: (o: unknown) => o,
  }));
  const create = vi.fn(() => Promise.resolve(new FakeCredential("bmV3")));
  vi.stubGlobal("navigator", { credentials: { create, get: vi.fn() } });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765", pathname: "/invite", hash });
  return { create };
}

function serve(answers: Record<string, [number, unknown]>) {
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const [status, body] = answers[`${init?.method ?? "GET"} ${path}`] ?? [404, { detail: "missing" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("InviteScreen", () => {
  it("joins with a name and a new passkey made on this device, sending the token in the body only", async () => {
    const { create } = browser(`#${TOKEN}`);
    const fetch = serve({
      "POST /api/invites/accept/options": [200, { options: { challenge: "make" } }],
      "POST /api/invites/accept": [200, { signed_in: true }],
    });
    const onJoined = vi.fn();
    render(<InviteScreen onJoined={onJoined} />);
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Your name" }), "  New Person ");
    await user.click(screen.getByRole("button", { name: "Join with Windows Hello" }));
    await vi.waitFor(() => {
      expect(onJoined).toHaveBeenCalledOnce();
    });
    expect(create).toHaveBeenCalledOnce();
    const [path, init] = fetch.mock.calls[0] ?? [];
    expect(path).toBe("/api/invites/accept/options");
    expect(JSON.parse(init?.body as string)).toEqual({ token: TOKEN, display_name: "New Person" });
    expect(fetch.mock.calls.every(([p]) => !p.includes(TOKEN))).toBe(true);
  });

  it("says plainly when an invite can't be used", async () => {
    browser(`#${TOKEN}`);
    serve({ "POST /api/invites/accept/options": [409, { detail: "invite.not_valid" }] });
    render(<InviteScreen onJoined={vi.fn()} />);
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Your name" }), "New Person");
    await user.click(screen.getByRole("button", { name: "Join with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Ask the person who invited you for a new link");
  });

  it("a link without a whole token offers nothing to fill in", () => {
    browser("#short");
    render(<InviteScreen onJoined={vi.fn()} />);
    expect(screen.getByText(/not a whole invite/)).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });
});

describe("invite helpers", () => {
  it("reads only a whole token from the fragment", () => {
    expect(inviteToken(`#${TOKEN}`)).toBe(TOKEN);
    expect(inviteToken("#abc")).toBeNull();
    expect(inviteToken("")).toBeNull();
  });

  it("explains the wait", () => {
    expect(joinProblem(new ApiError("/x", 429, "invite.wait"))).toContain("one minute");
  });
});
