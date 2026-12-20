// Signing in to the dashboard (ADR-SEC-010): nothing shows before Windows Hello, Sign out closes it,
// and the server's "sign in first" (3 hours idle, 12 hours, a restart) brings the sign-in screen back.
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import sample from "./contract/sample.json";
import { formatWhen } from "./format";
import { DEFAULT_SETTINGS } from "./settings";

const SIGNED = { id: "signed-answer" };

interface Server {
  signedIn: boolean;
  required: boolean;
  enrolled: boolean;
  // A fresh install: no passkey yet, so the first is set up with no code (ADR-SEC-015).
  firstRun: boolean;
  // When the passkey was set up (ISO), or null.
  setUpAt: string | null;
  // Set to make the next sign-in fail with this code.
  refuse: string | null;
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status });
}

// A pretend dashboard server: every route but the open ones answers 401 until signed in.
function serve(server: Server) {
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const post = init?.method === "POST";
    if (path === "/api/session" && !post) {
      return Promise.resolve(json(200, { required: server.required, signed_in: server.signedIn }));
    }
    if (path === "/api/passkey") {
      return Promise.resolve(
        json(200, {
          enrolled: server.enrolled,
          enrolment_open: false,
          first_run_open: server.firstRun && !server.enrolled,
          set_up_at: server.setUpAt,
        }),
      );
    }
    if (path === "/api/passkey/first/options") {
      if (server.enrolled) return Promise.resolve(json(403, { detail: "passkey.first_run_closed" }));
      return Promise.resolve(json(200, { options: { challenge: "first" } }));
    }
    if (path === "/api/passkey/first") {
      server.enrolled = true;
      server.signedIn = true;
      return Promise.resolve(json(200, { enrolled: true, enrolment_open: false, first_run_open: false, set_up_at: null }));
    }
    if (path === "/api/session/options") return Promise.resolve(json(200, { options: { challenge: "c" } }));
    if (path === "/api/session" && post) {
      if (server.refuse) {
        return Promise.resolve(json(server.refuse === "session.wait" ? 429 : 403, { detail: server.refuse }));
      }
      server.signedIn = true;
      return Promise.resolve(json(200, { required: true, signed_in: true }));
    }
    if (path === "/api/session/sign-out") {
      server.signedIn = false;
      return Promise.resolve(json(200, { required: true, signed_in: false }));
    }
    if (server.required && !server.signedIn) return Promise.resolve(json(401, { detail: "session.needed" }));
    if (path === "/api/workspaces") return Promise.resolve(json(200, sample.projects));
    if (path === "/api/models") return Promise.resolve(json(200, sample.models));
    if (path === "/api/registry") return Promise.resolve(json(200, sample.registry));
    if (path === "/api/summaries") return Promise.resolve(json(200, { connected: false, workspaces: {} }));
    if (path === "/api/briefings") return Promise.resolve(json(200, { connected: false, briefings: [] }));
    return Promise.resolve(json(404, { detail: "not.found" }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

// A pretend Windows Hello at localhost: it signs with a fixed answer, or the person closes it.
function windowsHello(outcome: "signs" | "cancels" = "signs") {
  class FakeCredential {
    toJSON() {
      return SIGNED;
    }
  }
  const credentials = {
    create: vi.fn(() => Promise.resolve(new FakeCredential())),
    get: vi.fn(() =>
      outcome === "signs"
        ? Promise.resolve(new FakeCredential())
        : Promise.reject(new DOMException("closed", "NotAllowedError")),
    ),
  };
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

function calls(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).map(([path, init]) => ({
    path,
    method: init?.method ?? "GET",
    headers: (init?.headers ?? {}) as Record<string, string>,
  }));
}

const server = (over: Partial<Server> = {}): Server => ({
  signedIn: false,
  required: true,
  enrolled: true,
  firstRun: false,
  setUpAt: null,
  refuse: null,
  ...over,
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("signing in", () => {
  it("shows only the sign-in screen until Windows Hello confirms, then the dashboard", async () => {
    const fetch = serve(server());
    const hello = windowsHello();
    render(<App />);
    const button = await screen.findByRole("button", { name: "Sign in with Windows Hello" });
    expect(screen.queryByRole("heading", { name: /^Good (morning|afternoon|evening)\./ })).not.toBeInTheDocument();
    expect(screen.getByText(/Confirm it's you/)).toBeInTheDocument();

    await userEvent.click(button);
    expect(await screen.findByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening)\./ })).toBeInTheDocument();
    expect(hello.get).toHaveBeenCalledTimes(1);
    expect(hello.get).toHaveBeenCalledWith({ publicKey: { parsed: { challenge: "c" } } }); // the server's challenge
    const signIn = calls(fetch).find((c) => c.path === "/api/session" && c.method === "POST");
    expect(signIn).toBeDefined();
    await userEvent.click(screen.getByRole("button", { name: /Chairman/ }));
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });

  it("opens straight on the dashboard when this browser is already signed in", async () => {
    serve(server({ signedIn: true }));
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening)\./ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Chairman/ }));
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });

  it("asks nothing and shows no Sign out where sign-in is not needed", async () => {
    serve(server({ required: false }));
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening)\./ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Chairman/ }));
    expect(screen.queryByRole("button", { name: "Sign out" })).not.toBeInTheDocument();
  });

  it("signs out with the button and shows the sign-in screen again", async () => {
    const state = server({ signedIn: true });
    const fetch = serve(state);
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: /Chairman/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("button", { name: "Sign in with Windows Hello" })).toBeInTheDocument();
    expect(calls(fetch).some((c) => c.path === "/api/session/sign-out" && c.method === "POST")).toBe(true);
    expect(state.signedIn).toBe(false);
  });

  it("brings the sign-in screen back, saying why, when the server says the sign-in ended", async () => {
    const state = server({ signedIn: true });
    serve(state);
    render(<App />);
    await screen.findByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening)\./ });
    state.signedIn = false; // 3 hours idle on the server
    const nav = screen.getByRole("navigation", { name: "Projects" });
    await userEvent.click(within(nav).getByRole("button", { name: /Zaaheen/ }));
    expect(await screen.findByRole("button", { name: "Sign in with Windows Hello" })).toBeInTheDocument();
    expect(screen.getByText(/You were signed out/)).toBeInTheDocument();
  });

  it("explains a refused passkey and the one-minute wait, and stays on the sign-in screen", async () => {
    const state = server({ refuse: "session.sign_in_failed" });
    serve(state);
    windowsHello();
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Sign in with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That passkey was not accepted");
    state.refuse = "session.wait";
    await userEvent.click(screen.getByRole("button", { name: "Sign in with Windows Hello" }));
    expect(await screen.findByText(/Sign-in waits one minute/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /^Good (morning|afternoon|evening)\./ })).not.toBeInTheDocument();
  });

  it("says nothing changed when Windows Hello is closed", async () => {
    serve(server());
    windowsHello("cancels");
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Sign in with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Windows Hello was closed");
  });

  it("with no passkey yet, offers the set-up instead of a sign-in that can't work", async () => {
    serve(server({ enrolled: false }));
    windowsHello();
    render(<App />);
    const button = await screen.findByRole("button", { name: "Sign in with Windows Hello" });
    expect(await screen.findByText(/No passkey yet/)).toBeInTheDocument();
    expect(button).toBeDisabled();
  });

  it("on a fresh install, sets up Windows Hello with no code and opens the dashboard", async () => {
    const state = server({ enrolled: false, firstRun: true });
    const fetch = serve(state);
    const hello = windowsHello();
    render(<App />);
    const setUp = await screen.findByRole("button", { name: "Set up Windows Hello" });
    expect(screen.queryByRole("button", { name: "Sign in with Windows Hello" })).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Code" })).not.toBeInTheDocument(); // no code to find
    expect(screen.queryByText(/--enrol-passkey|terminal/)).not.toBeInTheDocument();

    await userEvent.click(setUp);
    expect(await screen.findByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening)\./ })).toBeInTheDocument();
    expect(hello.create).toHaveBeenCalledWith({ publicKey: { parsed: { challenge: "first" } } });
    const sent = calls(fetch).filter((c) => c.method === "POST").map((c) => c.path);
    expect(sent).toEqual(["/api/passkey/first/options", "/api/passkey/first"]);
  });

  it("offers no code-free set-up once a passkey exists, and explains if it was just taken", async () => {
    serve(server({ enrolled: true, firstRun: true }));
    windowsHello();
    render(<App />);
    expect(await screen.findByRole("button", { name: "Sign in with Windows Hello" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Set up Windows Hello" })).not.toBeInTheDocument();
    cleanup();

    // The page still thought none existed, but another set-up got there first.
    const state = server({ enrolled: false, firstRun: true });
    serve(state);
    render(<App />);
    const setUp = await screen.findByRole("button", { name: "Set up Windows Hello" });
    state.enrolled = true;
    await userEvent.click(setUp);
    expect(await screen.findByRole("alert")).toHaveTextContent("A passkey is already set up");
  });

  it("names a passkey set up in the last day, so one nobody here made is seen", async () => {
    const justNow = new Date(Date.now() - 5 * 60_000).toISOString();
    serve(server({ firstRun: true, setUpAt: justNow }));
    windowsHello();
    render(<App />);
    const notice = await screen.findByRole("note");
    expect(notice).toHaveTextContent(`A passkey was set up on ${formatWhen(justNow, DEFAULT_SETTINGS.time_zone)}`);
    expect(notice).toHaveTextContent("If that wasn't you");
    expect(screen.getByRole("button", { name: "Sign in with Windows Hello" })).toBeEnabled();
  });

  it("says nothing about an older passkey's set-up time", async () => {
    serve(server({ setUpAt: "2026-10-20T12:00:00Z" }));
    windowsHello();
    render(<App />);
    await screen.findByRole("button", { name: "Sign in with Windows Hello" });
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("explains the one-minute wait after too many first-run tries", async () => {
    const fetch = serve(server({ enrolled: false, firstRun: true }));
    windowsHello();
    const answer = fetch.getMockImplementation();
    fetch.mockImplementation((path: string, init?: RequestInit) =>
      path === "/api/passkey/first/options"
        ? Promise.resolve(json(429, { detail: "passkey.first_run_wait" }))
        : (answer as (p: string, i?: RequestInit) => Promise<Response>)(path, init),
    );
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Set up Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Setting up waits one minute");
  });

  it("at 127.0.0.1 points to localhost, where passkeys work", async () => {
    serve(server());
    vi.stubGlobal("location", { hostname: "127.0.0.1", port: "8765" });
    render(<App />);
    expect(await screen.findByRole("link", { name: "http://localhost:8765" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sign in with Windows Hello" })).not.toBeInTheDocument();
  });

  it("marks the page's own calls as the Chairman's actions", async () => {
    const fetch = serve(server({ signedIn: true }));
    render(<App />);
    await screen.findByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening)\./ });
    const reads = calls(fetch).filter((c) => c.path === "/api/workspaces");
    expect(reads.length).toBeGreaterThan(0);
    expect(reads.every((c) => c.headers["X-AgentZaaheen-Active"] === "1")).toBe(true);
  });
});
