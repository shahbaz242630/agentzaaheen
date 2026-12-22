import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Briefing, DailySummary, TimelineChange } from "../api";
import { ChangeList, DayPicker, localTime, nearestDays, shiftDay } from "./DayPicker";
import { LastDay } from "./HomeSections";
import { BriefingsPanel, DailySummaryPanel, TodayChanges } from "./Summaries";

const NOW = "2026-10-25T01:00:00Z";
const DAYS = { connected: true, today: "2026-10-25", days: ["2026-10-25", "2026-10-24", "2026-10-21"] };
const SUMMARY: DailySummary = {
  version: 1,
  workspace: "sage",
  name: "Sage",
  day: "2026-10-21",
  made_at: "2026-10-21T01:00:00Z",
  window_start: "2026-10-20T01:00:00Z",
  health: "ok",
  unread: [],
  sources: [],
  sample_left_out: [],
  changes: [],
  compared_with: null,
  alerts: null,
  agents: null,
  scout: null,
  board: null,
  inbox: null,
};
const CHANGE: TimelineChange = {
  at: "2026-10-25T02:10:00Z",
  kind: "site.down",
  from_state: "up",
  to_state: "down",
  line: "Sage is down: api down (did not answer); 1 of 2 addresses down.",
};
const HEALTH_CHANGE: TimelineChange = {
  at: "2026-10-25T02:15:00Z",
  kind: "health.changed",
  from_state: "ok",
  to_state: "alert",
  line: "Health went from All good to Urgent.",
};
const BRIEFING: Briefing = {
  day: "2026-10-21",
  made_at: "2026-10-21T03:00:00Z",
  title: "Agent Zaaheen briefing",
  message: "1 project; all good.",
  state: "sent",
  sent_at: "2026-10-21T03:00:02Z",
  reason: null,
};

function serve(answers: Record<string, unknown>) {
  const asked: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string) => {
      asked.push(path);
      const found = answers[path];
      if (found instanceof Response) return Promise.resolve(found);
      return Promise.resolve(new Response(JSON.stringify(found), { status: found === undefined ? 404 : 200 }));
    }),
  );
  return asked;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the date helpers", () => {
  it("moves a day across months and years, and finds the nearest days with data", () => {
    expect(shiftDay("2026-03-01", -1)).toBe("2026-02-28");
    expect(shiftDay("2026-12-31", 1)).toBe("2027-01-01");
    expect(nearestDays(DAYS.days, "2026-10-23")).toEqual({ before: "2026-10-21", after: "2026-10-24" });
    expect(nearestDays(DAYS.days, "2026-10-26")).toEqual({ before: "2026-10-25", after: null });
    expect(nearestDays([], "2026-10-26")).toEqual({ before: null, after: null });
  });

  it("shows a time in the viewer's own time zone", () => {
    const expected = new Date(NOW).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    expect(localTime(NOW)).toBe(expected);
  });
});

describe("the date picker", () => {
  it("goes a day back or forward, never past the first day with data or today", async () => {
    const onPick = vi.fn();
    render(<DayPicker label="Summary day" value="2026-10-24" days={DAYS} onPick={onPick} />);
    const field = screen.getByLabelText("Summary day");
    expect(field).toHaveAttribute("min", "2026-10-21");
    expect(field).toHaveAttribute("max", "2026-10-25");
    await userEvent.click(screen.getByRole("button", { name: "Previous day" }));
    await userEvent.click(screen.getByRole("button", { name: "Next day" }));
    expect(onPick.mock.calls).toEqual([["2026-10-23"], ["2026-10-25"]]);
    fireEvent.change(field, { target: { value: "2026-10-22" } });
    expect(onPick).toHaveBeenLastCalledWith("2026-10-22");
    cleanup();
    render(<DayPicker label="Summary day" value="2026-10-25" days={DAYS} onPick={onPick} />);
    expect(screen.getByRole("button", { name: "Next day" })).toBeDisabled();
    cleanup();
    render(<DayPicker label="Summary day" value="2026-10-21" days={DAYS} onPick={onPick} />);
    expect(screen.getByRole("button", { name: "Previous day" })).toBeDisabled();
  });

  it("without the days known, it stays on the day shown", () => {
    render(<DayPicker label="Summary day" value="2026-10-24" days={null} onPick={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Previous day" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next day" })).toBeDisabled();
  });

  it("lists changes at the viewer's time with a dot for each kind, or says there were none", () => {
    render(<ChangeList changes={[CHANGE, HEALTH_CHANGE, { ...HEALTH_CHANGE, to_state: "odd" }]} empty="None." />);
    expect(screen.getByText(CHANGE.line)).toBeInTheDocument();
    const times = screen.getAllByText(localTime(CHANGE.at));
    expect(times.length).toBeGreaterThan(0);
    for (const time of times) expect(time).toHaveClass("whitespace-nowrap"); // "12:00 AM" stays on one line
    cleanup();
    render(<ChangeList changes={[]} empty="Nothing has changed today." />);
    expect(screen.getByText("Nothing has changed today.")).toBeInTheDocument();
  });
});

