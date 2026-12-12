import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ChatAllowGrant } from "../api";
import { ChatAllowPanel } from "./ChatAllowPanel";

const READ = "/api/chat-allow/grants/read";
const REVOKE = "/api/chat-allow/grants/revoke";
const GRANT: ChatAllowGrant = {
  grant_id: "00000000-0000-4000-8000-0000000060a1",
  chat: null,
  kind: "test.note",
  says: 'Write the test note "first" to the audit log. Nothing else changes.',
  granted_by: "user:00000000-0000-4000-8000-000000000001",
  granted_at: "2026-12-12T09:00:00Z",
  expires_at: "2027-01-11T09:00:00Z",
  mine: true,
  may_revoke: true,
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

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ChatAllowPanel", () => {
  it("lists each standing grant with its chat, who gave it and when it ends, and revokes it at once", async () => {
    const shop = { ...GRANT, grant_id: "00000000-0000-4000-8000-0000000060a2", chat: "shop", mine: false };
    const fetch = serve({
      [READ]: [[200, { grants: [GRANT, shop] }], [200, { grants: [shop] }]],
      [REVOKE]: [[200, { verdict: "chat_allow.revoked" }]],
    });
    render(<ChatAllowPanel />);
    expect(await screen.findAllByText(GRANT.says)).toHaveLength(2);
    expect(screen.getByText(/Board chat · allowed by you/)).toBeInTheDocument();
    expect(screen.getByText(/shop chat · allowed by another person/)).toBeInTheDocument();
    await userEvent.click(screen.getAllByRole("button", { name: "Revoke" })[0] as HTMLElement);
    await vi.waitFor(() => {
      expect(screen.getAllByRole("button", { name: "Revoke" })).toHaveLength(1);
    });
    const revoke = fetch.mock.calls.find(([path]) => path === REVOKE) as unknown as [string, RequestInit];
    expect(JSON.parse(revoke[1].body as string)).toEqual({ grant_id: GRANT.grant_id, chat: null });
  });

  it("says when nothing is always allowed, and hides Revoke from those who may not", async () => {
    serve({ [READ]: [[200, { grants: [] }]] });
    render(<ChatAllowPanel />);
    expect(await screen.findByText("Nothing is always allowed.")).toBeInTheDocument();
    cleanup();
    serve({ [READ]: [[200, { grants: [{ ...GRANT, may_revoke: false }] }]] });
    render(<ChatAllowPanel />);
    expect(await screen.findByText(/Board chat/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Revoke" })).toBeNull();
  });

  it("says why a revoke failed, and reloads the list", async () => {
    serve({
      [READ]: [[200, { grants: [GRANT] }], [200, { grants: [] }]],
      [REVOKE]: [[409, { detail: "chat_allow.not_found" }]],
    });
    render(<ChatAllowPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "Revoke" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already revoked or ran out");
    expect(await screen.findByText("Nothing is always allowed.")).toBeInTheDocument();
  });

  it("shows nothing without the database, and a plain line when the list can't be read", async () => {
    serve({ [READ]: [[503, { detail: "chat_allow.read_only" }]] });
    const { container } = render(<ChatAllowPanel />);
    await vi.waitFor(() => {
      expect(container).toBeEmptyDOMElement();
    });
    cleanup();
    serve({ [READ]: [[503, { detail: "chat_allow.store_unavailable" }]] });
    render(<ChatAllowPanel />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });
});
