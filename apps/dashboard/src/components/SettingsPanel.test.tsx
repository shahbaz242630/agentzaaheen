import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RegistryPage, TenantSettings } from "../api";
import sample from "../contract/sample.json";
import { CustomizeView } from "./CustomizeView";

const page = { ...(sample.registry as RegistryPage), switches: true };
const SIGNED = { id: "cred", response: { signature: "sig" } };
const DEFAULTS: TenantSettings = {
  switches: true,
  time_zone: "Asia/Dubai",
  briefing_gather_time: "05:00",
  briefing_send_time: "07:00",
  weekly_meeting_day: "monday",
  owner_display_name: "Chairman",
  product_name: "Agent Zaaheen",
  changed_at: null,
};
const WANTED = {
  time_zone: "Asia/Dubai",
  briefing_gather_time: "05:00",
  briefing_send_time: "07:00",
  weekly_meeting_day: "friday",
  owner_display_name: "Founder",
  product_name: "Acme Ops",
};

type Route = [status: number, body: unknown];

// A pretend server: GETs answer the passkey and the settings; each POST answers the next reply queued for it.
function serve(start: TenantSettings, replies: Record<string, Route[]> = {}) {
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    if (init?.method !== "POST") {
      const body = path === "/api/passkey" ? { enrolled: true, enrolment_open: false } : start;
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    }
    const [status, body] = replies[path]?.shift() ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posts(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][])
    .filter(([, init]) => init?.method === "POST")
    .map(([path, init]) => ({ path, body: JSON.parse(init?.body as string) as Record<string, unknown> }));
}

// A pretend Windows Hello at localhost that signs with a fixed answer.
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

async function show(over: { switches?: boolean; onSettings?: (saved: TenantSettings) => void } = {}) {
  render(
    <CustomizeView
      page={{ ...page, switches: over.switches ?? true }}
      projectName={(id) => id}
      onChange={vi.fn()}
      onSettings={over.onSettings ?? vi.fn()}
    />,
  );
  await userEvent.click(screen.getByRole("tab", { name: "Settings" }));
  return screen.findByRole("heading", { name: "Settings" });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the tenant's settings on the Customize page", () => {
  it("shows today's defaults until something is saved", async () => {
    windowsHello();
    serve(DEFAULTS);
    expect(await show()).toBeInTheDocument();
    expect(screen.getByText(/These are the defaults/)).toBeInTheDocument();
    expect(screen.getByLabelText("Time zone")).toHaveValue("Asia/Dubai");
    expect(screen.getByLabelText("Summaries gathered at")).toHaveValue("05:00");
    expect(screen.getByLabelText("Briefing sent at")).toHaveValue("07:00");
    expect(screen.getByLabelText("Weekly meeting")).toHaveValue("monday");
    expect(screen.getByLabelText("Your name on the page")).toHaveValue("Chairman");
    expect(screen.getByLabelText("Product name")).toHaveValue("Agent Zaaheen");
    expect(screen.getByRole("button", { name: "Save settings" })).toBeDisabled(); // nothing changed yet
  });

  it("saving asks Windows Hello to sign exactly these values, then the page follows them", async () => {
    const credentials = windowsHello();
    const saved: TenantSettings = { ...DEFAULTS, ...WANTED, weekly_meeting_day: "friday", changed_at: new Date().toISOString() };
    const fetch = serve(DEFAULTS, {
      "/api/settings": [
        [409, { detail: "settings.needs_passkey" }],
        [200, saved],
      ],
      "/api/settings/options": [[200, { options: { challenge: "c" } }]],
    });
    const onSettings = vi.fn();
    await show({ onSettings });
    await userEvent.selectOptions(screen.getByLabelText("Weekly meeting"), "friday");
    await userEvent.clear(screen.getByLabelText("Your name on the page"));
    await userEvent.type(screen.getByLabelText("Your name on the page"), "  Founder ");
    await userEvent.clear(screen.getByLabelText("Product name"));
    await userEvent.type(screen.getByLabelText("Product name"), "Acme Ops");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByText(/confirmed with Windows Hello/)).toBeInTheDocument();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(posts(fetch)).toEqual([
      { path: "/api/settings", body: WANTED },
      { path: "/api/settings/options", body: WANTED },
      { path: "/api/settings", body: { ...WANTED, credential: SIGNED } },
    ]);
    expect(onSettings).toHaveBeenCalledWith(saved);
  });

  it("gathering after the briefing cannot be sent, and says why", async () => {
    windowsHello();
    const fetch = serve(DEFAULTS);
    await show();
    await userEvent.clear(screen.getByLabelText("Summaries gathered at"));
    await userEvent.type(screen.getByLabelText("Summaries gathered at"), "08:00");
    expect(screen.getByRole("button", { name: "Save settings" })).toBeDisabled();
    expect(screen.getByText("The summaries must be gathered before the briefing is sent.")).toBeInTheDocument();
    expect(posts(fetch)).toEqual([]);
  });

  it("a refusal from the server is explained in plain words", async () => {
    windowsHello();
    serve(DEFAULTS, { "/api/settings": [[409, { detail: "settings.bad_zone" }]] });
    await show();
    await userEvent.clear(screen.getByLabelText("Product name"));
    await userEvent.type(screen.getByLabelText("Product name"), "Acme Ops");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/That time zone isn't one this computer knows/);
  });

  it("without the laptop database the settings are shown read-only", async () => {
    windowsHello();
    serve({ ...DEFAULTS, switches: false });
    await show({ switches: false });
    expect(screen.getByText(/Read-only here/)).toBeInTheDocument();
    expect(screen.getByLabelText("Product name")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save settings" })).toBeDisabled();
  });
});
