import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, type NameCheck, type NameProject } from "../api";
import { NameCheckPanel } from "./NameCheckPanel";

const passkey = vi.hoisted(() => ({ confirm: vi.fn(), remove: vi.fn() }));
vi.mock("../passkey", async (original) => ({
  ...(await original<typeof import("../passkey")>()),
  confirmNoNamesWithPasskey: passkey.confirm,
  removeNamesWithPasskey: passkey.remove,
}));

const EXPLAINS =
  "Agents' findings and reply drafts are checked for your customers' names. Names are turned into codes at once; the names themselves are never kept.";
const HOUR_AGO = new Date(Date.now() - 3600 * 1000).toISOString();
// A made-up customer name, built here: it must never appear on the page.
const TYPED = ["Zq", "vra Plimbett"].join("");

const SHOP: NameProject = {
  slug: "shop",
  name: "Shop",
  prints: 6,
  refreshed_at: HOUR_AGO,
  sources: [
    { source: "paddle", label: "Paddle", ok: true, outcome: "name_check.read", said: "3 names read, 2 new.", names: 3, new: 2 },
    {
      source: "stripe",
      label: "Stripe",
      ok: false,
      outcome: "source.auth",
      said: "Stripe refused our API key. Create a new read-only key.",
      names: 0,
      new: 0,
    },
  ],
  email_at: HOUR_AGO,
  typed_at: null,
};
const CLUB: NameProject = { slug: "club", name: "Club", prints: 1, refreshed_at: HOUR_AGO, sources: [], email_at: null, typed_at: HOUR_AGO };
const FRESH: NameProject = { ...CLUB, slug: "fresh", name: "Fresh", refreshed_at: null, typed_at: null, prints: 0 };

type Call = { path: string; init: RequestInit | undefined };
type Answer = { status?: number; body: unknown };

function serve(answers: Record<string, Answer[]>): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) => {
      calls.push({ path, init });
      const list = answers[`${init?.method ?? "GET"} ${path}`];
      const found = list === undefined ? undefined : list.length > 1 ? list.shift() : list[0];
      if (found === undefined) return Promise.resolve(new Response("{}", { status: 404 }));
      return Promise.resolve(new Response(JSON.stringify(found.body), { status: found.status ?? 200 }));
    }),
  );
  return calls;
}

const page = (on: boolean, projects: NameProject[] = [], extra: Partial<NameCheck> = {}): Answer => ({
  body: {
    switches: true,
    on,
    explains: EXPLAINS,
    projects,
    codes: projects.reduce((sum, p) => sum + p.prints, 0),
    replies_held: false,
    no_names_at: null,
    ...extra,
  } satisfies NameCheck,
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  passkey.confirm.mockReset();
  passkey.remove.mockReset();
});

