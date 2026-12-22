import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, api, onOuterSignInEnded, onSignedOut } from "./api";
import { App } from "./App";
import { failureReply } from "./components/ChatPanel";
import { reason } from "./components/RegistrySwitch";
import sample from "./contract/sample.json";
import { notDone, OUTER_SIGN_IN_ENDED, OUTER_SIGN_IN_WORDS } from "./outerSignIn";

// The dashboard may sit behind an outer sign-in (a proxy). When its session ends it answers every call with a
// redirect; the page must say so once, clearly, and keep what the person typed.

// What a browser gives fetch(..., { redirect: "manual" }) for any redirect: no status, no headers, no body.
function redirected(): Response {
  return Object.defineProperties(new Response(null), {
    type: { value: "opaqueredirect" },
    status: { value: 0 },
    ok: { value: false },
  });
}

const SETTINGS = {
  switches: false,
  time_zone: "Asia/Dubai",
  briefing_gather_time: "05:00",
  briefing_send_time: "07:00",
  weekly_meeting_day: "monday",
  owner_display_name: "Chairman",
  product_name: "Agent Zaaheen",
  changed_at: null,
};

function answer(path: string): unknown {
  if (path === "/api/session") return { required: false, signed_in: false };
  if (path === "/api/workspaces") return sample.projects.map((project) => ({ ...project, sample: false, live: true }));
  if (path === "/api/models") return sample.models;
  if (path === "/api/registry") return sample.registry;
  if (path === "/api/settings") return SETTINGS;
  if (path.endsWith("/chat/conversation")) return { kept: false, turns: [] };
  return {};
}

// "ok": our server answers. "ended": the outer sign-in answers. "offline": nothing answers.
let network: "ok" | "ended" | "offline";
let fetchMock: ReturnType<typeof vi.fn<(path: string, init?: RequestInit) => Promise<Response>>>;

beforeEach(() => {
  network = "ok";
  fetchMock = vi.fn((path: string) => {
    if (network === "ended") return Promise.resolve(redirected());
    if (network === "offline") return Promise.reject(new TypeError("Failed to fetch"));
    return Promise.resolve(new Response(JSON.stringify(answer(path)), { status: 200 }));
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const calls: [string, string, () => Promise<unknown>][] = [
  ["a read", "GET", () => api.projects()],
  ["a POST", "POST", () => api.withdraw("x")],
  ["a PATCH", "PATCH", () => api.editChain("eva", "x", { name: "Daily", task: "Look", steps: [] })],
  ["a PUT", "PUT", () => api.setChainSchedule("eva", "x", null)],
  ["a DELETE", "DELETE", () => api.removeFolder("eva", "x")],
  ["a download", "POST", () => api.exportLessons("eva")],
  ["the chat stream", "POST", () => api.askStream(null, "local-gemma", "Hello", () => undefined)],
];

describe("a call the outer sign-in answers", () => {
  it.each(calls)("%s says so with its own code, and tells the page", async (_name, method, call) => {
    network = "ended";
    const ended = vi.fn();
    const signedOut = vi.fn();
    const stops = [onOuterSignInEnded(ended), onSignedOut(signedOut)];
    const failure: unknown = await call().catch((e: unknown) => e);
    for (const stop of stops) stop();
    expect(failure).toBeInstanceOf(ApiError);
    expect(failure).toMatchObject({ code: OUTER_SIGN_IN_ENDED, status: null });
    expect(ended).toHaveBeenCalledTimes(1);
    expect(signedOut).not.toHaveBeenCalled(); // not the dashboard's own sign-in screen
    const init = fetchMock.mock.calls[0]?.[1];
    expect(init?.redirect).toBe("manual");
    expect(init?.method ?? "GET").toBe(method);
  });

  it.each(calls)("%s that finds no network is not called a sign-in problem", async (_name, _method, call) => {
    network = "offline";
    const ended = vi.fn();
    const stop = onOuterSignInEnded(ended);
    await expect(call()).rejects.toBeInstanceOf(TypeError);
    stop();
    expect(ended).not.toHaveBeenCalled();
  });

  it("never tells the person to just try again, nor shows the code", () => {
    const failure = new ApiError("/api/chat", null, OUTER_SIGN_IN_ENDED);
    expect(failureReply(failure, undefined, null)).toBe(`Your question was not sent. ${OUTER_SIGN_IN_WORDS}`);
    expect(reason(OUTER_SIGN_IN_ENDED)).toBe(OUTER_SIGN_IN_WORDS);
    expect(notDone("other.code")).toBe("That did not work. Please try again.");
    expect(notDone(null, "Not kept.")).toBe("Not kept.");
  });
});

// The browser tab comes back to the front: Home reads its figures again.
async function comeBack() {
  await act(async () => {
    window.dispatchEvent(new Event("focus"));
    await Promise.resolve();
  });
}

describe("the notice", () => {
  it("shows over the page once the sign-in ended, keeps typed text, and LIVE goes away", async () => {
    render(<App />);
    expect(await screen.findByText("LIVE")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reload page" })).toBeNull();
    const message = screen.getByLabelText("Message");
    await userEvent.type(message, "half a question");

    network = "ended";
    await comeBack();
    await comeBack();
    const words = await screen.findAllByText(OUTER_SIGN_IN_WORDS);
    expect(words).toHaveLength(1); // one notice, however many calls failed
    expect(words[0]?.closest("[role=alert]")).not.toBeNull();
    expect(screen.queryByText("LIVE")).toBeNull();
    expect(screen.getByLabelText("Message")).toBe(message); // the same field: nothing was mounted again
    expect(message).toHaveValue("half a question");
  });

  it("reloads only when its button is pressed, by keyboard too", async () => {
    const reload = vi.fn();
    vi.stubGlobal("location", { pathname: "/", search: "", hash: "", hostname: "localhost", port: "8765", reload });
    render(<App />);
    await screen.findByText("LIVE");
    network = "ended";
    await comeBack();
    const button = await screen.findByRole("button", { name: "Reload page" });
    expect(reload).not.toHaveBeenCalled();
    await userEvent.tab();
    expect(button).toHaveFocus(); // the first stop on the page
    await userEvent.keyboard("{Enter}");
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("shows when the sign-in had already ended as the page opened, without blaming the server", async () => {
    network = "ended";
    render(<App />);
    const notice = (await screen.findByText(OUTER_SIGN_IN_WORDS)).closest<HTMLElement>("[role=alert]");
    expect(notice).not.toBeNull();
    if (notice !== null) expect(within(notice).getByRole("button", { name: "Reload page" })).toBeEnabled();
    expect(await screen.findByText("Could not load the workspaces.")).toBeInTheDocument();
    expect(screen.queryByText(/Is the dashboard server running/)).toBeNull();
  });

  it("does not show when the computer is offline", async () => {
    render(<App />);
    await screen.findByText("LIVE");
    const before = fetchMock.mock.calls.length;
    network = "offline";
    await comeBack();
    await waitFor(() => {
      expect(fetchMock.mock.calls.length).toBeGreaterThan(before);
    });
    expect(screen.queryByText(OUTER_SIGN_IN_WORDS)).toBeNull();
    expect(screen.queryByRole("button", { name: "Reload page" })).toBeNull();
  });
});
