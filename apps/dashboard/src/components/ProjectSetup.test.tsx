import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SetupOut, Weekday } from "../api";
import { ProjectSetup, ServicesFound, firstPlans, tooClose, usualTask } from "./ProjectSetup";

const SETUP = "/api/workspaces/sage/setup";
const OPEN: SetupOut = {
  connected: true,
  approved: null,
  may_approve: true,
  may_board: true,
  claude_key: true,
  zone: "Asia/Dubai",
  taken: [],
  latest_here: null,
  free: ["20:00", "20:20", "20:40", "21:00", "21:20"],
  unserved: [],
};
const WRITER = { id: "writer", title: "Content Writer", mission: "Write one good article." };
const RESEARCH = { id: "research", title: "Research", mission: "Find what matters." };
const EVERY_DAY = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const APPROVE = { name: "Approve with Windows Hello" };

function serve(routes: Record<string, [number, unknown]>) {
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${path}`;
    const signed = typeof init?.body === "string" && init.body.includes('"credential"');
    const [status, body] = (signed ? routes[`${key} signed`] : undefined) ?? routes[key] ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

// A pretend Windows Hello at localhost, and a server that keeps nothing without its answer.
const ASKS: Record<string, [number, unknown]> = {
  [`PUT ${SETUP}`]: [409, { detail: "setup.needs_passkey" }],
  [`POST ${SETUP}/options`]: [200, { options: { challenge: "abc" } }],
};
function windowsHello() {
  class FakeCredential {
    toJSON() {
      return { id: "signed" };
    }
  }
  vi.stubGlobal("PublicKeyCredential", Object.assign(FakeCredential, {
    parseCreationOptionsFromJSON: (o: unknown) => o,
    parseRequestOptionsFromJSON: (o: unknown) => o,
  }));
  vi.stubGlobal("navigator", { credentials: { get: vi.fn(() => Promise.resolve(new FakeCredential())) } });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
}

function sent(fetch: ReturnType<typeof serve>): unknown {
  const put = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(([, init]) => init?.method === "PUT");
  return put === undefined ? null : JSON.parse(put[1]?.body as string);
}

function show(extra: Partial<Parameters<typeof ProjectSetup>[0]> = {}) {
  const onApproved = vi.fn();
  render(
    <ProjectSetup
      slug="sage"
      name="Sage"
      brief="Sage helps people plan meals."
      documents={["README.md", "docs/pricing.md"]}
      agents={[WRITER, RESEARCH]}
      capMinor={null}
      busy={false}
      onApproved={onApproved}
      {...extra}
    />,
  );
  return onApproved;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("when each agent works, before anyone changes it", () => {
  const picked = (id: string, starts?: "daily" | "last" | "asked") => ({ id, title: id, mission: "Work.", ...(starts && { starts }) });

  it("starts them one after another, the one that reads the others last, and waits for a task where the job does", () => {
    const plans = firstPlans(
      [picked("boss", "last"), picked("dev", "asked"), picked("writer", "daily"), picked("own-role")],
      OPEN,
    );
    expect(Object.entries(plans).map(([id, p]) => [id, p.byItself, p.time])).toEqual([
      ["writer", true, "20:00"],
      ["own-role", true, "20:20"],
      ["boss", true, "20:40"],
      ["dev", false, "21:00"], // its own free time, for when the person ticks it
    ]);
  });

  it("keeps the order when the evening is full and earlier hours are used", () => {
    const plans = firstPlans([picked("boss", "last"), picked("writer"), picked("dev")], {
      ...OPEN,
      free: ["23:40", "19:40", "19:20", "19:00"],
    });
    expect([plans.writer?.time, plans.dev?.time, plans.boss?.time]).toEqual(["19:20", "19:40", "23:40"]);
  });

  it("starts one that reads the others' work after the agents the project already has, if the day has a free time", () => {
    const boss = [picked("boss", "last")];
    const free = ["20:20", "22:20", "22:40", "19:40"];
    expect(firstPlans(boss, { ...OPEN, free, latest_here: "22:00" }).boss?.time).toBe("22:20");
    const two = firstPlans([...boss, picked("writer")], { ...OPEN, free: ["20:20", "20:40", "22:20"], latest_here: "22:00" });
    expect([two.writer?.time, two.boss?.time]).toEqual(["20:20", "22:20"]);
    expect(firstPlans(boss, { ...OPEN, free: ["19:40", "19:20"], latest_here: "23:40" }).boss?.time).toBe("19:40");
  });

  it("does not start one that has nothing connected to work on, and gives its time to the others", () => {
    const plans = firstPlans([picked("support"), picked("writer")], {
      ...OPEN,
      unserved: [{ role_id: "support", needs: "mailbox" }],
    });
    expect([plans.support?.byItself, plans.writer?.byItself, plans.writer?.time]).toEqual([false, true, "20:00"]);
  });

  it("knows two starts are close only when they share a day, also over midnight", () => {
    const at = (time: string, ...days: Weekday[]) => ({ time, days });
    expect(tooClose(at("20:00", "monday"), at("20:19", "monday"))).toBe(true);
    expect(tooClose(at("20:00", "monday"), at("20:20", "monday"))).toBe(false);
    expect(tooClose(at("20:00", "monday"), at("20:00", "tuesday"))).toBe(false);
    expect(tooClose(at("23:55", "sunday"), at("00:05", "monday"))).toBe(true);
  });
});

describe("setting a project up with one approval", () => {
  it("sends exactly what the person left on the page", async () => {
    const fetch = serve({ [`GET ${SETUP}`]: [200, OPEN], [`PUT ${SETUP}`]: [200, OPEN] });
    const onApproved = show();
    const brief = await screen.findByRole("textbox", { name: "Project brief" });
    expect(brief).toHaveValue("Sage helps people plan meals.");
    await userEvent.clear(brief);
    await userEvent.type(brief, "Meal plans for families.");
    await userEvent.click(screen.getByRole("checkbox", { name: "docs/pricing.md" }));
    const research = screen.getByRole("group", { name: "Research" });
    await userEvent.click(within(research).getByRole("checkbox", { name: "Starts by itself" }));
    expect(within(research).getByText("It works only when you or a chain asks it.")).toBeInTheDocument();
    const cap = screen.getByLabelText("Most it may spend a month (USD)");
    await userEvent.clear(cap);
    await userEvent.type(cap, "12.50");
    await userEvent.click(screen.getByRole("button", APPROVE));
    await waitFor(() => {
      expect(onApproved).toHaveBeenCalledWith(OPEN);
    });
    expect(sent(fetch)).toEqual({
      setup: {
        brief: "Meal plans for families.",
        documents: ["README.md"],
        agents: [
          { role_id: "writer", schedule: { time: "20:00", days: EVERY_DAY, task: usualTask(WRITER.mission), on: true } },
          { role_id: "research", schedule: null },
        ],
        cap_minor: 1250,
        board: true,
      },
    });
  });

  it("says why these times, and when a chosen one is close to something else, without blocking", async () => {
    const fetch = serve({
      [`GET ${SETUP}`]: [200, { ...OPEN, taken: [{ time: "20:00", days: EVERY_DAY }], free: ["20:20", "20:40", "21:00"] }],
      [`PUT ${SETUP}`]: [200, OPEN],
    });
    const onApproved = show();
    expect(await screen.findByText(/keep clear of what already starts by itself on this install/)).toBeInTheDocument();
    expect(screen.queryByText(/The evening is full/)).not.toBeInTheDocument();
    const writer = screen.getByRole("group", { name: "Content Writer" });
    const time = within(writer).getByLabelText("Time (Asia/Dubai)");
    expect(time).toHaveValue("20:20");
    expect(screen.queryByText(/Close to something else/)).not.toBeInTheDocument();
    fireEvent.change(time, { target: { value: "20:10" } });
    expect(within(writer).getByText(/other work already starts at 20:00\. You can keep this time.* 20:20 is free\./)).toBeInTheDocument();
    fireEvent.change(time, { target: { value: "20:45" } });
    expect(within(writer).getByText(/Research starts at 20:40/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", APPROVE));
    await waitFor(() => {
      expect(onApproved).toHaveBeenCalled();
    });
    expect(sent(fetch)).toMatchObject({ setup: { agents: [{ schedule: { time: "20:45" } }, { schedule: { time: "20:40" } }] } });
  });

  it("says when the evening is full, and what an agent has nothing to work on without", async () => {
    serve({ [`GET ${SETUP}`]: [200, { ...OPEN, free: ["19:40", "19:20"], unserved: [{ role_id: "research", needs: "mailbox" }] }] });
    show();
    expect(await screen.findByText(/The evening is full, so some start earlier/)).toBeInTheDocument();
    const research = screen.getByRole("group", { name: "Research" });
    expect(within(research).getByRole("checkbox", { name: "Starts by itself" })).not.toBeChecked();
    expect(within(research).getByText(/No mailbox is connected to this project/)).toBeInTheDocument();
  });

  it("starts from what was approved before, and offers the scout's newer draft", async () => {
    const approved = { brief: "The approved words.", documents: ["README.md"], set_at: "2026-12-23T08:00:00Z" };
    serve({ [`GET ${SETUP}`]: [200, { ...OPEN, approved }] });
    show({ agents: [], capMinor: 2000 });
    const brief = await screen.findByRole("textbox", { name: "Project brief" });
    expect(brief).toHaveValue("The approved words.");
    expect(screen.getByRole("checkbox", { name: "docs/pricing.md" })).not.toBeChecked();
    expect(screen.getByLabelText("Most it may spend a month (USD)")).toHaveValue("20");
    expect(screen.getByText(/The agents Sage already has stay as they are/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Use the scout's new draft" }));
    expect(brief).toHaveValue("Sage helps people plan meals.");
  });

  it("says beside the button that it is saved, until something changes", async () => {
    const approved = { brief: "The approved words.", documents: ["README.md"], set_at: "2026-12-23T08:00:00Z" };
    const fetch = serve({ [`GET ${SETUP}`]: [200, { ...OPEN, approved }], [`PUT ${SETUP}`]: [200, OPEN] });
    show({ agents: [] });
    const brief = await screen.findByRole("textbox", { name: "Project brief" });
    expect(screen.getByText("The brief you approved. Every agent reads it first.")).toBeInTheDocument();
    await userEvent.type(brief, " More.");
    expect(screen.getByText(/^Not approved yet: the agents keep reading/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", APPROVE));
    expect(await screen.findByText(/^Approved and saved\./)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approved" })).toBeDisabled();
    expect(screen.queryByRole("button", APPROVE)).not.toBeInTheDocument();
    expect(screen.getByText("The brief you approved. Every agent reads it first.")).toBeInTheDocument();
    expect(sent(fetch)).toMatchObject({ setup: { brief: "The approved words. More." } });
    await userEvent.type(brief, " Again.");
    expect(screen.getByRole("button", APPROVE)).toBeEnabled();
    expect(screen.queryByText(/^Approved and saved\./)).not.toBeInTheDocument();
  });

  it("an agent ticked after the approval needs one of its own", async () => {
    serve({ [`GET ${SETUP}`]: [200, OPEN], [`PUT ${SETUP}`]: [200, OPEN] });
    const props = { slug: "sage", name: "Sage", brief: "Meals.", documents: [], capMinor: null, busy: false, onApproved: vi.fn() };
    const { rerender } = render(<ProjectSetup {...props} agents={[WRITER]} />);
    await userEvent.click(await screen.findByRole("button", APPROVE));
    expect(await screen.findByRole("button", { name: "Approved" })).toBeDisabled();
    rerender(<ProjectSetup {...props} agents={[]} />);
    expect(screen.getByRole("button", { name: "Approved" })).toBeDisabled();
    rerender(<ProjectSetup {...props} agents={[RESEARCH]} />);
    expect(screen.getByRole("button", APPROVE)).toBeEnabled();
  });

  describe("after an approval that failed", () => {
    const X = { brief: "Words X.", documents: [], set_at: "2026-12-23T08:00:00Z" };
    const NEXT = { brief: "Words X. And Y.", documents: [], set_at: "2026-12-24T08:00:00Z" };
    const AGAIN = /^We could not check which brief is saved now\. Approve again/;

    // Approve X, change it to Y, have that approval fail, then go back to X.
    async function failThenUndo(fails: Record<string, [number, unknown]>) {
      const routes: Record<string, [number, unknown]> = { [`GET ${SETUP}`]: [200, { ...OPEN, approved: X }], [`PUT ${SETUP}`]: [200, { ...OPEN, approved: X }] };
      serve(routes);
      show({ agents: [] });
      const brief = await screen.findByRole("textbox", { name: "Project brief" });
      await userEvent.click(screen.getByRole("button", APPROVE));
      await screen.findByRole("button", { name: "Approved" });
      Object.assign(routes, fails);
      await userEvent.type(brief, " And Y.");
      await userEvent.click(screen.getByRole("button", APPROVE));
      await screen.findByRole("alert");
      const help = document.getElementById(brief.getAttribute("aria-describedby") ?? "")?.textContent;
      fireEvent.change(brief, { target: { value: X.brief } });
      expect(screen.getByRole("button", APPROVE)).toBeEnabled();
      expect(screen.queryByText(/^Approved and saved\./)).not.toBeInTheDocument();
      return { help, routes, brief };
    }

    it("a part kept: the new brief is the one in use, and the old words can be approved again", async () => {
      const { help } = await failThenUndo({ [`PUT ${SETUP}`]: [409, { detail: "setup.part_done" }] });
      expect(help).toBe("The brief you approved. Every agent reads it first.");
      expect(screen.getByText(/^Not approved yet: the agents keep reading/)).toBeInTheDocument();
      expect(screen.queryByText(/Last approved/)).not.toBeInTheDocument();
    });

    it("no clear answer to the signed approval: the page does not guess, until one goes through", async () => {
      windowsHello();
      const { help, routes, brief } = await failThenUndo({ ...ASKS, [`PUT ${SETUP} signed`]: [503, { detail: "setup.store_unavailable" }] });
      expect(help).toMatch(AGAIN);
      expect(screen.getByText(AGAIN)).toBeInTheDocument();
      routes[`PUT ${SETUP} signed`] = [200, { ...OPEN, approved: NEXT }];
      await userEvent.click(screen.getByRole("button", APPROVE));
      expect(await screen.findByText(/^Approved and saved\./)).toBeInTheDocument();
      expect(screen.queryByText(AGAIN)).not.toBeInTheDocument();
      await userEvent.type(brief, "!");
      expect(screen.getByText(/^Last approved 24 Dec 2026, 12:00\. One approval/)).toBeInTheDocument();
    });

    it("the database did not answer before Windows Hello was asked: nothing can have been kept", async () => {
      const { help } = await failThenUndo({ [`PUT ${SETUP}`]: [503, { detail: "setup.store_unavailable" }] });
      expect(help).toMatch(/^Not approved yet: the agents keep reading/);
      expect(screen.getByText("The brief you approved. Every agent reads it first.")).toBeInTheDocument();
    });

    it("a new project whose first call was dropped still shows the scout's draft as not approved", async () => {
      const answer = serve({ [`GET ${SETUP}`]: [200, OPEN] });
      show();
      const button = await screen.findByRole("button", APPROVE);
      answer.mockImplementation(() => Promise.reject(new TypeError("Failed to fetch")));
      await userEvent.click(button);
      expect(await screen.findByRole("alert")).toBeInTheDocument();
      expect(screen.getByText(/^Drafted by the scout\./)).toBeInTheDocument();
      expect(screen.queryByText(AGAIN)).not.toBeInTheDocument();
      expect(screen.getByRole("button", APPROVE)).toBeEnabled();
    });

    it("refused: nothing was kept, so the brief from before is still the one in use", async () => {
      const { help } = await failThenUndo({ [`PUT ${SETUP}`]: [409, { detail: "setup.passkey_failed" }] });
      expect(help).toMatch(/^Not approved yet: the agents keep reading/);
      expect(screen.getByText("The brief you approved. Every agent reads it first.")).toBeInTheDocument();
      expect(screen.getByText(/^Last approved 23 Dec 2026, 12:00\./)).toBeInTheDocument();
    });
  });

  it("says that an unticked Board box does not switch the Board off, and where to do that", async () => {
    serve({ [`GET ${SETUP}`]: [200, OPEN], [`PUT ${SETUP}`]: [200, OPEN] });
    show({ agents: [] });
    const board = await screen.findByRole("checkbox", { name: /The Board checks the agents' work/ });
    const note = /^Unticked, this leaves the Board as it is\. To switch it off, go to Customize, then Settings, then Board approvals\.$/;
    expect(screen.queryByText(note)).not.toBeInTheDocument();
    await userEvent.click(board);
    expect(screen.getByText(note)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", APPROVE));
    expect(await screen.findByText(/^Approved and saved\./)).toBeInTheDocument();
    expect(screen.getByText(note)).toBeInTheDocument();
  });

  it("follows a cap changed elsewhere on the page, but never over one the person typed", async () => {
    serve({ [`GET ${SETUP}`]: [200, OPEN], [`PUT ${SETUP}`]: [200, OPEN] });
    const props = { slug: "sage", name: "Sage", brief: "Meals.", documents: [], agents: [], busy: false, onApproved: vi.fn() };
    const { rerender } = render(<ProjectSetup {...props} capMinor={null} />);
    const cap = await screen.findByLabelText("Most it may spend a month (USD)");
    await userEvent.clear(cap);
    await userEvent.type(cap, "20.00");
    await userEvent.click(screen.getByRole("button", APPROVE));
    expect(await screen.findByRole("button", { name: "Approved" })).toBeDisabled();
    rerender(<ProjectSetup {...props} capMinor={2000} />); // the approval's own cap, read back
    expect(cap).toHaveValue("20.00");
    expect(screen.getByRole("button", { name: "Approved" })).toBeDisabled();
    rerender(<ProjectSetup {...props} capMinor={5000} />);
    expect(cap).toHaveValue("50");
    expect(screen.getByRole("button", APPROVE)).toBeEnabled();
    await userEvent.type(cap, "5");
    rerender(<ProjectSetup {...props} capMinor={3000} />);
    expect(cap).toHaveValue("505");
  });

  it.each([
    ["the box followed it", ""],
    ["another number stood in the box", "30"],
  ])("a cap changed elsewhere needs a new approval, also when the approved one is typed back: %s", async (_, other) => {
    serve({ [`GET ${SETUP}`]: [200, OPEN], [`PUT ${SETUP}`]: [200, OPEN] });
    const props = { slug: "sage", name: "Sage", brief: "Meals.", documents: [], agents: [], busy: false, onApproved: vi.fn() };
    const { rerender } = render(<ProjectSetup {...props} capMinor={null} />);
    const cap = await screen.findByLabelText("Most it may spend a month (USD)");
    fireEvent.change(cap, { target: { value: "20" } });
    await userEvent.click(screen.getByRole("button", APPROVE));
    await screen.findByRole("button", { name: "Approved" });
    rerender(<ProjectSetup {...props} capMinor={2000} />);
    expect(screen.getByRole("button", { name: "Approved" })).toBeDisabled();
    if (other !== "") fireEvent.change(cap, { target: { value: other } });
    rerender(<ProjectSetup {...props} capMinor={5000} />);
    expect(cap).toHaveValue(other === "" ? "50" : other);
    fireEvent.change(cap, { target: { value: "20" } });
    expect(screen.getByRole("button", APPROVE)).toBeEnabled();
    expect(screen.queryByText(/^Approved and saved\./)).not.toBeInTheDocument();
  });

  it("says what is missing before it can be approved", async () => {
    serve({ [`GET ${SETUP}`]: [200, OPEN] });
    show();
    const cap = await screen.findByLabelText("Most it may spend a month (USD)");
    await userEvent.clear(cap);
    await userEvent.type(cap, "lots");
    expect(screen.getByText("Type a monthly cap in dollars, like 20 or 12.50.")).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("What should Research do each time?"));
    expect(screen.getByText("Research needs a time, a day and a task.")).toBeInTheDocument();
    await userEvent.clear(screen.getByRole("textbox", { name: "Project brief" }));
    expect(screen.getByText("Write what the project is, in a few sentences.")).toBeInTheDocument();
    expect(screen.getByRole("button", APPROVE)).toBeDisabled();
  });

  it("the Board is off without a Claude key, and only the owner's to switch on", async () => {
    serve({ [`GET ${SETUP}`]: [200, { ...OPEN, claude_key: false }] });
    show();
    const board = await screen.findByRole("checkbox", { name: /The Board checks the agents' work/ });
    expect(board).not.toBeChecked();
    expect(board).toBeDisabled();
    expect(screen.getByText(/It needs a Claude key/)).toBeInTheDocument();
    cleanup();
    serve({ [`GET ${SETUP}`]: [200, { ...OPEN, may_board: false }] });
    show();
    expect(await screen.findByText("Only the owner can switch the Board on.")).toBeInTheDocument();
  });

  it("someone who may not approve is told who can", async () => {
    serve({ [`GET ${SETUP}`]: [200, { ...OPEN, may_approve: false }] });
    show();
    expect(await screen.findByText("Only an owner or admin can approve a project's setup.")).toBeInTheDocument();
    expect(screen.queryByRole("button", APPROVE)).not.toBeInTheDocument();
  });

  it("a refusal says why and keeps what was typed", async () => {
    serve({ [`GET ${SETUP}`]: [200, OPEN], [`PUT ${SETUP}`]: [409, { detail: "setup.part_done" }] });
    const onApproved = show();
    await userEvent.click(await screen.findByRole("button", APPROVE));
    expect(await screen.findByText(/Only part of the setup was saved/)).toBeInTheDocument();
    expect(onApproved).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox", { name: "Project brief" })).toHaveValue("Sage helps people plan meals.");
  });

  it("says when the setup cannot be read or kept here", async () => {
    serve({});
    show();
    expect(await screen.findByText("Could not load the setup.")).toBeInTheDocument();
    cleanup();
    serve({ [`GET ${SETUP}`]: [200, { ...OPEN, connected: false }] });
    show();
    expect(await screen.findByText(/Setting a project up needs the database/)).toBeInTheDocument();
  });

  it("shows the draft as plain text, never as markup", async () => {
    serve({ [`GET ${SETUP}`]: [200, OPEN] });
    show({ brief: '<img src=x onerror="alert(1)">' });
    expect(await screen.findByRole("textbox", { name: "Project brief" })).toHaveValue('<img src=x onerror="alert(1)">');
    expect(document.querySelector("img")).toBeNull();
  });
});

describe("the services a project uses", () => {
  const service = (connector: string, display_name: string, status: string) => ({
    connector,
    display_name,
    status,
    connected_at: null,
    rotated_at: null,
    status_at: null,
    last_read_at: null,
    last_read_code: null,
    last_probe_at: null,
    last_probe_codes: [],
    key_expires_at: null,
    settings: {},
    write_proof: "probe",
  });
  const provider = (id: string, name: string) => ({ id, name, category: "sign_in", evidence: ["package.json"] });

  it("offers Connect for each one found that is not connected yet", async () => {
    serve({
      "GET /api/workspaces/sage/profile": [
        200,
        {
          state: "ready", repo: "acme/sage", branch: "main", languages: [], changed_at: null, checked_at: null,
          reason: null, providers: [provider("stripe", "Stripe"), provider("github", "GitHub")],
        },
      ],
      "GET /api/connections": [
        200,
        {
          available: true,
          projects: [
            {
              slug: "sage",
              name: "Sage",
              services: [service("stripe", "Stripe", "not_connected"), service("github", "GitHub", "live"), service("paddle", "Paddle", "not_connected")],
            },
          ],
        },
      ],
    });
    const onConnect = vi.fn();
    render(<ServicesFound slug="sage" onConnect={onConnect} />);
    await userEvent.click(await screen.findByRole("button", { name: "Connect Stripe" }));
    expect(onConnect).toHaveBeenCalledWith("stripe");
    expect(screen.getByText("Connected")).toBeInTheDocument();
    expect(screen.queryByText("Paddle")).not.toBeInTheDocument();
  });
});

describe("where the draft's sentences come from", () => {
  const claim = (text: string, check = "") => ({ part: "does" as const, text, file: "README.md", quote: `words on ${text}`, check });

  it("shows the ones to check at once, with why and the quote, and the rest behind one click", async () => {
    serve({ [`GET ${SETUP}`]: [200, OPEN] });
    show({ claims: [claim("Plans meals"), claim("Holds 40 recipes", "no text of the project holds 40")] });
    const doubtful = within(await screen.findByRole("list", { name: "Sentences to check" }));
    expect(doubtful.getAllByRole("listitem")).toHaveLength(1);
    expect(doubtful.getByText("What it does: Holds 40 recipes")).toBeVisible();
    expect(doubtful.getByText("Check this: no text of the project holds 40")).toBeVisible();
    expect(doubtful.getByText(/words on Holds 40 recipes/)).toHaveTextContent("(README.md)");
    expect(screen.getByText("What it does: Plans meals")).not.toBeVisible();
    await userEvent.click(screen.getByText("Where the other sentences come from (1)"));
    expect(screen.getByText("What it does: Plans meals")).toBeVisible();
  });

  it("shows nothing for advice saved before claims had sources", async () => {
    serve({ [`GET ${SETUP}`]: [200, OPEN] });
    show();
    await screen.findByLabelText("Project brief");
    expect(screen.queryByText(/Where the other sentences/)).toBeNull();
    expect(screen.queryByText(/Check these/)).toBeNull();
  });
});

describe("what may not work yet", () => {
  const claim = { part: "unclear" as const, text: "Answers calls", file: "page.tsx", quote: "answers your calls", check: 'may be planned: page.tsx says "[planned] Phone desk"' };

  it("stands apart from the brief, can be settled there, and is sent as its own lists", async () => {
    const fetch = serve({ [`GET ${SETUP}`]: [200, OPEN], [`PUT ${SETUP}`]: [200, OPEN] });
    show({ agents: [], planned: ["Phone desk", "Maps"], unclear: ["Answers calls"], claims: [claim] });
    expect(await screen.findByLabelText("Coming, not available yet")).toHaveValue("Phone desk\nMaps");
    const doubtful = screen.getByLabelText("Not clear if it works yet");
    expect(doubtful).toHaveValue("Answers calls");
    expect(screen.getByText("Not clear if it works yet: Answers calls")).toBeVisible();
    expect(screen.getByText(/says "\[planned\] Phone desk"/)).toBeVisible();
    await userEvent.type(doubtful, "\n\n  Sends texts ");
    await userEvent.click(screen.getByRole("button", APPROVE));
    await waitFor(() => {
      expect(sent(fetch)).toMatchObject({ setup: { planned: ["Phone desk", "Maps"], unclear: ["Answers calls", "Sends texts"] } });
    });
  });

  it("keeps the approved lists, and says that the notes belong to the newer draft", async () => {
    const approved = { brief: "Old words.", documents: [], planned: ["Maps"], set_at: "2026-12-18T09:00:00Z" };
    serve({ [`GET ${SETUP}`]: [200, { ...OPEN, approved }] });
    show({ planned: ["Phone desk"], unclear: ["Answers calls"], claims: [claim] });
    expect(await screen.findByLabelText("Coming, not available yet")).toHaveValue("Maps");
    expect(screen.getByLabelText("Not clear if it works yet")).toHaveValue("");
    expect(screen.getByText(/These notes belong to the scout's draft/)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Use the scout's new draft" }));
    expect(screen.getByLabelText("Coming, not available yet")).toHaveValue("Phone desk");
    expect(screen.getByLabelText("Not clear if it works yet")).toHaveValue("Answers calls");
    expect(screen.queryByText(/These notes belong to/)).toBeNull();
  });

  it("does not say that the brief differs when only a list does", async () => {
    const approved = { brief: "Same words.", documents: [], planned: [], unclear: [], set_at: "2026-12-18T09:00:00Z" };
    serve({ [`GET ${SETUP}`]: [200, { ...OPEN, approved }] });
    show({ brief: "Same words.", unclear: ["Answers calls"], claims: [claim] });
    expect(await screen.findByText(/What is shown above, the brief or its lists, is not exactly the same\./)).toBeVisible();
    expect(screen.queryByText(/brief shown above/)).toBeNull();
  });
});
