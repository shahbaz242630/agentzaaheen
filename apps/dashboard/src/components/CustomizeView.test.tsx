import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import type { RegistryPage } from "../api";
import sample from "../contract/sample.json";
import { CustomizeView } from "./CustomizeView";

const page = sample.registry as RegistryPage;
const names: Record<string, string> = { zaaheen: "Zaaheen", eva: "Eva" };
const projectName = (id: string) => names[id] ?? id;

function view(shown: RegistryPage) {
  return <CustomizeView page={shown} projectName={projectName} onChange={vi.fn()} />;
}

function withUses(uses: RegistryPage["connectors"][number]["uses"], id = "github"): RegistryPage {
  return { ...page, connectors: page.connectors.map((c) => (c.id === id ? { ...c, uses } : c)) };
}

// No project is tied to a payment service in the code: a project uses Paddle once it connected it.
const paddleConnected = withUses([{ project_id: "zaaheen", status: "needs_key" }], "paddle");

function serve(registry: Response | null) {
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string) => {
      if (path === "/api/registry" && registry) return Promise.resolve(registry);
      const answers: Record<string, unknown> = {
        "/api/workspaces": sample.projects,
        "/api/models": sample.models,
        "/api/registry": paddleConnected,
        "/api/roles": [],
      };
      if (path.endsWith("/agents")) {
        const none = { enabled: false, cap_minor: null, spent_minor: 0, agents: [], switches: false };
        return Promise.resolve(new Response(JSON.stringify(none), { status: 200 }));
      }
      const id = decodeURIComponent(path.replace("/api/workspaces/", ""));
      const body = answers[path] ?? (sample.details as Record<string, unknown>)[id];
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    }),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the Customize page", () => {
  it("opens from the left column, shows read-only connectors, and goes back to a project", async () => {
    serve(null);
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Customize" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Customize" })).toBeInTheDocument();
    // A card per connector: its name and how many projects use it.
    const cards = screen.getByRole("list", { name: "Connectors" });
    const paddle = within(cards).getByRole("button", { name: "Paddle" });
    expect(paddle.closest("li")).toHaveTextContent("Used by 1 project");
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
    // Its page: what it reads, who uses it, the developer detail folded away.
    await userEvent.click(paddle);
    expect(screen.getByRole("heading", { level: 2, name: "Paddle" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "All connectors" })).toHaveFocus();
    expect(screen.getByRole("region", { name: "What it reads" })).toHaveTextContent("Read-only");
    expect(screen.getByRole("region", { name: "Projects that use it" })).toHaveTextContent("ZaaheenNeeds a key");
    expect(screen.getByText("Key fields: api_key")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "All connectors" }));
    expect(screen.getByRole("list", { name: "Connectors" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Eva/ }));
    expect(await screen.findByRole("heading", { level: 1, name: "Eva" })).toBeInTheDocument();
  });

  it("says so when the registry cannot be loaded, and tries again next time", async () => {
    serve(new Response("{}", { status: 500 }));
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Customize" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the connectors and skills");
    serve(null);
    await userEvent.click(screen.getByRole("button", { name: /Zaaheen/ }));
    await userEvent.click(screen.getByRole("button", { name: "Customize" }));
    expect(await screen.findByRole("button", { name: "Paddle" })).toBeInTheDocument();
  });

  it("says which projects are live, failed or need a key", async () => {
    const uses = [
      { project_id: "zaaheen", status: "live" as const },
      { project_id: "eva", status: "failed" as const },
    ];
    render(view(withUses(uses)));
    const github = screen.getByRole("button", { name: "GitHub" });
    expect(github.closest("li")).toHaveTextContent("Used by 2 projects");
    await userEvent.click(github);
    const list = screen.getByRole("region", { name: "Projects that use it" });
    expect(list).toHaveTextContent("ZaaheenLive");
    expect(list).toHaveTextContent("EvaProblem: read failed");
  });

  it("shows skills as cards with plain names, and what they need and when they run on their own page", async () => {
    const manual = {
      description: "Count new sign-ups.",
      fingerprint: "c".repeat(64),
      id: "check-sign-ups",
      title: null,
      invocation: "manual" as const,
      requires: ["clerk"],
      missing: ["clerk"],
      state: "on" as const,
    };
    const titled = { ...manual, id: "sum-orders", title: "Add up the orders", requires: [], missing: [] };
    render(view({ ...page, skills: [...page.skills, manual, titled] }));
    await userEvent.click(screen.getByRole("tab", { name: /Skills/ }));
    const cards = screen.getByRole("list", { name: "Skills" });
    expect(within(cards).getByRole("button", { name: "Triage a failing build" })).toBeInTheDocument(); // its own title
    expect(within(cards).getByRole("button", { name: "Check sign ups" })).toBeInTheDocument(); // made from the id
    expect(within(cards).getByRole("button", { name: "Add up the orders" })).toBeInTheDocument();
    expect(cards).toHaveTextContent("Check sign upsOn · needs a connector");
    expect(cards).toHaveTextContent("Add up the ordersOn");
    expect(cards).not.toHaveTextContent("Count new sign-ups."); // long words wait on its page

    await userEvent.click(within(cards).getByRole("button", { name: "Triage a failing build" }));
    const triage = screen.getByRole("article", { name: "Triage a failing build" });
    expect(triage).toHaveTextContent("Used when a task needs it");
    expect(triage).toHaveTextContent("Uses the GitHub connector.");
    expect(within(triage).getByText(/^Fingerprint:/)).not.toBeVisible(); // developer detail stays folded
    await userEvent.click(screen.getByRole("button", { name: "All skills" }));

    await userEvent.click(screen.getByRole("button", { name: "Check sign ups" }));
    const signups = screen.getByRole("article", { name: "Check sign ups" });
    expect(signups).toHaveTextContent("Only when you ask for it");
    expect(signups).toHaveTextContent("Needs the Clerk connector. Add it on the Connectors tab.");
    await userEvent.click(screen.getByRole("button", { name: "All skills" }));

    await userEvent.click(screen.getByRole("button", { name: "Add up the orders" }));
    expect(screen.getByRole("article", { name: "Add up the orders" })).toHaveTextContent("No connector: it works on its own.");
  });

  it("finds a skill by its plain title", async () => {
    render(view(page));
    await userEvent.click(screen.getByRole("tab", { name: /Skills/ }));
    await userEvent.type(screen.getByRole("searchbox", { name: "Search" }), "service targets");
    const cards = screen.getByRole("list", { name: "Skills" });
    expect(within(cards).getAllByRole("listitem")).toHaveLength(1);
    expect(cards).toHaveTextContent("Check service targets (SLOs)");
  });

  it("searches within the open tab", async () => {
    render(view(page));
    const search = screen.getByRole("searchbox", { name: "Search" });
    await userEvent.type(search, "revenue");
    expect(screen.getByRole("button", { name: "Paddle" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "GitHub" })).not.toBeInTheDocument();
    await userEvent.clear(search);
    await userEvent.type(search, "nothing like this");
    expect(screen.getByText('Nothing matches "nothing like this".')).toBeInTheDocument();
  });

  it("shows plugin bundles as counts only, and an empty state without any", async () => {
    const plugin = {
      id: "kit",
      description: "",
      version: "1.0.0",
      layout: "claude" as const,
      skills: 1,
      connectors: 2,
      commands: 0,
      agents: 0,
      hooks: true,
      fingerprint: "b".repeat(64),
      state: "view_only" as const,
    };
    const { rerender } = render(view(page));
    await userEvent.click(screen.getByRole("tab", { name: /Plugins/ }));
    await userEvent.click(screen.getByRole("button", { name: "Discover" }));
    expect(screen.getByText(/No plugins found/)).toBeInTheDocument();
    rerender(view({ ...page, plugins: [plugin] }));
    const cards = screen.getByRole("list", { name: "Plugins" });
    expect(cards).toHaveTextContent("kitView only");
    expect(within(cards).getAllByRole("button")).toHaveLength(1); // only the card's own name: no switch
    await userEvent.click(within(cards).getByRole("button", { name: "kit" }));
    const card = screen.getByRole("article", { name: "kit" });
    expect(card).toHaveTextContent("Claude format");
    expect(card).toHaveTextContent("No description.");
    expect(card).toHaveTextContent("1 skill · 2 connectors · 0 commands · 0 agents · hooks");
    expect(card).toHaveTextContent("Nothing in a plugin runs until you approve it.");
  });

  it("lists what could not be loaded, on its own tab", async () => {
    const problems = [{ kind: "skill" as const, path: "skills/broken", message: "the name is wrong" }];
    render(view({ ...page, problems }));
    expect(screen.queryByText(/could not be loaded/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: /Skills/ }));
    expect(screen.getByText("1 item could not be loaded")).toBeInTheDocument();
    expect(screen.getByText("skills/broken")).toBeInTheDocument();
  });

  it("keeps Discover honest: only what is not on, and empty when everything is", async () => {
    render(view(page));
    await userEvent.click(screen.getByRole("button", { name: "Discover" }));
    expect(screen.getByText("Every connector Agent Zaaheen has is on.")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Connectors" })).not.toBeInTheDocument();
  });

  it("without a database shows no switches and says how to get them", () => {
    render(view(page));
    expect(screen.getByText(/start the dashboard with --switches/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Switch off/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/Heads up/)).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: /^Keys/ })).not.toBeInTheDocument(); // keys need the database
  });

  it("opened from the drafts page's link, starts on Settings with the Customer names panel (G24)", async () => {
    serve(null);
    render(<CustomizeView page={page} projectName={projectName} onChange={vi.fn()} focusNames />);
    expect(screen.getByRole("tab", { name: "Settings" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("button", { name: "Privacy" })).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByRole("heading", { name: "Customer names" })).toBeInTheDocument();
  });
});
