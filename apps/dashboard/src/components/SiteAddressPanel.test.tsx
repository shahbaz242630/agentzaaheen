import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SiteAddress } from "../api";
import { atSiteAddress, onPasskeyAddress } from "../passkey";
import { SiteAddressPanel, hostOf, openedLocally } from "./SiteAddressPanel";

const none: SiteAddress = { switches: true, address: null, opened_at: "http://localhost:8765", changed_at: null };
const set: SiteAddress = { ...none, address: "https://team.example.com", changed_at: "2026-12-08T09:00:00Z" };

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

class FakeCredential {
  constructor(readonly id: string) {}
  toJSON() {
    return { id: this.id };
  }
}

function passkeyAt(hostname: string, protocol = "http:") {
  vi.stubGlobal(
    "PublicKeyCredential",
    Object.assign(FakeCredential, {
      parseCreationOptionsFromJSON: (o: unknown) => o,
      parseRequestOptionsFromJSON: (o: unknown) => o,
    }),
  );
  const get = vi.fn(() => Promise.resolve(new FakeCredential("b3duZXI")));
  vi.stubGlobal("navigator", { credentials: { get } });
  vi.stubGlobal("location", { hostname, protocol, port: "" });
  return get;
}

function bodiesOf(fetch: ReturnType<typeof serve>, path: string): unknown[] {
  return fetch.mock.calls
    .filter(([p, init]) => p === path && init?.method === "POST")
    .map(([, init]) => JSON.parse(init?.body as string) as unknown);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("site address", () => {
  it("says the dashboard opens at localhost only while none is set", async () => {
    serve({ "GET /api/settings/site": [200, none] });
    render(<SiteAddressPanel canSign />);
    expect(await screen.findByText(/opens at localhost only/)).toBeInTheDocument();
    expect(screen.getByText(/Cloudflare Access/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove it/ })).toBeNull();
  });

  it("saves an address once the owner's passkey signs exactly it", async () => {
    const fetch = serve({
      "GET /api/settings/site": [200, none],
      "POST /api/settings/site": [
        [409, { detail: "site.needs_passkey" }],
        [200, set],
      ],
      "POST /api/settings/site/options": [200, { options: { challenge: "site" } }],
    });
    const get = passkeyAt("localhost");
    render(<SiteAddressPanel canSign />);
    await userEvent.type(await screen.findByRole("textbox", { name: "Site address" }), " https://team.example.com ");
    await userEvent.click(screen.getByRole("button", { name: "Save site address" }));
    expect(await screen.findByText(/Sign in at team.example.com with a passkey made there/)).toBeInTheDocument();
    expect(screen.getByText(/--recover-owner/)).toBeInTheDocument();
    expect(get).toHaveBeenCalledOnce();
    expect(bodiesOf(fetch, "/api/settings/site")).toEqual([
      { address: "https://team.example.com" },
      { address: "https://team.example.com", credential: { id: "b3duZXI" } },
    ]);
    expect(bodiesOf(fetch, "/api/settings/site/options")).toEqual([{ address: "https://team.example.com" }]);
  });

  it("removes the address with the owner's passkey too", async () => {
    const fetch = serve({
      "GET /api/settings/site": [200, set],
      "POST /api/settings/site": [
        [409, { detail: "site.needs_passkey" }],
        [200, none],
      ],
      "POST /api/settings/site/options": [200, { options: { challenge: "clear" } }],
    });
    passkeyAt("localhost");
    render(<SiteAddressPanel canSign />);
    await userEvent.click(await screen.findByRole("button", { name: /Remove it/ }));
    expect(await screen.findByText(/opens at localhost only/)).toBeInTheDocument();
    expect(bodiesOf(fetch, "/api/settings/site/options")).toEqual([{ address: "" }]);
  });

  it("explains a refused address in plain words", async () => {
    serve({
      "GET /api/settings/site": [200, none],
      "POST /api/settings/site": [409, { detail: "site.has_path" }],
    });
    passkeyAt("localhost");
    render(<SiteAddressPanel canSign />);
    await userEvent.type(await screen.findByRole("textbox", { name: "Site address" }), "https://team.example.com/app");
    await userEvent.click(screen.getByRole("button", { name: "Save site address" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("nothing after the name");
  });

  it("is read-only without a passkey or a database", async () => {
    serve({ "GET /api/settings/site": [200, { ...none, switches: false }] });
    render(<SiteAddressPanel canSign={false} />);
    expect(await screen.findByRole("textbox", { name: "Site address" })).toBeDisabled();
    expect(screen.getByText(/Read-only here/)).toBeInTheDocument();
  });
});

describe("where passkeys work", () => {
  it("is localhost, or an https name, never a number", () => {
    passkeyAt("localhost");
    expect([onPasskeyAddress(), atSiteAddress()]).toEqual([true, false]);
    passkeyAt("team.example.com", "https:");
    expect([onPasskeyAddress(), atSiteAddress()]).toEqual([true, true]);
    passkeyAt("team.example.com", "http:");
    expect(onPasskeyAddress()).toBe(false);
    passkeyAt("127.0.0.1", "https:");
    expect(onPasskeyAddress()).toBe(false);
    passkeyAt("[::1]", "https:");
    expect(onPasskeyAddress()).toBe(false);
  });

  it("names the host of an address", () => {
    expect(hostOf("https://team.example.com:8443")).toBe("team.example.com");
    expect(hostOf("not an address")).toBe("not an address");
  });
});

describe("where the page is open", () => {
  it("says this computer at localhost, and the machine it runs on when opened elsewhere", async () => {
    serve({ "GET /api/settings/site": [200, none] });
    render(<SiteAddressPanel canSign />);
    expect(await screen.findByText(/opens only on this computer, at localhost/)).toBeInTheDocument();
    cleanup();
    serve({ "GET /api/settings/site": [200, { ...set, opened_at: "https://team.example.com" }] });
    render(<SiteAddressPanel canSign />);
    expect(
      await screen.findByText(/opens only on the machine it runs on, at localhost; you opened it at team\.example\.com/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/this computer/)).toBeNull();
  });

  it("knows localhost by name and by number", () => {
    expect(openedLocally("http://localhost:8765")).toBe(true);
    expect(openedLocally("http://127.0.0.1:8765")).toBe(true);
    expect(openedLocally("http://[::1]:8765")).toBe(true);
    expect(openedLocally("https://team.example.com")).toBe(false);
  });
});
