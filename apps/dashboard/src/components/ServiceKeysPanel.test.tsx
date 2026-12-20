import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ServiceKey, ServiceKeys } from "../api";
import { ServiceKeysPanel } from "./ServiceKeysPanel";

const unset = (setting: ServiceKey["setting"]): ServiceKey => ({
  setting,
  saved: false,
  ends_with: null,
  saved_at: null,
  from_credential: false,
  changed: false,
  testable: setting === "healthchecks",
});
const none: ServiceKeys = {
  switches: true,
  vault: true,
  settings: [unset("exa"), unset("tavily"), unset("healthchecks"), unset("traces")],
};
const savedExa: ServiceKeys = {
  ...none,
  settings: [
    { ...unset("exa"), saved: true, ends_with: "wxyz", saved_at: "2026-12-10T09:00:00Z", changed: true },
    { ...unset("tavily"), from_credential: true },
    { ...unset("healthchecks"), saved: true, ends_with: "abcd", saved_at: "2026-12-10T09:00:00Z" },
    unset("traces"),
  ],
};
const KEY = "made-up-exa-key-for-tests-wxyz"; // built here, never a real key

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

function passkeyHere() {
  vi.stubGlobal(
    "PublicKeyCredential",
    Object.assign(FakeCredential, {
      parseCreationOptionsFromJSON: (o: unknown) => o,
      parseRequestOptionsFromJSON: (o: unknown) => o,
    }),
  );
  const get = vi.fn(() => Promise.resolve(new FakeCredential("b3duZXI")));
  vi.stubGlobal("navigator", { credentials: { get } });
  vi.stubGlobal("location", { hostname: "localhost", protocol: "http:", port: "" });
  return get;
}

function bodiesOf(fetch: ReturnType<typeof serve>, path: string): unknown[] {
  return fetch.mock.calls
    .filter(([p, init]) => p === path && init?.method === "POST")
    .map(([, init]) => JSON.parse(init?.body as string) as unknown);
}