describe("the Customer names panel (white label G24)", () => {
  it("says what the check does and that it is off, and turns it on with one press", async () => {
    const calls = serve({
      "GET /api/name-check": [page(false)],
      "POST /api/name-check/turn-on": [page(true, [SHOP])],
    });
    render(<NameCheckPanel />);
    expect(await screen.findByText(EXPLAINS)).toBeInTheDocument();
    expect(screen.getByText("Name check off")).toBeInTheDocument();
    expect(screen.getByText(/every email reply draft is held/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Turn on the name check" }));
    expect(await screen.findByText("Name check on")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("The name check is on.");
    expect(calls.filter((c) => c.path === "/api/name-check/turn-on")).toHaveLength(1);
  });

  it("shows each project's codes, its sources in plain words and when, never a name", async () => {
    serve({ "GET /api/name-check": [page(true, [SHOP, CLUB, FRESH])] });
    render(<NameCheckPanel />);
    expect(await screen.findByText("6 codes")).toBeInTheDocument();
    expect(screen.getByText("1 code")).toBeInTheDocument();
    expect(screen.getByText("Paddle: 3 names read, 2 new.", { exact: false })).toBeInTheDocument();
    expect(screen.getByText(/Stripe could not be read\. Stripe refused our API key/)).toBeInTheDocument();
    expect(screen.getAllByText("Read from your services 1 h ago.")).toHaveLength(2);
    expect(screen.getByText("Not read from your services yet.")).toBeInTheDocument();
    expect(screen.getByText(/No Paddle or Stripe is connected to this project/)).toBeInTheDocument();
    expect(screen.getByText(/the last new ones 1 h ago/)).toBeInTheDocument();
    expect(screen.getByText(/last added by hand 1 h ago/)).toBeInTheDocument();
  });

  it("reads a project's services again on Refresh now", async () => {
    const calls = serve({
      "GET /api/name-check": [page(true, [SHOP])],
      "POST /api/workspaces/shop/name-check/refresh": [page(true, [SHOP])],
    });
    render(<NameCheckPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Refresh now" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Shop was read again.");
    expect(calls.some((c) => c.path === "/api/workspaces/shop/name-check/refresh")).toBe(true);
  });

  it("adds names typed one per line, says counts only and clears the box", async () => {
    const calls = serve({
      "GET /api/name-check": [page(true, [SHOP])],
      "POST /api/workspaces/shop/name-check/names": [{ body: { names: 2, prints: 3, new: 3, page: page(true, [SHOP]).body } }],
    });
    render(<NameCheckPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Add names by hand" }));
    const add = screen.getByRole("button", { name: "Add" });
    expect(add).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Customer names for Shop, one per line"), {
      target: { value: `${TYPED}\nOther Person` },
    });
    fireEvent.click(add);
    expect(await screen.findByRole("status")).toHaveTextContent("2 names added: 3 codes new.");
    expect(screen.queryByLabelText("Customer names for Shop, one per line")).toBeNull();
    expect(screen.queryByText(new RegExp(TYPED))).toBeNull();
    const sent = calls.find((c) => c.path === "/api/workspaces/shop/name-check/names");
    expect(JSON.parse(sent?.init?.body as string)).toEqual({ names: `${TYPED}\nOther Person` });
  });

  it("keeps the typed names when adding fails and says why; Cancel empties the box", async () => {
    serve({
      "GET /api/name-check": [page(true, [SHOP])],
      "POST /api/workspaces/shop/name-check/names": [{ status: 403, body: { detail: "name_check.not_allowed" } }],
    });
    render(<NameCheckPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Add names by hand" }));
    const field = screen.getByLabelText("Customer names for Shop, one per line");
    fireEvent.change(field, { target: { value: TYPED } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only admins and owners");
    expect(field).toHaveValue(TYPED);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText("Customer names for Shop, one per line")).toBeNull();
  });

  it("says why turning on did not work", async () => {
    serve({
      "GET /api/name-check": [page(false)],
      "POST /api/name-check/turn-on": [{ status: 409, body: { detail: "name_check.key_unusable" } }],
    });
    render(<NameCheckPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Turn on the name check" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not be read/);
  });

  it("says an unknown failure plainly", async () => {
    serve({
      "GET /api/name-check": [page(false)],
      "POST /api/name-check/turn-on": [{ status: 500, body: {} }],
    });
    render(<NameCheckPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Turn on the name check" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That did not work. Please try again.");
  });

  it("says it needs the database, that there are no projects, or that it could not load", async () => {
    serve({ "GET /api/name-check": [{ body: { switches: false, on: false, explains: EXPLAINS, projects: [] } }] });
    render(<NameCheckPanel />);
    expect(await screen.findByText(/start the dashboard with --switches/)).toBeInTheDocument();
    expect(screen.queryByText(/Name check o/)).toBeNull();
    cleanup();
    serve({ "GET /api/name-check": [page(true, [])] });
    render(<NameCheckPanel />);
    expect(await screen.findByText(/No projects yet/)).toBeInTheDocument();
    cleanup();
    serve({ "GET /api/name-check": [{ status: 503, body: { detail: "name_check.store_unavailable" } }] });
    render(<NameCheckPanel />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });

  it("scrolls itself into view when opened from the drafts page", async () => {
    const scroll = vi.fn();
    const before = Object.getOwnPropertyDescriptor(Element.prototype, "scrollIntoView");
    Object.defineProperty(Element.prototype, "scrollIntoView", { value: scroll, configurable: true, writable: true });
    try {
      serve({ "GET /api/name-check": [page(false)] });
      render(<NameCheckPanel focus />);
      await waitFor(() => {
        expect(scroll).toHaveBeenCalled();
      });
    } finally {
      if (before === undefined) Reflect.deleteProperty(Element.prototype, "scrollIntoView");
      else Object.defineProperty(Element.prototype, "scrollIntoView", before);
    }
  });

  it("says plainly that an empty list holds email replies, and the owner confirms there are no names", async () => {
    const confirmed = new Date(2026, 11, 8, 10, 0).toISOString();
    serve({ "GET /api/name-check": [page(true, [FRESH], { codes: 0, replies_held: true })] });
    passkey.confirm.mockResolvedValue(page(true, [FRESH], { codes: 0, no_names_at: confirmed }).body);
    render(<NameCheckPanel />);
    expect(await screen.findByText("Empty list: email replies are held.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm we have no customer names" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Confirmed: you have no customer names.");
    expect(passkey.confirm).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/Owner confirmed no customer names on 8 December 2026/)).toBeInTheDocument();
    expect(screen.queryByText("Empty list: email replies are held.")).toBeNull();
  });

  it("tells an admin only the owner may confirm, and lets an admin take the word back", async () => {
    const confirmed = new Date(2026, 11, 8, 10, 0).toISOString();
    serve({ "GET /api/name-check": [page(true, [FRESH], { codes: 0, replies_held: true })] });
    passkey.confirm.mockRejectedValue(new ApiError("/api/name-check/no-names/options", 409, "name_check.not_allowed"));
    render(<NameCheckPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Confirm we have no customer names" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only the owner can confirm");
    cleanup();
    const calls = serve({
      "GET /api/name-check": [page(true, [FRESH], { codes: 0, no_names_at: confirmed })],
      "POST /api/name-check/no-names/withdraw": [page(true, [FRESH], { codes: 0, replies_held: true })],
    });
    render(<NameCheckPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Take it back and hold replies again" }));
    expect(await screen.findByText("Empty list: email replies are held.")).toBeInTheDocument();
    expect(calls.filter((c) => c.path === "/api/name-check/no-names/withdraw")).toHaveLength(1);
  });

  it("says nothing about an empty list once the list holds names", async () => {
    serve({ "GET /api/name-check": [page(true, [SHOP])] });
    render(<NameCheckPanel />);
    expect(await screen.findByText("6 codes")).toBeInTheDocument();
    expect(screen.queryByText(/Empty list/)).toBeNull();
    expect(screen.queryByText(/Owner confirmed/)).toBeNull();
  });

  it("takes names that are not customers off with the owner's passkey and says only how many", async () => {
    serve({ "GET /api/name-check": [page(true, [SHOP])] });
    passkey.remove.mockResolvedValue({ names: 2, removed: 3, page: page(true, [{ ...SHOP, prints: 3 }]).body });
    render(<NameCheckPanel />);
    expect(await screen.findByText(/stops customer names reaching cloud models/)).toBeInTheDocument();
    const remove = screen.getByRole("button", { name: "Remove" });
    expect(remove).toBeDisabled();
    const box = screen.getByLabelText("Names that are not customers");
    fireEvent.change(box, { target: { value: `${TYPED}\nExample Vendor` } });
    fireEvent.click(remove);
    expect(await screen.findByRole("status")).toHaveTextContent("Removed 3.");
    expect(passkey.remove).toHaveBeenCalledWith(`${TYPED}\nExample Vendor`);
    expect(screen.getByLabelText("Names that are not customers")).toHaveValue("");
    expect(screen.getByText("3 codes")).toBeInTheDocument();
    expect(document.body.textContent).not.toContain(TYPED);
  });

  it("removes the automated and team senders' names the same way", async () => {
    serve({ "GET /api/name-check": [page(true, [SHOP])] });
    passkey.remove.mockResolvedValue({ names: 4, removed: 1234, page: page(true, [SHOP]).body });
    render(<NameCheckPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove automated and team senders" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Removed 1,234.");
    expect(passkey.remove).toHaveBeenCalledWith(null);
  });

  it("tells an admin only the owner may take names off, and keeps the typed names", async () => {
    serve({ "GET /api/name-check": [page(true, [SHOP])] });
    passkey.remove.mockRejectedValue(new ApiError("/api/name-check/remove/options", 409, "name_check.not_allowed"));
    render(<NameCheckPanel />);
    const box = await screen.findByLabelText("Names that are not customers");
    fireEvent.change(box, { target: { value: "Example Vendor" } });
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only the owner can take names off the list");
    expect(screen.getByLabelText("Names that are not customers")).toHaveValue("Example Vendor");
  });

  it("offers no removal while the check is off", async () => {
    serve({ "GET /api/name-check": [page(false)] });
    render(<NameCheckPanel />);
    expect(await screen.findByText("Name check off")).toBeInTheDocument();
    expect(screen.queryByLabelText("Names that are not customers")).toBeNull();
  });
});
