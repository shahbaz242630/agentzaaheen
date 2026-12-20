import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AlertKey, AlertKeys } from "../api";
import { AlertKeysPanel } from "./AlertKeysPanel";

const unset = (setting: AlertKey["setting"]): AlertKey => ({
  setting,
  saved: false,
  ends_with: null,
  saved_at: null,
  from_credential: false,
  changed: false,
});
const none: AlertKeys = { switches: true, vault: true, settings: [unset("ntfy"), unset("healthchecks"), unset("checker")] };
const savedTopic: AlertKeys = {
  ...none,
  settings: [
    { ...unset("ntfy"), saved: true, ends_with: "wxyz", saved_at: "2026-12-10T09:00:00Z", changed: true },
    { ...unset("healthchecks"), from_credential: true },
    unset("checker"),
  ],
};
const TOPIC = "made-up-topic-for-tests-wxyz"; // built here, never a real topic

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

// Opens a setting's card: its own page (an article named by its heading) replaces the cards.
const section = async (name: RegExp) => {
  await userEvent.click(await screen.findByRole("button", { name }));
  return within(await screen.findByRole("article", { name }));
};
const back = () => userEvent.click(screen.getByRole("button", { name: "All alert settings" }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("alert settings", () => {
  it("saves the ntfy topic with the owner's passkey and shows only its last four characters", async () => {
    const fetch = serve({
      "GET /api/alert-keys": [200, none],
      "POST /api/alert-keys/ntfy": [
        [409, { detail: "alerts.needs_passkey" }],
        [200, savedTopic],
      ],
      "POST /api/alert-keys/ntfy/options": [200, { options: { challenge: "ntfy" } }],
    });
    const get = passkeyHere();
    render(<AlertKeysPanel canSign />);
    const ntfy = await section(/Phone alerts/);
    await userEvent.type(ntfy.getByLabelText("ntfy topic"), ` ${TOPIC} `);
    await userEvent.click(ntfy.getByRole("button", { name: "Save" }));
    expect(await ntfy.findByText(/ending in wxyz/)).toBeInTheDocument();
    expect(ntfy.getByText(/Restart Agent Zaaheen to use it/)).toBeInTheDocument();
    expect(ntfy.queryByLabelText("ntfy topic")).toBeNull(); // never kept on the page: the field closed
    expect(get).toHaveBeenCalledOnce();
    expect(bodiesOf(fetch, "/api/alert-keys/ntfy")).toEqual([
      { value: TOPIC, checker_db: null },
      { value: TOPIC, checker_db: null, credential: { id: "b3duZXI" } },
    ]);
    expect(document.body.textContent).not.toContain(TOPIC);
    await back();
    expect(await screen.findByRole("list", { name: "Alerts" })).toHaveTextContent("Phone alerts (ntfy)Saved · restart to use");
    const ping = await section(/Briefing heartbeat/);
    expect(ping.getByText("Saved value")).toBeInTheDocument();
    expect(ping.getByText(/A server credential was used for this/)).toBeInTheDocument();
  });

  it("sends the checker's id with its key", async () => {
    const fetch = serve({
      "GET /api/alert-keys": [200, none],
      "POST /api/alert-keys/checker": [409, { detail: "alerts.bad_checker_db" }],
    });
    passkeyHere();
    render(<AlertKeysPanel canSign />);
    const checker = await section(/Uptime targets/);
    const save = checker.getByRole("button", { name: "Save" });
    await userEvent.type(checker.getByLabelText("D1 read key"), "k".repeat(30));
    expect(save).toBeDisabled(); // the id too, or nothing to save
    await userEvent.type(checker.getByLabelText(/Checker id/), "a/b");
    await userEvent.click(save);
    expect(await screen.findByRole("alert")).toHaveTextContent("ACCOUNT_ID/DATABASE_ID");
    expect(bodiesOf(fetch, "/api/alert-keys/checker")).toEqual([{ value: "k".repeat(30), checker_db: "a/b" }]);
  });

  it("tests and removes a saved value, saying each result in plain words", async () => {
    const fetch = serve({
      "GET /api/alert-keys": [200, savedTopic],
      "POST /api/alert-keys/ntfy/test": [
        [200, { passed: true, verdict: "alerts.test_passed" }],
        [200, { passed: false, verdict: "alerts.test_failed" }],
        [409, { detail: "alerts.standby" }],
      ],
      "POST /api/alert-keys/ntfy/remove": [
        [409, { detail: "alerts.needs_passkey" }],
        [200, none],
      ],
      "POST /api/alert-keys/ntfy/remove/options": [200, { options: { challenge: "remove" } }],
    });
    passkeyHere();
    render(<AlertKeysPanel canSign />);
    const ntfy = await section(/Phone alerts/);
    await userEvent.click(ntfy.getByRole("button", { name: "Test" }));
    expect(await ntfy.findByRole("status")).toHaveTextContent("Check your phone");
    await userEvent.click(ntfy.getByRole("button", { name: "Test" }));
    expect(await ntfy.findByText(/did not work with the saved value/)).toBeInTheDocument();
    await userEvent.click(ntfy.getByRole("button", { name: "Test" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("in standby");
    await userEvent.click(ntfy.getByRole("button", { name: "Remove" }));
    expect(await ntfy.findByText("Nothing saved yet.")).toBeInTheDocument();
    expect(bodiesOf(fetch, "/api/alert-keys/ntfy/remove")).toEqual([{}, { credential: { id: "b3duZXI" } }]);
  });

  it("is read-only without a passkey, a vault or a database", async () => {
    serve({ "GET /api/alert-keys": [200, none] });
    render(<AlertKeysPanel canSign={false} />);
    expect(await screen.findByText(/Set up your passkey first/)).toBeInTheDocument();
    const ntfy = await section(/Phone alerts/);
    expect(ntfy.queryByLabelText("ntfy topic")).toBeNull();
    expect(ntfy.getByText(/Set up your passkey first/)).toBeInTheDocument();
    cleanup();
    serve({ "GET /api/alert-keys": [200, { ...none, vault: false }] });
    render(<AlertKeysPanel canSign />);
    expect(await screen.findByText(/vault's key was not found/)).toBeInTheDocument();
    cleanup();
    serve({ "GET /api/alert-keys": [200, { switches: false, vault: false, settings: [] }] });
    render(<AlertKeysPanel canSign />);
    expect(await screen.findByText(/Read-only here/)).toBeInTheDocument();
    expect(screen.queryByLabelText("ntfy topic")).toBeNull();
  });

  it("says when the settings could not be loaded", async () => {
    serve({ "GET /api/alert-keys": [503, { detail: "alerts.store_unavailable" }] });
    render(<AlertKeysPanel canSign />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });
});
