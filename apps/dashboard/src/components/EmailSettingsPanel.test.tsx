import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { EmailSettings } from "../api";
import { EmailSettingsPanel, listsProblem, parseList } from "./EmailSettingsPanel";

const BASE = "/api/workspaces/eva/email-settings";
const CHOICES = ["how_to", "account", "billing", "bug", "feedback", "thanks", "sales", "other"];
const SIGNED = { id: "signed" };
const page = (changes: Partial<EmailSettings> = {}): EmailSettings => ({
  may_read: true,
  may_change: true,
  vip_senders: ["vip@example.com"],
  routine_categories: [],
  languages: ["en"],
  routine_choices: CHOICES,
  changed_at: null,
  ...changes,
});

type Route = [status: number, body: unknown];

// A pretend server: each POST answers the next reply queued for its path.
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
  vi.stubGlobal("navigator", { credentials: { get: vi.fn(() => Promise.resolve(new FakeCredential())) } });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("EmailSettingsPanel", () => {
  it("loads nothing until asked, then shows the lists with plain help", async () => {
    const fetch = serve({ [`${BASE}/read`]: [[200, page()]] });
    render(<EmailSettingsPanel slug="eva" name="Eva" />);
    expect(fetch).not.toHaveBeenCalled(); // VIP senders are addresses: only on request
    await userEvent.click(screen.getByRole("button", { name: "Show email triage settings" }));
    expect(await screen.findByLabelText("VIP senders")).toHaveValue("vip@example.com");
    expect(screen.getByLabelText("Languages handled")).toHaveValue("en");
    expect(screen.getByText(/only when the sender is proven/)).toBeInTheDocument();
    expect(screen.getByText(/Leave all unticked and nothing is routine/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Thank-you notes" })).not.toBeChecked();
    expect(posts(fetch)).toEqual([{ path: `${BASE}/read`, body: {} }]);
  });

  it("saves a stricter change at once, lowercased and once each", async () => {
    const saved = page({ vip_senders: ["boss@example.com", "vip@example.com"] });
    const fetch = serve({ [`${BASE}/read`]: [[200, page()]], [BASE]: [[200, saved]] });
    render(<EmailSettingsPanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show email triage settings" }));
    const box = await screen.findByLabelText("VIP senders");
    await userEvent.type(box, "\nBoss@Example.com, vip@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
    expect(posts(fetch)[1]).toEqual({
      path: BASE,
      body: { vip_senders: ["vip@example.com", "boss@example.com"], routine_categories: [], languages: ["en"] },
    });
  });

  it("asks Windows Hello when a routine kind is ticked, signing exactly those lists", async () => {
    windowsHello();
    const lists = { vip_senders: ["vip@example.com"], routine_categories: ["thanks"], languages: ["en"] };
    const fetch = serve({
      [`${BASE}/read`]: [[200, page()]],
      [BASE]: [
        [409, { detail: "email_settings.needs_passkey" }],
        [200, page({ routine_categories: ["thanks"] })],
      ],
      [`${BASE}/options`]: [[200, { options: { challenge: "c" } }]],
    });
    render(<EmailSettingsPanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show email triage settings" }));
    await userEvent.click(await screen.findByRole("checkbox", { name: "Thank-you notes" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
    expect(posts(fetch).slice(1)).toEqual([
      { path: BASE, body: lists },
      { path: `${BASE}/options`, body: lists },
      { path: BASE, body: { ...lists, credential: SIGNED } },
    ]);
    expect(screen.getByRole("checkbox", { name: "Thank-you notes" })).toBeChecked();
  });

  it("refuses a bad address or language before sending anything", async () => {
    const fetch = serve({ [`${BASE}/read`]: [[200, page()]] });
    render(<EmailSettingsPanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show email triage settings" }));
    await userEvent.type(await screen.findByLabelText("VIP senders"), "\nnot-an-address");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent('"not-an-address" is not an email address.');
    expect(posts(fetch)).toHaveLength(1);
  });

  it("says what the server refused, in plain words", async () => {
    serve({ [`${BASE}/read`]: [[200, page()]], [BASE]: [[409, { detail: "email_settings.changed_meanwhile" }]] });
    render(<EmailSettingsPanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show email triage settings" }));
    await userEvent.type(await screen.findByLabelText("VIP senders"), "\nnew@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Someone else changed these just now.");
  });

  it("lets a member read but not change, and tells a viewer nothing", async () => {
    serve({ [`${BASE}/read`]: [[200, page({ may_change: false, changed_at: "2026-12-07T09:00:00Z" })]] });
    render(<EmailSettingsPanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show email triage settings" }));
    expect(await screen.findByLabelText("VIP senders")).toBeDisabled();
    expect(screen.getByText("Only owners and admins can change these.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(screen.getByText(/Last changed/)).toBeInTheDocument();
    cleanup();
    serve({ [`${BASE}/read`]: [[200, page({ may_read: false, may_change: false, vip_senders: [], languages: [] })]] });
    render(<EmailSettingsPanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show email triage settings" }));
    expect(await screen.findByText("Only members, admins and owners can see these settings.")).toBeInTheDocument();
    expect(screen.queryByLabelText("VIP senders")).toBeNull();
  });

  it("says when the laptop database is off", async () => {
    serve({ [`${BASE}/read`]: [[503, { detail: "email_settings.read_only" }]] });
    render(<EmailSettingsPanel slug="eva" name="Eva" />);
    await userEvent.click(screen.getByRole("button", { name: "Show email triage settings" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Start the dashboard with --switches.");
  });
});

describe("the lists' own checks", () => {
  it("splits on lines, commas and spaces, lowercased, each once", () => {
    expect(parseList(" A@x.example,\nb@x.example  a@x.example ;; ")).toEqual(["a@x.example", "b@x.example"]);
    expect(parseList("")).toEqual([]);
  });

  it("names the first problem", () => {
    const ok = { vip_senders: ["a@x.example"], routine_categories: [], languages: ["en"] };
    expect(listsProblem(ok)).toBeNull();
    expect(listsProblem({ ...ok, vip_senders: Array.from({ length: 201 }, (_, i) => `p${String(i)}@x.example`) })).toMatch(
      /At most 200/,
    );
    expect(listsProblem({ ...ok, vip_senders: [`a@${"b".repeat(330)}`] })).toMatch(/not an email address/);
    expect(listsProblem({ ...ok, languages: [] })).toBe("Keep at least one language.");
    expect(listsProblem({ ...ok, languages: Array.from({ length: 21 }, () => "en") })).toMatch(/At most 20/);
    expect(listsProblem({ ...ok, languages: ["eng"] })).toMatch(/two-letter/);
  });
});
