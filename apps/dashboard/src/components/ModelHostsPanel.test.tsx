import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ModelHost, ModelHosts } from "../api";
import { ModelHostsPanel } from "./ModelHostsPanel";

const IMPORTED: ModelHost = {
  label: "local-gemma",
  kind: "openai_compatible",
  host: "models.example.com",
  trust: "private",
  uses: ["chat", "embed", "search"],
  jobs: ["level2", "level2b", "embed", "search"],
  context_tokens: null,
  embed_dims: null,
  verdict: null,
  tested_at: null,
};
const TESTED: ModelHost = {
  label: "office-gpu",
  kind: "openai_compatible",
  host: "gpu.example.com",
  trust: "cloud",
  uses: ["chat"],
  jobs: [],
  context_tokens: 16384,
  embed_dims: 768,
  verdict: "model_host.passed",
  tested_at: new Date(Date.now() - 2 * 3600 * 1000).toISOString(),
};

function serve(status: number, body: unknown) {
  const fetch = vi.fn(() => Promise.resolve(new Response(JSON.stringify(body), { status })));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the Models panel (ADR-046 slice 1, read only)", () => {
  it("shows each host's label, host name, trust, uses, jobs and last test", async () => {
    const answer: ModelHosts = { switches: true, hosts: [IMPORTED, TESTED] };
    const fetch = serve(200, answer);
    render(<ModelHostsPanel />);
    expect(await screen.findByText("local-gemma")).toBeInTheDocument();
    expect(fetch).toHaveBeenCalledWith("/api/model-hosts", expect.anything());
    expect(screen.getByText("models.example.com")).toBeInTheDocument();
    expect(screen.getByText("Your model host (private)")).toBeInTheDocument();
    expect(screen.getByText("Cloud: no customer data")).toBeInTheDocument();
    expect(screen.getByText("Does: Level 2, Level 2b, Meaning, Web search.")).toBeInTheDocument();
    expect(screen.getByText("Not tested yet.")).toBeInTheDocument();
    expect(screen.getByText("Does no job yet.", { exact: false })).toBeInTheDocument();
    expect(
      screen.getByText("Last tested 2 h ago: passed, 16,384 tokens of context, meanings of 768 numbers.", {
        exact: false,
      }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull(); // read only: nothing to press yet
  });

  it("says a test that did not pass, with nothing measured", async () => {
    const failed = { ...TESTED, context_tokens: null, embed_dims: null, verdict: "model_host.refused" };
    serve(200, { switches: true, hosts: [failed] });
    render(<ModelHostsPanel />);
    expect(await screen.findByText("Last tested 2 h ago: did not pass.", { exact: false })).toBeInTheDocument();
  });

  it("says no model is connected on a fresh install", async () => {
    serve(200, { switches: true, hosts: [] });
    render(<ModelHostsPanel />);
    expect(await screen.findByText("No model connected: answers by search only.")).toBeInTheDocument();
  });

  it("says the hosts live in the laptop database without one", async () => {
    serve(200, { switches: false, hosts: [] });
    render(<ModelHostsPanel />);
    expect(await screen.findByText(/start the dashboard with --switches/)).toBeInTheDocument();
  });

  it("says the list could not be loaded when the server does not answer", async () => {
    serve(503, { detail: "model_hosts.store_unavailable" });
    render(<ModelHostsPanel />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });
});
