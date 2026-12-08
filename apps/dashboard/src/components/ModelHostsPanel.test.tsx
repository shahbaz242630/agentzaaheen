import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { HostTest, ModelHost, ModelHosts } from "../api";
import { ATTESTATION, ModelHostsPanel } from "./ModelHostsPanel";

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
  warnings: [],
  data_allowed: true,
  known_cloud: false,
  imported: true,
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
  warnings: [],
  data_allowed: false,
  known_cloud: false,
  imported: false,
};
const PASSED: HostTest = {
  passed: true,
  verdict: "model_host.passed",
  stage: "done",
  code: null,
  status: null,
  models: ["qwen3:8b", "qwen3:14b"],
  context_tokens: 32768,
  embed_dims: null,
  search_results: null,
  warnings: ["model_host.warn_context_not_measured"],
};
const FAKE_KEY = "fake-key-" + "c9".repeat(10); // built here, never a real key

type Call = { path: string; init: RequestInit | undefined };
type Answer = { status?: number; body: unknown };

// Each path answers in turn from its list (the last answer repeats).
function serve(answers: Record<string, Answer[]>): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) => {
      calls.push({ path, init });
      const list = answers[`${init?.method ?? "GET"} ${path}`];
      const found = list === undefined ? undefined : (list.length > 1 ? list.shift() : list[0]);
      if (found === undefined) return Promise.resolve(new Response("{}", { status: 404 }));
      return Promise.resolve(new Response(JSON.stringify(found.body), { status: found.status ?? 200 }));
    }),
  );
  return calls;
}

