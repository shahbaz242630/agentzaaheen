import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, type PasskeysPage } from "../api";
import { PasskeyProblem } from "../passkey";
import { YourPasskeysPanel, passkeysProblem } from "./YourPasskeysPanel";

const laptop = {
  ref: "bGFwdG9w",
  name: "Work laptop",
  added_at: "2026-12-01T09:00:00Z",
  last_used_at: "2026-12-05T09:00:00Z",
  here: true,
  site: "localhost",
};
const phone = {
  ref: "cGhvbmU",
  name: "Phone",
  added_at: "2026-12-02T09:00:00Z",
  last_used_at: null,
  here: false,
  site: "team.example.com",
};
const one: PasskeysPage = { switches: true, passkeys: [laptop], add_a_second: true, most: 10 };
const two: PasskeysPage = { switches: true, passkeys: [laptop, phone], add_a_second: false, most: 10 };

type Answer = [number, unknown];

function serve(routes: Record<string, Answer | Answer[]>) {
  const queues = new Map(
    Object.entries(routes).map(([key, value]) => [
      key,
      Array.isArray(value[0]) ? [...(value as Answer[])] : [value as Answer],
    ]),
  );
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const queue = queues.get(`${init?.method ?? "GET"} ${path}`) ?? [];
    const [status, body] = (queue.length > 1 ? queue.shift() : queue[0]) ?? [404, { detail: "missing" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

// A browser that can use passkeys, at localhost, whose Windows Hello answers with `id`.
class FakeCredential {
  constructor(readonly id: string) {}
  toJSON() {
    return { id: this.id };
  }
}

function windowsHello(made = "bmV3", signedWith = "cGhvbmU") {
  vi.stubGlobal("PublicKeyCredential", Object.assign(FakeCredential, {
    parseCreationOptionsFromJSON: (o: unknown) => o,
    parseRequestOptionsFromJSON: (o: unknown) => o,
  }));
  const create = vi.fn(() => Promise.resolve(new FakeCredential(made)));
  const get = vi.fn(() => Promise.resolve(new FakeCredential(signedWith)));
  // Only ``credentials``, and the address's ``hostname``, are read by the code under test.
  vi.stubGlobal("navigator", { credentials: { create, get } });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
  return { create, get };
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function bodyOf(fetch: ReturnType<typeof serve>, path: string): unknown {
  const sent = fetch.mock.calls.find(([p, init]) => p === path && init?.method === "POST");
  return JSON.parse(sent?.[1]?.body as string);
}

describe("your passkeys", () => {
  it("lists each passkey with when it was added and used, and nags a sole owner with one", async () => {
    serve({ "GET /api/passkeys": [200, one] });
    window.localStorage.setItem("agentzaaheen.this-passkey", laptop.ref);
    render(<YourPasskeysPanel />);
    const row = await screen.findByRole("listitem", { name: "Work laptop" });
    expect(within(row).getByText("This device")).toBeInTheDocument();
    expect(row).toHaveTextContent(/Added .* · last used/);
    expect(screen.getByRole("note")).toHaveTextContent("Add a second");
    expect(within(row).getByRole("button", { name: "Remove" })).toBeDisabled(); // the only one
    expect(screen.getByText("1 of 10")).toBeInTheDocument();
  });

  it("marks a passkey made for another address and one never used", async () => {
    serve({ "GET /api/passkeys": [200, two] });
    render(<YourPasskeysPanel />);
    const row = await screen.findByRole("listitem", { name: "Phone" });
    expect(row).toHaveTextContent("never used");
    expect(within(row).getByText("Another address")).toBeInTheDocument();
    expect(row).toHaveTextContent("Works at team.example.com only"); // each passkey's own site
    expect(await screen.findByRole("listitem", { name: "Work laptop" })).toHaveTextContent("Works at localhost only");
    expect(screen.queryByRole("note")).toBeNull();
    expect(screen.queryByText("This device")).toBeNull();
  });

  it("adds a passkey on this device: a step-up first, then the new one, kept under its name", async () => {
    const fetch = serve({
      "GET /api/passkeys": [200, one],
      "POST /api/passkeys/add/step-up-options": [200, { options: { challenge: "step" } }],
      "POST /api/passkeys/add/options": [200, { options: { challenge: "make" } }],
      "POST /api/passkeys/add": [200, two],
    });
    const hello = windowsHello("bmV3", laptop.ref);
    render(<YourPasskeysPanel />);
    await screen.findByRole("listitem", { name: "Work laptop" });
    const add = screen.getByRole("button", { name: "Add a passkey" });
    expect(add).toBeDisabled(); // no name yet
    await userEvent.type(screen.getByLabelText(/Name for a new passkey on this device/), "  Phone ");
    await userEvent.click(add);
    expect(await screen.findByRole("listitem", { name: "Phone" })).toBeInTheDocument();
    expect(hello.get).toHaveBeenCalledOnce();
    expect(hello.create).toHaveBeenCalledOnce();
    expect(bodyOf(fetch, "/api/passkeys/add/options")).toEqual({ credential: { id: laptop.ref } });
    expect(bodyOf(fetch, "/api/passkeys/add")).toEqual({ name: "Phone", credential: { id: "bmV3" } });
    expect(window.localStorage.getItem("agentzaaheen.this-passkey")).toBe("bmV3");
  });

  it("renames without Windows Hello, and can be cancelled", async () => {
    const renamed = { ...one, passkeys: [{ ...laptop, name: "Desk" }] };
    const fetch = serve({ "GET /api/passkeys": [200, one], [`POST /api/passkeys/${laptop.ref}/rename`]: [200, renamed] });
    render(<YourPasskeysPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "Rename" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByRole("button", { name: "Rename" }));
    const field = screen.getByLabelText("New name");
    await userEvent.clear(field);
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.type(field, "Desk");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("listitem", { name: "Desk" })).toBeInTheDocument();
    expect(bodyOf(fetch, `/api/passkeys/${laptop.ref}/rename`)).toEqual({ name: "Desk" });
  });

  it("removes a passkey once a different one signs, and says why when refused", async () => {
    const fetch = serve({
      "GET /api/passkeys": [200, two],
      [`POST /api/passkeys/${laptop.ref}/remove`]: [
        [409, { detail: "passkeys.needs_passkey" }],
        [409, { detail: "passkey.same_key" }],
      ],
      [`POST /api/passkeys/${laptop.ref}/remove/options`]: [200, { options: { challenge: "remove" } }],
    });
    windowsHello("x", laptop.ref);
    render(<YourPasskeysPanel />);
    const row = await screen.findByRole("listitem", { name: "Work laptop" });
    await userEvent.click(within(row).getByRole("button", { name: "Remove" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("can't confirm its own removal");
    expect(fetch.mock.calls.filter(([p]) => p === `/api/passkeys/${laptop.ref}/remove`)).toHaveLength(2);
  });

  it("shows nothing without the database, and says so when the list fails", async () => {
    const fetch = serve({ "GET /api/passkeys": [200, { ...one, switches: false, passkeys: [] }] });
    const { container } = render(<YourPasskeysPanel />);
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalled();
    });
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
    cleanup();
    serve({ "GET /api/passkeys": [503, { detail: "passkeys.store_unavailable" }] });
    render(<YourPasskeysPanel />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });

  it("stops offering to add at the most a person may keep", async () => {
    const many = Array.from({ length: 10 }, (_, n) => ({ ...laptop, ref: `cmVm${String(n)}`, name: `Key ${String(n)}` }));
    serve({ "GET /api/passkeys": [200, { ...two, passkeys: many }] });
    render(<YourPasskeysPanel />);
    expect(await screen.findByText(/the most passkeys a person can keep/)).toBeInTheDocument();
  });

  it("explains every refusal in words", () => {
    expect(passkeysProblem(new ApiError("/x", 409, "passkey.last_one"))).toContain("only passkey");
    expect(passkeysProblem(new ApiError("/x", 409, "passkeys.too_many"))).toContain("10 passkeys");
    expect(passkeysProblem(new ApiError("/x", 409, "something.else"))).toBe("That did not work. Please try again.");
    expect(passkeysProblem(new PasskeyProblem("cancelled"))).toContain("Windows Hello was closed");
    expect(passkeysProblem(new Error("boom"))).toBe("That did not work. Please try again.");
  });
});
