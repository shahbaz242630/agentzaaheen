import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { BoardApprovals, ProjectSummary } from "../api";
import { BoardApprovalsCard, BoardApprovalsPanel, weekWords, whyNotLimit } from "./BoardApprovalsPanel";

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
  may_raise_cap: true,
  may_lower_cap: true,
  kinds: [{ kind: "chain_result", on: true }],
  may_put_kind_back: true,
  may_take_kind_off: true,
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

describe("the daily limit", () => {
  const field = () => screen.findByRole("spinbutton", { name: "Daily limit for Eva" });
  const saveButton = () => screen.getByRole("button", { name: "Save the daily limit for Eva" });

  it("is raised with the passkey and sends only the limit", async () => {
    const get = windowsHello();
    const fetch = serve({
      [`${BASE}/read`]: [[200, state({ on: true })]],
      [BASE]: [
        [409, { detail: "board.needs_passkey" }],
        [200, state({ on: true, daily_cap: 40 })],
      ],
      [`${BASE}/options`]: [[200, { options: { challenge: "abc" } }]],
    });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    const input = await field();
    expect(input).toHaveValue(10);
    expect(saveButton()).toBeDisabled(); // nothing to save yet
    await userEvent.clear(input);
    await userEvent.type(input, "40");
    await userEvent.click(saveButton());
    expect(await screen.findByText("Up to 40 a day; 0 today.")).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(1);
    expect(posts(fetch).slice(1)).toEqual([
      { path: BASE, body: { daily_cap: 40 } },
      { path: `${BASE}/options`, body: { daily_cap: 40 } },
      { path: BASE, body: { daily_cap: 40, credential: SIGNED } },
    ]);
  });

  it("is lowered at once, with no passkey", async () => {
    const get = windowsHello();
    serve({ [`${BASE}/read`]: [[200, state({ may_raise_cap: false })]], [BASE]: [[200, state({ daily_cap: 5 })]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    const input = await field();
    await userEvent.clear(input);
    await userEvent.type(input, "5{Enter}");
    expect(await screen.findByText("Up to 5 a day; 0 today.")).toBeInTheDocument();
    expect(get).not.toHaveBeenCalled();
  });

  it("keeps what was typed when the save is refused", async () => {
    serve({ [`${BASE}/read`]: [[200, state()]], [BASE]: [[409, { detail: "board.not_allowed" }]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    const input = await field();
    await userEvent.clear(input);
    await userEvent.type(input, "5{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("Only the owner can let the Board do more");
    expect(input).toHaveValue(5);
  });

  it("cannot be changed by a member", async () => {
    serve({ [`${BASE}/read`]: [[200, state({ may_raise_cap: false, may_lower_cap: false })]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    expect(await field()).toBeDisabled();
    expect(screen.getByText("Only an owner or admin can change the limit.")).toBeInTheDocument();
  });

  it("says why a number cannot be saved", () => {
    for (const bad of ["", "-1", "2.5", "201", "1e2"]) {
      expect(whyNotLimit(state(), bad)).toBe("Enter a whole number from 0 to 200.");
    }
    expect(whyNotLimit(state(), "10")).toBe("");
    expect(whyNotLimit(state(), "0")).toBeNull();
    expect(whyNotLimit(state(), "200")).toBeNull();
    expect(whyNotLimit(state({ may_raise_cap: false }), "11")).toBe("Only the owner can raise the limit.");
    expect(whyNotLimit(state({ may_lower_cap: false }), "9")).toBe("Only an owner or admin can lower the limit.");
  });
});

describe("the kinds of work", () => {
  const LABEL = { name: "The Board may decide chain results for Eva" };
  const off = [{ kind: "chain_result", on: false }];

  it("are taken off with one click, no passkey", async () => {
    const get = windowsHello();
    const fetch = serve({
      [`${BASE}/read`]: [[200, state({ may_put_kind_back: false })]],
      [BASE]: [[200, state({ may_put_kind_back: false, kinds: off })]],
    });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("switch", LABEL));
    await waitFor(() => {
      expect(screen.getByRole("switch", LABEL)).toHaveAttribute("aria-checked", "false");
    });
    expect(get).not.toHaveBeenCalled();
    expect(posts(fetch)[1]).toEqual({ path: BASE, body: { kinds: { chain_result: false } } });
    // An admin may take it off, but only the owner puts it back.
    expect(screen.getByRole("switch", LABEL)).toBeDisabled();
    expect(screen.getByText("Only the owner can put a kind of work back.")).toBeInTheDocument();
  });

  it("are put back with the owner's passkey", async () => {
    const get = windowsHello();
    const fetch = serve({
      [`${BASE}/read`]: [[200, state({ kinds: off })]],
      [BASE]: [
        [409, { detail: "board.needs_passkey" }],
        [200, state()],
      ],
      [`${BASE}/options`]: [[200, { options: { challenge: "abc" } }]],
    });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("switch", LABEL));
    await waitFor(() => {
      expect(screen.getByRole("switch", LABEL)).toHaveAttribute("aria-checked", "true");
    });
    expect(get).toHaveBeenCalledTimes(1);
    expect(posts(fetch).at(-1)).toEqual({ path: BASE, body: { kinds: { chain_result: true }, credential: SIGNED } });
  });

  it("cannot be taken off by a member", async () => {
    serve({ [`${BASE}/read`]: [[200, state({ may_take_kind_off: false })]] });
    render(<BoardApprovalsCard slug="eva" name="Eva" />);
    expect(await screen.findByRole("switch", LABEL)).toBeDisabled();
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
