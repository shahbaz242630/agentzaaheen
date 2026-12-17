import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Proposal } from "../api";
import { madeBy, ProposalsPanel } from "./ProposalsPanel";

const ID = "11111111-2222-4333-8444-555555555555";
const AGENT = "33333333-2222-4333-8444-555555555555";
const AGENTS = {
  enabled: true,
  cap_minor: 1000,
  spent_minor: 0,
  switches: true,
  agents: [
    {
      id: AGENT,
      role_id: "ops",
      title: "Ops helper",
      enabled: true,
      model: "local",
      cap_minor: 500,
      spent_minor: 0,
      newer_version: false,
      tools: [],
    },
  ],
};
const RUN = "22222222-2222-4333-8444-555555555555";
const BASE = `/api/workspaces/eva/proposals/${ID}`;
const SIGNED = { id: "cred", response: { signature: "sig" } };
const waiting: Proposal = {
  id: ID,
  run_id: RUN,
  tool: "mcp.example.send",
  server: "example",
  server_tool: "send",
  arguments: { to: "team", text: "<img src=x onerror=alert(1)>" },
  status: "proposed",
  held: false,
  tainted: true,
  approved_at: null,
  finished_at: null,
  outcome: null,
  created_at: "2026-12-02T09:00:00Z",
  reached: null,
  agent: AGENT,
};
const sent: Proposal = {
  ...waiting,
  status: "sent",
  approved_at: "2026-12-02T09:05:00Z",
  finished_at: "2026-12-02T09:05:01Z",
  outcome: "mcp_call.done",
  reached: "yes",
};
const failed: Proposal = { ...sent, status: "failed", outcome: "mcp_call.maybe_sent", reached: "maybe" };

type Route = [status: number, body: unknown];

function serve(list: Proposal[], replies: Record<string, Route[]> = {}) {
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    if (init?.method !== "POST") {
      const body = path.endsWith("/agents") ? AGENTS : { proposals: list };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    }
    const [status, body] = replies[path]?.shift() ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posts(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][])
    .filter(([, init]) => init?.method === "POST")
    .map(([path, init]) => ({ path, body: JSON.parse(init?.body as string) as Record<string, unknown> }));
}

