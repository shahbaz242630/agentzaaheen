import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { BoardApprovals, ProjectSummary } from "../api";
import { BoardApprovalsCard, BoardApprovalsPanel, weekWords } from "./BoardApprovalsPanel";

// Made-up projects and numbers only.
const BASE = "/api/workspaces/eva/board-approvals";
const SIGNED = { id: "signed" };
const state = (changes: Partial<BoardApprovals> = {}): BoardApprovals => ({
  on: false,
  daily_cap: 10,
  accepted_today: 0,
  claude_key: true,
  may_switch_on: true,
  may_switch_off: true,
  changed_at: null,
  week: { since: "2026-12-14", by_board: 3, by_people: 1, waiting: 2, share_without_person: 0.75, email_replies_by_people: 4 },
  ...changes,
});
const project = (id: string, name: string): ProjectSummary => ({
  id,
  name,
  summary: "",
  health: "ok",
  escalations: 0,
  sample: false,
  live: false,
});

type Route = [status: number, body: unknown];

// A pretend server: each request answers the next reply queued for its path.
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

// A pretend Windows Hello at localhost that signs with a fixed answer.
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
  const get = vi.fn(() => Promise.resolve(new FakeCredential()));
  vi.stubGlobal("navigator", { credentials: { get } });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
  return get;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("BoardApprovalsCard", () => {
  it("shows the switch, the daily limit and this week's measure in plain words", async () => {
    serve({ [`${BASE}/read`]: [[200, state({ accepted_today: 2 })]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    const toggle = await screen.findByRole("switch", { name: "Board approvals for Eva" });
    expect(toggle).toHaveAttribute("aria-checked", "false");
    expect(toggle).toHaveTextContent("Off");
    expect(screen.getByText("Up to 10 a day; 2 today.")).toBeInTheDocument();
    expect(
      screen.getByText("This week: 3 closed by the Board, 1 by people, 2 waiting · 75% closed without a person"),
    ).toBeInTheDocument();
    expect(screen.getByText("Email replies decided by people this week: 4")).toBeInTheDocument();
    expect(screen.getByText(/only when its reviewer said Ready with no points/)).toBeInTheDocument();
  });

  it("switches on with the passkey: tries, gets options, signs, sends the credential", async () => {
    const get = windowsHello();
    const fetch = serve({
      [`${BASE}/read`]: [[200, state()]],
      [BASE]: [
        [409, { detail: "board.needs_passkey" }],
        [200, state({ on: true })],
      ],
      [`${BASE}/options`]: [[200, { options: { challenge: "abc" } }]],
    });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("switch", { name: "Board approvals for Eva" }));
    await waitFor(() => {
      expect(screen.getByRole("switch", { name: "Board approvals for Eva" })).toHaveAttribute("aria-checked", "true");
    });
    expect(get).toHaveBeenCalledTimes(1);
    expect(posts(fetch)).toEqual([
      { path: `${BASE}/read`, body: {} },
      { path: BASE, body: { on: true } },
      { path: `${BASE}/options`, body: { on: true } },
      { path: BASE, body: { on: true, credential: SIGNED } },
    ]);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("switches off with one click and no passkey", async () => {
    const get = windowsHello();
    const fetch = serve({ [`${BASE}/read`]: [[200, state({ on: true })]], [BASE]: [[200, state({ on: false })]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("switch", { name: "Board approvals for Eva" }));
    await waitFor(() => {
      expect(screen.getByRole("switch", { name: "Board approvals for Eva" })).toHaveAttribute("aria-checked", "false");
    });
    expect(get).not.toHaveBeenCalled();
    expect(posts(fetch)).toEqual([
      { path: `${BASE}/read`, body: {} },
      { path: BASE, body: { on: false } },
    ]);
  });

  it("cannot be switched on without a Claude key, and says where to save one", async () => {
    serve({ [`${BASE}/read`]: [[200, state({ claude_key: false })]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    expect(await screen.findByRole("switch", { name: "Board approvals for Eva" })).toBeDisabled();
    expect(screen.getByText("Save a Claude key first (Customize → Keys).")).toBeInTheDocument();
  });

  it("cannot be switched on by someone who is not the owner", async () => {
    serve({ [`${BASE}/read`]: [[200, state({ may_switch_on: false })]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    expect(await screen.findByRole("switch", { name: "Board approvals for Eva" })).toBeDisabled();
    expect(screen.getByText("Only the owner can switch the Board on.")).toBeInTheDocument();
  });

  it("cannot be switched off by someone who may not", async () => {
    serve({ [`${BASE}/read`]: [[200, state({ on: true, may_switch_off: false })]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    expect(await screen.findByRole("switch", { name: "Board approvals for Eva" })).toBeDisabled();
    expect(screen.getByText("Only an owner or admin can switch it off.")).toBeInTheDocument();
  });

  it("says a refusal in plain words", async () => {
    windowsHello();
    serve({
      [`${BASE}/read`]: [[200, state()]],
      [BASE]: [[409, { detail: "board.no_claude_key" }]],
    });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("switch", { name: "Board approvals for Eva" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Save a Claude key first: the Board uses your own key.");
  });

  it("says a failed passkey check, and reads again after a change meanwhile", async () => {
    windowsHello();
    const fetch = serve({
      [`${BASE}/read`]: [
        [200, state()],
        [200, state({ on: true })],
      ],
      [BASE]: [
        [409, { detail: "board.needs_passkey" }],
        [409, { detail: "board.passkey_failed" }],
        [409, { detail: "board.changed_meanwhile" }],
      ],
      [`${BASE}/options`]: [[200, { options: { challenge: "abc" } }]],
    });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("switch", { name: "Board approvals for Eva" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The passkey check did not pass. Try again.");
    await userEvent.click(screen.getByRole("switch", { name: "Board approvals for Eva" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Someone changed this a moment ago. Look again.");
    await waitFor(() => {
      expect(screen.getByRole("switch", { name: "Board approvals for Eva" })).toHaveAttribute("aria-checked", "true");
    });
    expect(posts(fetch).filter((p) => p.path === `${BASE}/read`)).toHaveLength(2);
  });

  it("says when the database is not there", async () => {
    serve({ [`${BASE}/read`]: [[503, { detail: "board.read_only" }]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Board approvals need the database.");
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  });
});

describe("BoardApprovalsPanel", () => {
  it("shows one card for each project", async () => {
    serve({
      "/api/workspaces": [[200, [project("eva", "Eva"), project("garden", "Garden club")]]],
      [`${BASE}/read`]: [[200, state()]],
      "/api/workspaces/garden/board-approvals/read": [[200, state({ on: true })]],
    });
    render(<BoardApprovalsPanel />);
    expect(await screen.findByRole("switch", { name: "Board approvals for Eva" })).toHaveAttribute("aria-checked", "false");
    expect(await screen.findByRole("switch", { name: "Board approvals for Garden club" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
  });
});

describe("weekWords", () => {
  it("leaves out the share when there is nothing to measure yet", () => {
    expect(
      weekWords({ since: "2026-12-14", by_board: 0, by_people: 0, waiting: 0, share_without_person: null, email_replies_by_people: 0 }),
    ).toBe("This week: 0 closed by the Board, 0 by people, 0 waiting");
    expect(weekWords(state({ week: { ...state().week, share_without_person: 0.333 } }).week)).toMatch(/33% closed without a person$/);
  });
});
