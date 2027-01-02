// What the publishing tests share: a made-up publisher, a pretend server and a pretend passkey.
import { vi } from "vitest";

import type { Publication, PublishFile, Publisher, PublishingPage } from "../api";

export const REVIEW = "11111111-2222-4333-8444-555555555555";
export const SIGNED = { id: "cred", response: { signature: "sig" } };
export const KEY = `github_pat_${"k".repeat(70)}`;
const AT = "2026-12-23T09:00:00Z";

export const PUBLISHER: Publisher = {
  connected: true,
  repo: "corner-shop/website",
  folder: "content/blog",
  public: true,
  base: "main",
  protection: "pull_request",
  checked_at: AT,
  connected_at: AT,
  key_ends: "2027-03-01T00:00:00Z",
};
export const PAGE: PublishingPage = {
  available: true,
  publisher: PUBLISHER,
  may_connect: true,
  may_disconnect: true,
  may_publish: true,
  publications: [],
};
export const FILE: PublishFile = {
  title: "Garden tips",
  text: '---\ntitle: "Garden tips"\ndate: 2026-12-23\n---\n\nWater early. [More](https://example.com/water)\n',
  path: "content/blog/2026-12-23-garden-tips.md",
  repo: "corner-shop/website",
  public: true,
  base: "main",
  protection: "pull_request",
  links: ["https://example.com/water"],
  names: [],
  outside_text: false,
  left_out: [],
  still_in: [],
  digest: "d".repeat(64),
};
export const PUBLICATION: Publication = {
  id: "99999999-2222-4333-8444-555555555555",
  review_id: REVIEW,
  state: "opened",
  code: "publish.opened",
  says: "The pull request is open.",
  repo: "corner-shop/website",
  public: true,
  path: FILE.path,
  pull_url: "https://github.com/corner-shop/website/pull/7",
  approved_at: AT,
  finished_at: AT,
  branch: "agentzaaheen/publish-99999999-2222-4333-8444-555555555555",
  may_close: false,
};

export type Answer = [status: number, body: unknown] | "no answer";

// "path" answers its queued replies in turn (the last one again when it runs out).
export function serve(routes: Record<string, Answer[]>) {
  const queues = new Map(Object.entries(routes).map(([k, v]) => [k, [...v]]));
  const fetch = vi.fn<(path: string, init?: RequestInit) => Promise<Response>>((path) => {
    const queue = queues.get(path) ?? [];
    const answer = (queue.length > 1 ? queue.shift() : queue[0]) ?? ([404, { detail: "missing" }] as const);
    if (answer === "no answer") return Promise.reject(new TypeError("made up: the connection was lost"));
    const [status, body] = answer;
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

export function sent(fetch: ReturnType<typeof serve>) {
  return fetch.mock.calls.map(([path, init]) => ({
    path,
    body: JSON.parse(typeof init?.body === "string" ? init.body : "{}") as Record<string, unknown>,
  }));
}

export function passkey() {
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
  const credentials = { get: vi.fn(() => Promise.resolve(new FakeCredential())) };
  vi.stubGlobal("navigator", { credentials });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
  return credentials;
}
