import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ConnectionsPage, ImportOffer, ImportPage, ImportResult } from "../api";
import { CONNECT_PROBLEM } from "../format";
import { ConnectorsPanel } from "./ConnectorsPanel";

const SIGNED = { id: "cred", response: { signature: "sig" } };
const PAGE: ConnectionsPage = { available: true, projects: [] };
const GITHUB: ImportOffer = {
  id: "zaaheen/github",
  slug: "zaaheen",
  name: "Zaaheen",
  connector: "github",
  display_name: "GitHub",
  source: "GITHUB_READ_TOKEN_TEST",
  state: "ready",
  write_proof: "probe",
  unverified_reason: null,
};
const PADDLE: ImportOffer = {
  ...GITHUB,
  id: "zaaheen/paddle",
  connector: "paddle",
  display_name: "Paddle",
  source: "PADDLE_KEY_TEST",
  write_proof: "unavailable",
  unverified_reason: "Paddle checks a request's content before its permissions",
};
const OFFERS: ImportPage = {
  available: true,
  ready: 3,
  offers: [GITHUB, PADDLE, { ...GITHUB, id: "eva/github", slug: "eva", name: "Eva" }, { ...GITHUB, id: "x/github", state: "in_vault" }],
};
const DONE: ImportResult = {
  imported: 2,
  refused: 1,
  lines: [
    { slug: "zaaheen", connector: "github", display_name: "GitHub", source: "GITHUB_READ_TOKEN_TEST", imported: true, code: "connect.accepted", says: "Done.", probes: [] },
    { slug: "zaaheen", connector: "paddle", display_name: "Paddle", source: "PADDLE_KEY_TEST", imported: true, code: "connect.accepted_write_unverified", says: "Done.", probes: [] },
    { slug: "eva", connector: "github", display_name: "GitHub", source: "GITHUB_READ_TOKEN_TEST", imported: false, code: "connect.key_can_write", says: "The key is allowed to change things.", probes: [] },
  ],
  page: PAGE,
};

type Answer = [number, unknown];

function serve(routes: Record<string, Answer[]>) {
  const queues = new Map(Object.entries(routes).map(([k, v]) => [k, [...v]]));
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const queue = queues.get(`${init?.method ?? "GET"} ${path}`) ?? [];
    const [status, body] = (queue.length > 1 ? queue.shift() : queue[0]) ?? [404, { detail: "missing" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posted(fetch: ReturnType<typeof serve>) {
  return fetch.mock.calls
    .filter(([, init]) => init?.method === "POST")
    .map(([path, init]) => ({ path, body: JSON.parse(typeof init?.body === "string" ? init.body : "{}") as Record<string, unknown> }));
}

function windowsHello() {
  class FakeCredential {
    toJSON() {
      return SIGNED;
    }
  }
  const credentials = { get: vi.fn(() => Promise.resolve(new FakeCredential())) };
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
  vi.unstubAllGlobals();
});

describe("the import banner", () => {
  it("is not shown when there is nothing to import", async () => {
    serve({ "GET /api/connections": [[200, PAGE]], "GET /api/connections/import": [[200, { ...OFFERS, ready: 0, offers: [] }]] });
    render(<ConnectorsPanel canSign />);
    // The Project connections tab is there (no projects yet), with no banner above it.
    expect(await screen.findByText(/No projects yet/)).toBeInTheDocument();
    expect(screen.queryByText(/into the vault/)).toBeNull();
  });

  it("lists the ready keys by variable name only, and waits for the owner's word on Paddle", async () => {
    serve({ "GET /api/connections": [[200, PAGE]], "GET /api/connections/import": [[200, OFFERS]] });
    render(<ConnectorsPanel canSign />);
    expect(await screen.findByRole("heading", { name: "Import 3 keys into the vault" })).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Keys to import" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    expect(within(list).getByText("(from PADDLE_KEY_TEST)")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "Import 3 keys" });
    expect(button).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: /I made the Paddle key with only the read permissions/ }));
    expect(button).toBeEnabled();
  });

  it("imports with one Windows Hello touch and says what each key came to", async () => {
    const credentials = windowsHello();
    const fetch = serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/import": [[200, OFFERS], [200, { ...OFFERS, ready: 0, offers: [] }]],
      "POST /api/connections/import": [[409, { detail: "connect.needs_passkey" }], [200, DONE]],
      "POST /api/connections/import/options": [[200, { options: { challenge: "c" } }]],
    });
    render(<ConnectorsPanel canSign />);
    await userEvent.click(await screen.findByRole("checkbox", { name: /I made the Paddle key/ }));
    await userEvent.click(screen.getByRole("button", { name: "Import 3 keys" }));
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent("2 keys imported, 1 key not imported.");
    expect(status).toHaveTextContent("GitHub for eva: not imported. The key is allowed to change things.");
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(posted(fetch)).toEqual([
      { path: "/api/connections/import", body: { attest: ["zaaheen/paddle"] } },
      { path: "/api/connections/import/options", body: { attest: ["zaaheen/paddle"] } },
      { path: "/api/connections/import", body: { attest: ["zaaheen/paddle"], credential: SIGNED } },
    ]);
    expect(screen.queryByRole("button", { name: /^Import/ })).toBeNull();
  });

  it("says plainly when Windows Hello did not confirm", async () => {
    windowsHello();
    serve({
      "GET /api/connections": [[200, PAGE]],
      "GET /api/connections/import": [[200, { ...OFFERS, offers: [GITHUB], ready: 1 }]],
      "POST /api/connections/import": [[409, { detail: "connect.needs_passkey" }], [409, { detail: "connect.passkey_failed" }]],
      "POST /api/connections/import/options": [[200, { options: { challenge: "c" } }]],
    });
    render(<ConnectorsPanel canSign />);
    await userEvent.click(await screen.findByRole("button", { name: "Import 1 key" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(CONNECT_PROBLEM["connect.passkey_failed"] ?? "(none)");
  });

  it("without a passkey it says to set one up", async () => {
    serve({ "GET /api/connections": [[200, PAGE]], "GET /api/connections/import": [[200, OFFERS]] });
    render(<ConnectorsPanel canSign={false} />);
    expect(await screen.findByRole("heading", { name: "Import 3 keys into the vault" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Import 3 keys" })).toBeNull();
  });
});