// Opens a key's card: its own page (an article named by its heading) replaces the cards.
const section = async (name: RegExp) => {
  await userEvent.click(await screen.findByRole("button", { name }));
  return within(await screen.findByRole("article", { name }));
};
const back = () => userEvent.click(screen.getByRole("button", { name: "All keys" }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("service keys", () => {
  it("saves the Exa key with the owner's passkey and shows only its last four characters", async () => {
    const fetch = serve({
      "GET /api/service-keys": [200, none],
      "POST /api/service-keys/exa": [
        [409, { detail: "services.needs_passkey" }],
        [200, savedExa],
      ],
      "POST /api/service-keys/exa/options": [200, { options: { challenge: "exa" } }],
    });
    const get = passkeyHere();
    render(<ServiceKeysPanel canSign />);
    const exa = await section(/Web search \(Exa\)/);
    await userEvent.type(exa.getByLabelText("Exa API key"), ` ${KEY} `);
    await userEvent.click(exa.getByRole("button", { name: "Save" }));
    expect(await exa.findByText(/ending in wxyz/)).toBeInTheDocument();
    expect(exa.getByText(/Restart Agent Zaaheen to use it/)).toBeInTheDocument();
    expect(exa.queryByLabelText("Exa API key")).toBeNull(); // never kept on the page: the field closed
    expect(exa.queryByRole("button", { name: "Test" })).toBeNull(); // a search costs money: no test
    expect(exa.getByRole("button", { name: "Replace" })).toBeInTheDocument();
    expect(get).toHaveBeenCalledOnce();
    expect(bodiesOf(fetch, "/api/service-keys/exa")).toEqual([{ value: KEY }, { value: KEY, credential: { id: "b3duZXI" } }]);
    expect(document.body.textContent).not.toContain(KEY);
    await back();
    const cards = await screen.findByRole("list", { name: "Service keys" });
    expect(cards).toHaveTextContent("Web search (Exa)Saved · restart to use");
    expect(cards).toHaveTextContent("Web search (Tavily)Not saved");
    const tavily = await section(/Web search \(Tavily\)/);
    expect(tavily.getByText(/A server credential was used for this/)).toBeInTheDocument();
  });

  it("says a refused key in plain words", async () => {
    serve({
      "GET /api/service-keys": [200, none],
      "POST /api/service-keys/traces": [409, { detail: "services.bad_key" }],
    });
    passkeyHere();
    render(<ServiceKeysPanel canSign />);
    const traces = await section(/Traces/);
    await userEvent.type(traces.getByLabelText("Send-only token"), "short");
    await userEvent.click(traces.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("16 to 512 characters");
  });

  it("tests the Healthchecks key and removes a saved key, saying each result in plain words", async () => {
    const fetch = serve({
      "GET /api/service-keys": [200, savedExa],
      "POST /api/service-keys/healthchecks/test": [
        [200, { passed: true, verdict: "services.test_passed" }],
        [200, { passed: false, verdict: "services.test_failed" }],
        [409, { detail: "services.not_allowed" }],
      ],
      "POST /api/service-keys/healthchecks/remove": [
        [409, { detail: "services.needs_passkey" }],
        [200, none],
      ],
      "POST /api/service-keys/healthchecks/remove/options": [200, { options: { challenge: "remove" } }],
    });
    passkeyHere();
    render(<ServiceKeysPanel canSign />);
    const hc = await section(/Monitoring/);
    await userEvent.click(hc.getByRole("button", { name: "Test" }));
    expect(await hc.findByRole("status")).toHaveTextContent("Read your checks once");
    await userEvent.click(hc.getByRole("button", { name: "Test" }));
    expect(await hc.findByText(/did not accept the saved key/)).toBeInTheDocument();
    await userEvent.click(hc.getByRole("button", { name: "Test" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only the owner");
    await userEvent.click(hc.getByRole("button", { name: "Remove" }));
    expect(await hc.findByText("Nothing saved yet.")).toBeInTheDocument();
    expect(bodiesOf(fetch, "/api/service-keys/healthchecks/remove")).toEqual([{}, { credential: { id: "b3duZXI" } }]);
  });

  it("is read-only without a passkey, a vault or a database", async () => {
    serve({ "GET /api/service-keys": [200, none] });
    render(<ServiceKeysPanel canSign={false} />);
    expect(await screen.findByText(/Set up your passkey first/)).toBeInTheDocument();
    const exa = await section(/Web search \(Exa\)/);
    expect(exa.getByText(/Set up your passkey first/)).toBeInTheDocument();
    expect(exa.queryByLabelText("Exa API key")).toBeNull();
    expect(exa.queryByRole("button", { name: "Replace" })).toBeNull();
    cleanup();
    serve({ "GET /api/service-keys": [200, { ...none, vault: false }] });
    render(<ServiceKeysPanel canSign />);
    expect(await screen.findByText(/vault's key was not found/)).toBeInTheDocument();
    cleanup();
    serve({ "GET /api/service-keys": [200, { switches: false, vault: false, settings: [] }] });
    render(<ServiceKeysPanel canSign />);
    expect(await screen.findByText(/Read-only here/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Exa API key")).toBeNull();
  });

  it("tells the tab around when a key's page opens and closes", async () => {
    serve({ "GET /api/service-keys": [200, savedExa] });
    const onOpenChange = vi.fn();
    render(<ServiceKeysPanel canSign onOpenChange={onOpenChange} />);
    const hc = await section(/Monitoring/);
    expect(hc.getByText(/ending in abcd/)).toBeInTheDocument();
    await back();
    expect(onOpenChange.mock.calls).toEqual([[true], [false]]);
  });

  it("says when the keys could not be loaded", async () => {
    serve({ "GET /api/service-keys": [503, { detail: "services.store_unavailable" }] });
    render(<ServiceKeysPanel canSign />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });
});