const list = (hosts: ModelHost[]): Answer => ({ body: { switches: true, hosts } satisfies ModelHosts });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the Models panel (ADR-046 slices 1 and 4)", () => {
  it("shows each host's label, host name, trust, uses, jobs and last test, never an address or a key", async () => {
    serve({ "GET /api/model-hosts": [list([IMPORTED, TESTED])] });
    render(<ModelHostsPanel canSign />);
    expect(await screen.findByText("local-gemma", { selector: "span" })).toBeInTheDocument();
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
    expect(screen.queryByText(/https?:\/\//)).toBeNull();
  });

  it("says how far documents are read again for a new meaning model, and nothing once done", async () => {
    const rereading: ModelHosts = { switches: true, hosts: [IMPORTED], rereading: { done: 120, total: 1602 } };
    serve({ "GET /api/model-hosts": [{ body: rereading }] });
    render(<ModelHostsPanel canSign />);
    expect(
      await screen.findByText("Re-reading 120 of 1,602 passages for the new meaning model.", { exact: false }),
    ).toBeInTheDocument();
    cleanup();
    serve({ "GET /api/model-hosts": [{ body: { switches: true, hosts: [IMPORTED], rereading: null } }] });
    render(<ModelHostsPanel canSign />);
    expect(await screen.findByText("local-gemma", { selector: "span" })).toBeInTheDocument();
    expect(screen.queryByText(/Re-reading/)).toBeNull();
  });

  it("says a test that did not pass, its warnings, and when a private host gets nothing", async () => {
    const failed = { ...TESTED, context_tokens: null, embed_dims: null, verdict: "model_host.refused" };
    const stale = { ...IMPORTED, label: "stale", data_allowed: false, warnings: ["model_host.warn_context_small"] };
    serve({ "GET /api/model-hosts": [list([failed, stale])] });
    render(<ModelHostsPanel />);
    expect(await screen.findByText("Last tested 2 h ago: did not pass.", { exact: false })).toBeInTheDocument();
    expect(screen.getByText(/under 16,384 tokens/)).toBeInTheDocument();
    expect(screen.getByText(/until it passes a test again/)).toBeInTheDocument();
  });

  it("says no model is connected on a fresh install", async () => {
    serve({ "GET /api/model-hosts": [list([])] });
    render(<ModelHostsPanel />);
    expect(await screen.findByText("No model connected: answers by search only.")).toBeInTheDocument();
  });

  it("says the hosts live in the laptop database without one", async () => {
    serve({ "GET /api/model-hosts": [{ body: { switches: false, hosts: [] } }] });
    render(<ModelHostsPanel />);
    expect(await screen.findByText(/start the dashboard with --switches/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add host" })).toBeNull();
  });

  it("says the list could not be loaded when the server does not answer", async () => {
    serve({ "GET /api/model-hosts": [{ status: 503, body: { detail: "model_hosts.store_unavailable" } }] });
    render(<ModelHostsPanel />);
    expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument();
  });

  it("adds a host only after its exact values pass a test, and never keeps the key", async () => {
    const calls = serve({
      "GET /api/model-hosts": [list([])],
      "POST /api/model-hosts/test": [{ body: PASSED }],
      "POST /api/model-hosts": [list([TESTED])],
    });
    render(<ModelHostsPanel canSign />);
    fireEvent.click(await screen.findByRole("button", { name: "Add host" }));
    fireEvent.change(screen.getByLabelText("Label"), { target: { value: "office-gpu" } });
    fireEvent.change(screen.getByLabelText("Address (scheme, host and port)"), {
      target: { value: "https://gpu.example.com" },
    });
    fireEvent.change(screen.getByLabelText("Model name, as the host knows it"), { target: { value: "qwen3:8b" } });
    fireEvent.click(screen.getByRole("button", { name: "Key" }));
    fireEvent.change(screen.getByLabelText("Key"), { target: { value: FAKE_KEY } });
    const add = screen.getByRole("button", { name: "Add host" });
    expect(add).toBeDisabled(); // not tested yet
    fireEvent.click(screen.getByRole("button", { name: "Test" }));
    expect(await screen.findByText(/Test: passed/)).toHaveTextContent(/32,768 tokens of context/);
    expect(screen.getByText(/could not be measured/)).toBeInTheDocument();
    const tested = calls.find((c) => c.path === "/api/model-hosts/test");
    expect(JSON.parse(tested?.init?.body as string)).toEqual({
      label: "office-gpu",
      kind: "openai_compatible",
      base_url: "https://gpu.example.com",
      upstream_model: "qwen3:8b",
      uses: ["chat"],
      auth: "bearer",
      api_key: FAKE_KEY,
    });
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Add host" })).toBeEnabled();
    });
    fireEvent.change(screen.getByLabelText("Model name, as the host knows it"), { target: { value: "qwen3:14b" } });
    expect(screen.getByRole("button", { name: "Add host" })).toBeDisabled(); // other values: test again
    fireEvent.change(screen.getByLabelText("Model name, as the host knows it"), { target: { value: "qwen3:8b" } });
    fireEvent.click(screen.getByRole("button", { name: "Add host" }));
    expect(await screen.findByText("office-gpu", { selector: "span" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Key")).toBeNull(); // the form is gone, and the key with it
    expect(calls.filter((c) => c.path === "/api/model-hosts" && c.init?.method === "POST")).toHaveLength(1);
  });

  it("says a refused test in plain words and keeps Add closed", async () => {
    const refused: HostTest = { ...PASSED, passed: false, verdict: "model_host.refused_auth", stage: "completion", code: "net.auth", models: [] };
    serve({ "GET /api/model-hosts": [list([])], "POST /api/model-hosts/test": [{ body: refused }] });
    render(<ModelHostsPanel canSign />);
    fireEvent.click(await screen.findByRole("button", { name: "Add host" }));
    fireEvent.click(screen.getByRole("button", { name: "Search (SearXNG)" }));
    fireEvent.click(screen.getByRole("button", { name: "Test" }));
    expect(await screen.findByText(/it refused the key/)).toHaveTextContent(/completion step, net.auth/);
    expect(screen.getByRole("button", { name: "Add host" })).toBeDisabled();
  });

  it("says why a test did not run", async () => {
    serve({
      "GET /api/model-hosts": [list([])],
      "POST /api/model-hosts/test": [{ status: 429, body: { detail: "model_hosts.rate_limited" } }],
    });
    render(<ModelHostsPanel canSign />);
    fireEvent.click(await screen.findByRole("button", { name: "Add host" }));
    fireEvent.click(screen.getByRole("button", { name: "Test" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Five tests in ten minutes/);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("button", { name: "Test" })).toBeNull();
  });

  it("marks a host private only with the attestation ticked", async () => {
    const calls = serve({
      "GET /api/model-hosts": [list([TESTED])],
      "POST /api/model-hosts/office-gpu/trust": [{ status: 403, body: { detail: "model_hosts.not_allowed" } }],
    });
    render(<ModelHostsPanel canSign />);
    fireEvent.click(await screen.findByRole("button", { name: "Mark private" }));
    const confirm = screen.getByRole("button", { name: "Mark private with Windows Hello" });
    expect(confirm).toBeDisabled();
    fireEvent.click(screen.getByLabelText(ATTESTATION));
    fireEvent.click(confirm);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your role can't make this change.");
    const asked = calls.find((c) => c.path.endsWith("/trust"));
    expect(JSON.parse(asked?.init?.body as string)).toMatchObject({ attested: true });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText(ATTESTATION)).toBeNull();
  });

  it("never offers Mark private for a known cloud, and offers Stop trusting for a private host", async () => {
    const cloudy = { ...TESTED, label: "cloudy", known_cloud: true };
    const calls = serve({
      "GET /api/model-hosts": [list([cloudy, { ...IMPORTED, jobs: [] }])],
      "POST /api/model-hosts/local-gemma/distrust": [list([cloudy])],
    });
    render(<ModelHostsPanel canSign />);
    await screen.findByText("cloudy", { selector: "span" });
    expect(screen.queryByRole("button", { name: "Mark private" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Stop trusting" }));
    await waitFor(() => {
      expect(screen.queryByText("local-gemma", { selector: "span" })).toBeNull();
    });
    expect(calls.some((c) => c.path === "/api/model-hosts/local-gemma/distrust")).toBe(true);
  });

  it("removes only a host that does no job, and tests a saved host again", async () => {
    const calls = serve({
      "GET /api/model-hosts": [list([IMPORTED, TESTED])],
      "POST /api/model-hosts/office-gpu/remove": [list([IMPORTED])],
      "POST /api/model-hosts/local-gemma/test": [{ body: PASSED }],
    });
    render(<ModelHostsPanel canSign />);
    const ours = (await screen.findByText("local-gemma", { selector: "span" })).closest("li");
    const gpu = screen.getByText("office-gpu", { selector: "span" }).closest("li");
    if (ours === null || gpu === null) throw new Error("both hosts are listed");
    expect(within(ours).getByRole("button", { name: "Remove" })).toBeDisabled();
    fireEvent.click(within(ours).getByRole("button", { name: "Test again" }));
    await waitFor(() => {
      expect(calls.filter((c) => c.path === "/api/model-hosts")).toHaveLength(2); // reloaded after the test
    });
    fireEvent.click(within(gpu).getByRole("button", { name: "Remove" }));
    await waitFor(() => {
      expect(screen.queryByText("office-gpu", { selector: "span" })).toBeNull();
    });
  });

  it("moves a job to a host that passed its test", async () => {
    const calls = serve({
      "GET /api/model-hosts": [list([IMPORTED, TESTED])],
      "POST /api/model-jobs/level2": [list([{ ...IMPORTED, jobs: ["level2b", "embed", "search"] }, { ...TESTED, jobs: ["level2"] }])],
    });
    render(<ModelHostsPanel canSign />);
    const level2 = await screen.findByLabelText("Level 2");
    expect(within(level2).getAllByRole("option").map((o) => o.textContent)).toEqual(["local-gemma", "office-gpu"]);
    expect(within(screen.getByLabelText("Meaning")).queryByText("office-gpu")).toBeNull(); // not used for meaning
    fireEvent.change(level2, { target: { value: "office-gpu" } });
    await waitFor(() => {
      expect(screen.getByText("Does: Level 2.")).toBeInTheDocument();
    });
    const moved = calls.find((c) => c.path === "/api/model-jobs/level2");
    expect(JSON.parse(moved?.init?.body as string)).toMatchObject({ label: "office-gpu" });
  });
});
