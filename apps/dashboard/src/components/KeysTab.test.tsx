import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ServiceKeys } from "../api";
import { KeysTab } from "./KeysTab";

const KEY = { switches: true, vault: true, saved: false, saved_at: null };
const SAVED = { ...KEY, saved: true, saved_at: "2026-12-10T09:00:00Z" };
const unset = (setting: "exa" | "tavily" | "healthchecks" | "traces") => ({
  setting,
  saved: false,
  ends_with: null,
  saved_at: null,
  from_credential: false,
  changed: false,
  testable: false,
});
const services: ServiceKeys = {
  switches: true,
  vault: true,
  settings: [unset("exa"), unset("tavily"), unset("healthchecks"), unset("traces")],
};

function serve() {
  const fetch = vi.fn(() => Promise.resolve(new Response(JSON.stringify(services), { status: 200 })));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function tab(overrides: Partial<Parameters<typeof KeysTab>[0]> = {}) {
  return (
    <KeysTab
      claudeKey={SAVED}
      serverToken={KEY}
      modelKey={{ ...KEY, vault: false }}
      canSign
      busy={false}
      onSaveClaudeKey={vi.fn()}
      onSaveServerToken={vi.fn()}
      onSaveModelKey={vi.fn()}
      {...overrides}
    />
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the Keys tab", () => {
  it("shows each key as a card with its status in words", async () => {
    serve();
    render(tab());
    const cards = screen.getByRole("list", { name: "Model keys" });
    expect(cards).toHaveTextContent("Claude API keySaved");
    expect(cards).toHaveTextContent("Server model keyVault not ready");
    expect(cards).toHaveTextContent("Server access tokenNot needed now");
    expect(await screen.findByRole("list", { name: "Service keys" })).toHaveTextContent("Web search (Exa)Not saved");
  });

  it("hides the other cards while one key's page is open, and keeps the service keys loaded", async () => {
    const fetch = serve();
    render(tab());
    await screen.findByRole("list", { name: "Service keys" });
    await userEvent.click(screen.getByRole("button", { name: "Claude API key" }));
    expect(screen.getByRole("heading", { name: "Claude API key" })).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Service keys" })).toBeNull(); // hidden under the key's page
    await userEvent.click(screen.getByRole("button", { name: "All keys" }));
    expect(screen.getByRole("list", { name: "Service keys" })).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledOnce(); // not loaded again on Back

    await userEvent.click(screen.getByRole("button", { name: "Web search (Exa)" }));
    expect(screen.queryByRole("list", { name: "Model keys" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "All keys" }));
    expect(screen.getByRole("list", { name: "Model keys" })).toBeInTheDocument();
  });

  it("opens the model key and the token pages, and leaves out a key without a database", async () => {
    serve();
    render(tab({ claudeKey: { ...KEY, switches: false } }));
    expect(screen.queryByRole("button", { name: "Claude API key" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Server model key" }));
    expect(screen.getByText(/Set up the vault's master key first/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "All keys" }));
    await userEvent.click(screen.getByRole("button", { name: "Server access token" }));
    expect(screen.getByText(/Optional. Only needed when a model host asks for a token/)).toBeInTheDocument();
  });

  it("shows no model keys section when none can be changed here", async () => {
    serve();
    render(tab({ claudeKey: null, serverToken: null, modelKey: null }));
    expect(await screen.findByRole("list", { name: "Service keys" })).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Model keys" })).toBeNull();
  });
});