function windowsHello(outcome: "signs" | "cancels" = "signs") {
  class FakeCredential {
    toJSON() {
      return SIGNED;
    }
  }
  const credentials = {
    get: vi.fn(() =>
      outcome === "signs"
        ? Promise.resolve(new FakeCredential())
        : Promise.reject(new DOMException("closed", "NotAllowedError")),
    ),
  };
  vi.stubGlobal(
    "PublicKeyCredential",
    Object.assign(FakeCredential, {
      parseCreationOptionsFromJSON: (o: unknown) => ({ parsed: o }),
      parseRequestOptionsFromJSON: (o: unknown) => ({ parsed: o }),
    }),
  );
  vi.stubGlobal("navigator", { credentials });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
  return credentials;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the proposals panel", () => {
  it("shows a waiting proposal with its arguments as plain text and its taint", async () => {
    serve([waiting]);
    render(<ProposalsPanel slug="eva" name="Eva" />);
    const item = await screen.findByRole("listitem");
    expect(within(screen.getByRole("region", { name: "Agent proposals" })).getByText("1 waiting")).toBeInTheDocument();
    expect(within(item).getByText("send on example")).toBeInTheDocument();
    expect(within(item).getByText("Waiting for you")).toBeInTheDocument();
    expect(within(item).getByText("Made after reading outside text")).toBeInTheDocument();
    expect(within(item).getByText(/<img src=x onerror=alert\(1\)>/)).toBeInTheDocument(); // text, not markup
    expect(item.querySelector("img")).toBeNull();
    // Who made it: the agent's title in this workspace.
    expect(await within(item).findByText(/Made by Ops helper/)).toBeInTheDocument();
  });

  it("tells how many wait, so the Proposals tab can show its count", async () => {
    serve([waiting, sent]);
    const onWaiting = vi.fn();
    render(<ProposalsPanel slug="eva" name="Eva" onWaiting={onWaiting} />);
    await screen.findAllByRole("listitem");
    // The count is told after the list shows (an effect): wait for it, never race it (seen flaky in CI, 17 Dec).
    await waitFor(() => {
      expect(onWaiting).toHaveBeenLastCalledWith(1);
    });
  });

  it("names who made a proposal in words, never guessing", () => {
    const titles = new Map([[AGENT, "Ops helper"]]);
    expect(madeBy(AGENT, titles)).toBe("Ops helper");
    expect(madeBy("44444444-2222-4333-8444-555555555555", titles)).toBe("an agent no longer in this workspace");
    expect(madeBy("scout", titles)).toBe("the scout job");
    expect(madeBy(null, titles)).toBe("an agent");
    expect(madeBy(undefined, titles)).toBe("an agent");
  });

  it("approves with Windows Hello signing that one proposal, then says it was sent", async () => {
    const credentials = windowsHello();
    const fetch = serve([waiting], {
      [`${BASE}/options`]: [[200, { options: { challenge: "c" } }]],
      [`${BASE}/approve`]: [[200, { verdict: "proposal.sent", outcome: "mcp_call.done", proposals: [sent] }]],
    });
    render(<ProposalsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve with Windows Hello" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Sent once, exactly as proposed.");
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(posts(fetch)).toEqual([
      { path: `${BASE}/options`, body: {} },
      { path: `${BASE}/approve`, body: { credential: SIGNED } },
    ]);
    expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
  });

  it("says plainly when an approved send did not go, and whether it may have reached the server", async () => {
    windowsHello();
    serve([waiting], {
      [`${BASE}/options`]: [[200, { options: {} }]],
      [`${BASE}/approve`]: [[200, { verdict: "proposal.send_failed", outcome: "mcp_call.maybe_sent", proposals: [failed] }]],
    });
    render(<ProposalsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: /Approve/ }));
    expect(await screen.findByRole("status")).toHaveTextContent("Approved, but not sent. It went out");
    expect(screen.getByText(/may have reached the server/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Propose again" })).toBeInTheDocument();
  });

  it("closing Windows Hello sends nothing", async () => {
    windowsHello("cancels");
    const fetch = serve([waiting], { [`${BASE}/options`]: [[200, { options: {} }]] });
    render(<ProposalsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: /Approve/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Windows Hello was closed, so nothing was sent.");
    expect(posts(fetch).map((p) => p.path)).toEqual([`${BASE}/options`]);
  });

  it("rejects without Windows Hello, and proposes a failed one again", async () => {
    const fetch = serve([waiting, { ...failed, id: "33333333-2222-4333-8444-555555555555" }], {
      [`${BASE}/reject`]: [[200, { verdict: "proposal.rejected", outcome: null, proposals: [] }]],
      ["/api/workspaces/eva/proposals/33333333-2222-4333-8444-555555555555/again"]: [
        [200, { verdict: "proposal.proposed_again", outcome: null, proposals: [waiting] }],
      ],
    });
    render(<ProposalsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Propose again" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Proposed again.");
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Rejected. Nothing was sent.");
    expect(await screen.findByText("No proposals yet.")).toBeInTheDocument();
    expect(posts(fetch).map((p) => p.path.split("/").pop())).toEqual(["again", "reject"]);
  });

  it("a held proposal can only be rejected, and a refusal is said in words", async () => {
    serve([{ ...waiting, held: true }], { [`${BASE}/reject`]: [[409, { detail: "proposal.already_decided" }]] });
    render(<ProposalsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Held: can never go")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That proposal was already decided.");
  });

  it("with nothing proposed says so", async () => {
    serve([]);
    render(<ProposalsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("No proposals yet.")).toBeInTheDocument();
  });
});
