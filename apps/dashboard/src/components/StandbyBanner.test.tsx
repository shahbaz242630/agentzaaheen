import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Standby } from "../api";
import { StandbyBanner } from "./StandbyBanner";

const inStandby: Standby = { standby: true, may_go_live: true };
const live: Standby = { standby: false, may_go_live: false };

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

function passkeyAt(hostname: string) {
  vi.stubGlobal(
    "PublicKeyCredential",
    Object.assign(FakeCredential, {
      parseCreationOptionsFromJSON: (o: unknown) => o,
      parseRequestOptionsFromJSON: (o: unknown) => o,
    }),
  );
  const get = vi.fn(() => Promise.resolve(new FakeCredential("b3duZXI")));
  vi.stubGlobal("navigator", { credentials: { get } });
  vi.stubGlobal("location", { hostname, protocol: "http:", port: "" });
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

describe("standby banner", () => {
  it("shows nothing on a live copy, or when it cannot be read", async () => {
    const fetch = serve({ "GET /api/standby": [200, live] });
    const { container } = render(<StandbyBanner />);
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalled();
    });
    expect(container).toBeEmptyDOMElement();
    cleanup();
    serve({ "GET /api/standby": [503, { detail: "standby.store_unavailable" }] });
    const again = render(<StandbyBanner />);
    await vi.waitFor(() => {
      expect(again.container).toBeEmptyDOMElement();
    });
  });

  it("says the copy reads no mail and sends nothing, and goes live with the owner's passkey", async () => {
    const fetch = serve({
      "GET /api/standby": [200, inStandby],
      "POST /api/standby/live": [
        [409, { detail: "standby.needs_passkey" }],
        [200, live],
      ],
      "POST /api/standby/options": [200, { options: { challenge: "live" } }],
    });
    const get = passkeyAt("localhost");
    render(<StandbyBanner />);
    expect(await screen.findByText(/it reads no mail and sends nothing/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Go live" }));
    expect(await screen.findByRole("status")).toHaveTextContent("This copy is live now");
    expect(screen.queryByRole("button", { name: "Go live" })).toBeNull();
    expect(get).toHaveBeenCalledOnce();
    expect(bodiesOf(fetch, "/api/standby/live")).toEqual([{}, { credential: { id: "b3duZXI" } }]);
  });

  it("offers no button to anyone but the owner", async () => {
    serve({ "GET /api/standby": [200, { standby: true, may_go_live: false }] });
    render(<StandbyBanner />);
    expect(await screen.findByText(/Only the owner can take it out of standby/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Go live" })).toBeNull();
  });

  it("explains a refusal in plain words and stays in standby", async () => {
    serve({
      "GET /api/standby": [200, inStandby],
      "POST /api/standby/live": [
        [409, { detail: "standby.needs_passkey" }],
        [409, { detail: "standby.passkey_failed" }],
      ],
      "POST /api/standby/options": [200, { options: { challenge: "live" } }],
    });
    passkeyAt("localhost");
    render(<StandbyBanner />);
    await userEvent.click(await screen.findByRole("button", { name: "Go live" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("this copy stays in standby");
    expect(screen.getByRole("button", { name: "Go live" })).toBeEnabled();
  });

  it("says when the page is not at an address passkeys work at", async () => {
    serve({
      "GET /api/standby": [200, inStandby],
      "POST /api/standby/live": [409, { detail: "standby.needs_passkey" }],
    });
    passkeyAt("10.0.0.5");
    render(<StandbyBanner />);
    await userEvent.click(await screen.findByRole("button", { name: "Go live" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Passkeys only work/);
  });

  it("falls back to general words for an unknown refusal", async () => {
    serve({
      "GET /api/standby": [200, inStandby],
      "POST /api/standby/live": [500, { detail: "something.else" }],
    });
    render(<StandbyBanner />);
    await userEvent.click(await screen.findByRole("button", { name: "Go live" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That did not work. Please try again.");
  });
});