describe("a workspace's daily summary by day", () => {
  const base = {
    "/api/workspaces/sage/summaries": {
      connected: true,
      days: [{ day: "2026-10-25", made_at: NOW, line: "All fine today.", summary: { ...SUMMARY, day: "2026-10-25" } }],
    },
    "/api/workspaces/sage/summaries/days": DAYS,
    "/api/workspaces/sage/activity?day=2026-10-25": { connected: true, day: "2026-10-25", changes: [CHANGE] },
    "/api/workspaces/sage/summaries/day/2026-10-23": { connected: true, day: "2026-10-23", summary: null },
    "/api/workspaces/sage/activity?day=2026-10-23": { connected: true, day: "2026-10-23", changes: [] },
    "/api/workspaces/sage/summaries/day/2026-10-21": {
      connected: true,
      day: "2026-10-21",
      summary: { day: "2026-10-21", made_at: SUMMARY.made_at, line: "A quiet day.", summary: SUMMARY },
    },
    "/api/workspaces/sage/activity?day=2026-10-21": { connected: true, day: "2026-10-21", changes: [] },
  };

  it("shows the newest with its changes, a gap as a gap, and jumps to the nearest day with one", async () => {
    serve(base);
    render(<DailySummaryPanel slug="sage" />);
    const panel = await screen.findByRole("region", { name: "Daily summary" });
    expect(await within(panel).findByText("All fine today.")).toBeInTheDocument();
    expect(await within(panel).findByText(CHANGE.line)).toBeInTheDocument();
    expect(within(panel).getByText(/made at .* your time/)).toBeInTheDocument();
    fireEvent.change(await within(panel).findByLabelText("Summary day"), { target: { value: "2026-10-23" } });
    expect(await within(panel).findByText(/No summary was made that day\./)).toBeInTheDocument();
    expect(await within(panel).findByText("No changes recorded that day.")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Wed 21 Oct" }));
    expect(await within(panel).findByText("A quiet day.")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Back to the newest" }));
    expect(await within(panel).findByText("All fine today.")).toBeInTheDocument();
  });

  it("says when a chosen day or its changes could not be loaded", async () => {
    serve({
      ...base,
      "/api/workspaces/sage/summaries/day/2026-10-24": new Response("{}", { status: 503 }),
      "/api/workspaces/sage/activity?day=2026-10-24": new Response("{}", { status: 503 }),
    });
    render(<DailySummaryPanel slug="sage" />);
    await userEvent.click(await screen.findByRole("button", { name: "Previous day" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That day's summary could not be loaded.");
    expect(await screen.findByText("That day's changes could not be loaded.")).toBeInTheDocument();
  });

  it("shows a chosen day whose saved summary no longer reads as unreadable", async () => {
    serve({
      ...base,
      "/api/workspaces/sage/summaries/day/2026-10-21": {
        connected: true,
        day: "2026-10-21",
        summary: { day: "2026-10-21", made_at: SUMMARY.made_at, line: null, summary: null },
      },
    });
    render(<DailySummaryPanel slug="sage" />);
    fireEvent.change(await screen.findByLabelText("Summary day"), { target: { value: "2026-10-21" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be read, so nothing from it is shown");
  });
});

describe("today's changes on a project's Overview", () => {
  it("lists today's changes, says when nothing changed, and hides without a database", async () => {
    serve({ "/api/workspaces/sage/activity": { connected: true, day: "2026-10-25", changes: [CHANGE, HEALTH_CHANGE] } });
    render(<TodayChanges slug="sage" />);
    const panel = await screen.findByRole("region", { name: "Today's changes" });
    expect(within(panel).getByText("Health went from All good to Urgent.")).toBeInTheDocument();
    cleanup();
    serve({ "/api/workspaces/sage/activity": { connected: true, day: null, changes: [] } });
    render(<TodayChanges slug="sage" />);
    expect(await screen.findByText("Nothing has changed today.")).toBeInTheDocument();
    cleanup();
    serve({ "/api/workspaces/sage/activity": { connected: false, day: null, changes: [] } });
    const { container } = render(<TodayChanges slug="sage" />);
    await vi.waitFor(() => {
      expect(container).toBeEmptyDOMElement();
    });
    cleanup();
    serve({ "/api/workspaces/sage/activity": new Response("{}", { status: 503 }) });
    render(<TodayChanges slug="sage" />);
    expect(await screen.findByText("Today's changes could not be loaded.")).toBeInTheDocument();
  });
});

describe("the briefings by day", () => {
  it("keeps the last 7 days by default and shows one chosen day, or that none was made", async () => {
    serve({
      "/api/briefings": { connected: true, briefings: [{ ...BRIEFING, day: "2026-10-25", message: "Today's words." }] },
      "/api/briefings/days": DAYS,
      "/api/briefings/day/2026-10-24": { connected: true, day: "2026-10-24", briefing: null },
      "/api/briefings/day/2026-10-21": { connected: true, day: "2026-10-21", briefing: BRIEFING },
      "/api/briefings/day/2026-10-22": new Response("{}", { status: 503 }),
    });
    render(<BriefingsPanel onMade={vi.fn()} />);
    const panel = await screen.findByRole("region", { name: "Morning briefings" });
    expect(await within(panel).findByText("Today's words.")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Previous day" }));
    expect(await within(panel).findByText(/No briefing was made that day\./)).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Wed 21 Oct" }));
    expect(await within(panel).findByText("1 project; all good.")).toBeInTheDocument();
    fireEvent.change(within(panel).getByLabelText("Briefing day"), { target: { value: "2026-10-22" } });
    expect(await within(panel).findByRole("alert")).toHaveTextContent("That day's briefing could not be loaded.");
    await userEvent.click(within(panel).getByRole("button", { name: "Back to the last 7 days" }));
    expect(await within(panel).findByText("Today's words.")).toBeInTheDocument();
  });
});

describe("Home's daily summary by day", () => {
  const sage = { id: "sage", name: "Sage", summary: "", health: "ok" as const, escalations: 0, sample: false, live: true };
  const leaf = { ...sage, id: "leaf", name: "Leaf" };
  const newest = {
    connected: true,
    workspaces: { sage: { day: "2026-10-25", made_at: NOW, health: "ok" as const, line: "All fine today." } },
  };

  it("shows the newest lines, then a chosen day's, a gap per project, and that day's changes", async () => {
    serve({
      "/api/summaries/days": DAYS,
      "/api/activity?day=2026-10-25": { connected: true, day: "2026-10-25", workspaces: { sage: [CHANGE] } },
      "/api/summaries/day/2026-10-24": {
        connected: true,
        workspaces: { leaf: { day: "2026-10-24", made_at: NOW, health: "warn", line: "Leaf needs a look." } },
      },
      "/api/activity?day=2026-10-24": { connected: true, day: "2026-10-24", workspaces: {} },
      "/api/summaries/day/2026-10-23": new Response("{}", { status: 503 }),
      "/api/activity?day=2026-10-23": new Response("{}", { status: 503 }),
    });
    render(<LastDay workspaces={[sage, leaf]} summaries={newest} agents={{}} />);
    expect(await screen.findByText(/All fine today\./)).toBeInTheDocument();
    expect(await screen.findByText(CHANGE.line)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Changes on Sun 25 Oct" })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Previous day" }));
    expect(await screen.findByText(/Leaf needs a look\./)).toBeInTheDocument();
    expect(screen.getByText("No summary was made that day.")).toBeInTheDocument(); // Sage, that day
    expect(await screen.findByText("No changes recorded that day.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Previous day" }));
    expect(await screen.findAllByText("Daily summary: could not be read")).toHaveLength(2);
    expect(await screen.findByText("That day's changes could not be loaded.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Back to the newest" }));
    expect(await screen.findByText(/All fine today\./)).toBeInTheDocument();
  });

  it("shows no picker without a database", () => {
    serve({});
    render(<LastDay workspaces={[sage]} summaries={{ connected: false, workspaces: {} }} agents={{}} />);
    expect(screen.queryByLabelText("Summary day")).not.toBeInTheDocument();
  });
});
