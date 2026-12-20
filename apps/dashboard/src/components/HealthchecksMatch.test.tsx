import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, type AssignmentsPage } from "../api";
import { PasskeyProblem } from "../passkey";
import { assignSaid, checkCount, checkLabel, HealthchecksTagChoice, UnownedChecks } from "./HealthchecksMatch";
import { actionCount, unownedWords, waitingSentence } from "./homeData";

const SIGNED = { id: "cred", response: { signature: "sig" } };
// Made-up projects and checks only.
const LOST = { key: "k-lost", name: "Mystery job", slug: "mystery", status: "down" };
const BARE = { key: "k-bare", name: null, slug: "bare-check", status: "up" };
const GROUP = { connector: "healthchecks", display_name: "Healthchecks", items: [LOST, BARE] };
const PAGE: AssignmentsPage = {
  available: true,
  checked: true,
  count: 2,
  groups: [GROUP],
  projects: [
    { slug: "acme", name: "Acme Tools" },
    { slug: "bright-lamp", name: "Bright Lamp" },
  ],
};
const AFTER: AssignmentsPage = { ...PAGE, count: 1, groups: [{ ...GROUP, items: [BARE] }] };

// The first of what was found (a test fails plainly if there is none).
function first<T>(found: T[]): T {
  const [one] = found;
  if (one === undefined) throw new Error("nothing found");
  return one;
}

type Answer = [number, unknown];

function serve(routes: Record<string, Answer[]>) {
  const queues = new Map(Object.entries(routes).map(([k, v]) => [k, [...v]]));
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const queue = queues.get(`${init?.method ?? "GET"} ${path}`) ?? [];
    const [status, body] = (queue.length > 1 ? queue.shift() : queue[0]) ?? [404, { detail: "missing" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posted(fetch: ReturnType<typeof serve>) {
  return fetch.mock.calls
    .filter(([, init]) => init?.method === "POST")
    .map(([path, init]) => ({ path, body: JSON.parse(typeof init?.body === "string" ? init.body : "{}") as Record<string, unknown> }));
}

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

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("checks that belong to no project", () => {
  it("lists each by name (else its short name) with a Belongs to choice", async () => {
    serve({ "GET /api/assignments": [[200, PAGE]] });
    render(<UnownedChecks canSign />);
    expect(await screen.findByText("2 checks belong to no project yet")).toBeInTheDocument();
    expect(screen.getByText("Mystery job")).toBeInTheDocument();
    expect(screen.getByText("mystery · down")).toBeInTheDocument();
    expect(screen.getByText("bare-check")).toBeInTheDocument();
    const choices = screen.getAllByRole("combobox", { name: "Belongs to" });
    expect(within(first(choices)).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Choose a project…",
      "Acme Tools",
      "Bright Lamp",
    ]);
    expect(first(screen.getAllByRole("button", { name: "Save" }))).toBeDisabled();
  });

  it("saves a choice with one Windows Hello touch and shows the new list", async () => {
    const credentials = windowsHello();
    const fetch = serve({
      "GET /api/assignments": [[200, PAGE]],
      "POST /api/assignments": [[409, { detail: "assign.needs_passkey" }], [200, AFTER]],
      "POST /api/assignments/options": [[200, { options: { challenge: "c" } }]],
    });
    render(<UnownedChecks canSign />);
    const choice = first(await screen.findAllByRole("combobox", { name: "Belongs to" }));
    await userEvent.selectOptions(choice, "bright-lamp");
    await userEvent.click(first(screen.getAllByRole("button", { name: "Save" })));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved: that check now belongs to Bright Lamp.");
    expect(screen.getByText("1 check belongs to no project yet")).toBeInTheDocument();
    expect(screen.queryByText("Mystery job")).toBeNull();
    expect(credentials.get).toHaveBeenCalledTimes(1);
    const sent = { connector: "healthchecks", key: "k-lost", project: "bright-lamp" };
    expect(posted(fetch)).toEqual([
      { path: "/api/assignments", body: sent },
      { path: "/api/assignments/options", body: sent },
      { path: "/api/assignments", body: { ...sent, credential: SIGNED } },
    ]);
  });

  it("says plainly when the choice was refused", async () => {
    windowsHello();
    serve({
      "GET /api/assignments": [[200, PAGE]],
      "POST /api/assignments": [[409, { detail: "assign.needs_passkey" }], [409, { detail: "assign.passkey_failed" }]],
      "POST /api/assignments/options": [[200, { options: { challenge: "c" } }]],
    });
    render(<UnownedChecks canSign />);
    const choice = first(await screen.findAllByRole("combobox", { name: "Belongs to" }));
    await userEvent.selectOptions(choice, "acme");
    await userEvent.click(first(screen.getAllByRole("button", { name: "Save" })));
    expect(await screen.findByRole("alert")).toHaveTextContent("Windows Hello did not confirm it.");
  });

  it("asks for a passkey first when there is none, and shows nothing when every check has a project", async () => {
    serve({ "GET /api/assignments": [[200, PAGE]] });
    const { unmount } = render(<UnownedChecks canSign={false} />);
    expect(await screen.findByText(/Set up your passkey first/)).toBeInTheDocument();
    expect(first(screen.getAllByRole("combobox", { name: "Belongs to" }))).toBeDisabled();
    unmount();
    serve({ "GET /api/assignments": [[200, { ...PAGE, count: 0, groups: [] }]] });
    const { container } = render(<UnownedChecks canSign />);
    await vi.waitFor(() => {
      expect(container).toBeEmptyDOMElement();
    });
  });

  it.each([
    [503, "assign.store_unavailable"],
    [403, "assign.not_allowed"], // only the owner sees check names: they cross workspaces
  ])("shows nothing when the list cannot be read (%i)", async (status, detail) => {
    const fetch = serve({ "GET /api/assignments": [[status, { detail }]] });
    const { container } = render(<UnownedChecks canSign />);
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalled();
    });
    expect(container).toBeEmptyDOMElement();
  });
});

describe("the words", () => {
  it("count, label and explain refusals plainly", () => {
    expect(checkCount(1)).toBe("1 check belongs");
    expect(checkCount(3)).toBe("3 checks belong");
    expect(checkLabel({ key: "k", name: null, slug: null, status: "up" })).toBe("A check with no name");
    expect(assignSaid(new ApiError("/api/assignments", 403, "assign.not_allowed"))).toMatch(/Only the owner/);
    expect(assignSaid(new ApiError("/api/assignments", 409, "assign.something_new"))).toMatch(/did not work/);
    expect(assignSaid(new ApiError("/api/assignments", 500))).toMatch(/did not work/);
    expect(assignSaid(new PasskeyProblem("cancelled"))).toBeTruthy();
    expect(assignSaid("odd")).toMatch(/did not work/);
  });

  it("puts the checks with no project on Home as one item", () => {
    expect(unownedWords(1)).toBe("1 Healthchecks check belongs to no project");
    expect(unownedWords(4)).toBe("4 Healthchecks checks belong to no project");
    expect(actionCount([], {}, {}, 0, {}, 4)).toBe(1);
    expect(actionCount([], {}, {}, 2, {}, 0)).toBe(2);
    expect(waitingSentence([], {}, 0, {}, {}, 2)).toBe("2 Healthchecks checks belong to no project.");
  });
});

describe("the Connect wizard's tag", () => {
  it("says checks match by themselves and folds the tag of its own away", () => {
    render(
      <HealthchecksTagChoice slug="acme" open={false}>
        <input aria-label="Your own tag" />
      </HealthchecksTagChoice>,
    );
    expect(screen.getByText(/Checks are matched to this project automatically/)).toBeInTheDocument();
    expect(screen.getByText("acme")).toBeInTheDocument();
    expect(screen.getByText("Use a different tag").closest("details")).not.toHaveAttribute("open");
  });

  it("opens when a tag is already typed, and names the short name before a project is chosen", () => {
    render(
      <HealthchecksTagChoice slug={null} open>
        <input aria-label="Your own tag" />
      </HealthchecksTagChoice>,
    );
    expect(screen.getByText("the project's short name")).toBeInTheDocument();
    expect(screen.getByText("Use a different tag").closest("details")).toHaveAttribute("open");
  });
});
