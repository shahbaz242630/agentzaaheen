import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentOut, AgentSchedulesOut, Weekday } from "../api";
import { AgentScheduleSection, agentScheduleWords } from "./AgentScheduleSection";

const ID = "11111111-2222-4333-8444-555555555555";
const EVERY: Weekday[] = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const agent: AgentOut = {
  id: ID,
  role_id: "content-writer",
  title: "Content Writer",
  model: "local-gemma",
  enabled: true,
  cap_minor: 100,
  spent_minor: 0,
  newer_version: false,
  tools: [],
};
const none: AgentSchedulesOut = { connected: true, schedules: [], zone: "Asia/Dubai", may_change: true };
const post = { agent_id: ID, time: "20:00", days: EVERY, task: "Write today's post.", on: true };
const daily: AgentSchedulesOut = { ...none, schedules: [post] };

// A pretend server: each call answers the next reply, in order.
function serve(...replies: [status: number, body: unknown][]) {
  const fetch = vi.fn<(path: string, init?: RequestInit) => Promise<Response>>(() => {
    const [status, body] = replies.shift() ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return () => fetch.mock.calls.map(([path, init]) => [init?.method, path, JSON.parse(init?.body as string) as unknown]);
}

function windowsHello() {
  class FakeCredential {
    toJSON() {
      return { id: "signed" };
    }
  }
  vi.stubGlobal(
    "PublicKeyCredential",
    Object.assign(FakeCredential, {
      parseCreationOptionsFromJSON: (o: unknown) => o,
      parseRequestOptionsFromJSON: (o: unknown) => o,
    }),
  );
  vi.stubGlobal("navigator", { credentials: { get: () => Promise.resolve(new FakeCredential()) } });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
}

function show(schedules: AgentSchedulesOut | "failed", one: AgentOut = agent) {
  const onSaved = vi.fn();
  render(<AgentScheduleSection slug="eva" agent={one} schedules={schedules} onSaved={onSaved} />);
  return onSaved;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("when an agent starts by itself", () => {
  it("says it in plain words", () => {
    expect(agentScheduleWords(post)).toBe("Every day at 20:00");
    expect(agentScheduleWords({ time: "06:00", days: EVERY.slice(0, 5) })).toBe("Mon-Fri at 06:00");
  });

  it("sets a schedule: the task, every day at a time, signed with Windows Hello", async () => {
    windowsHello();
    const calls = serve([409, { detail: "agent_schedule.needs_passkey" }], [200, { options: {} }], [200, daily]);
    const onSaved = show(none);
    expect(screen.getByText("Not set: this agent works only when asked.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Set a schedule" }));
    const save = screen.getByRole("button", { name: "Save schedule with Windows Hello" });
    expect(save).toBeDisabled();
    await userEvent.type(screen.getByLabelText("What should Content Writer do each time?"), " Write today's post. ");
    expect(screen.getByLabelText("Time (Asia/Dubai)")).toHaveValue("20:00");
    await userEvent.click(save);
    await screen.findByRole("button", { name: "Set a schedule" }); // the form closed
    expect(onSaved).toHaveBeenCalledWith(daily);
    const path = `/api/workspaces/eva/agents/${ID}/schedule`;
    const schedule = { time: "20:00", days: EVERY, task: "Write today's post.", on: true };
    expect(calls()).toEqual([
      ["PUT", path, { schedule }],
      ["POST", `${path}/options`, { schedule }],
      ["PUT", path, { schedule, credential: { id: "signed" } }],
    ]);
  });

  it("shows the time and task, and turns it off with the same words", async () => {
    const off = { ...daily, schedules: [{ ...post, on: false }] };
    const calls = serve([200, off]);
    const onSaved = show(daily);
    expect(screen.getByText("Every day at 20:00 (Asia/Dubai)")).toBeInTheDocument();
    expect(screen.getByText("Write today's post.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Turn off" }));
    await vi.waitFor(() => {
      expect(onSaved).toHaveBeenCalledWith(off);
    });
    expect(calls()[0]?.[2]).toEqual({ schedule: { time: "20:00", days: EVERY, task: "Write today's post.", on: false } });
    cleanup();
    show(off);
    expect(screen.getByText("Off. It was: Every day at 20:00 (Asia/Dubai)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Turn on" })).toBeInTheDocument();
  });

  it("says why a change was refused and keeps the form open", async () => {
    serve([409, { detail: "agent_schedule.passkey_failed" }]);
    const onSaved = show(daily);
    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    await userEvent.click(screen.getByRole("button", { name: "Save schedule with Windows Hello" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Windows Hello did not confirm it");
    expect(screen.getByRole("form")).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("warns when the agent would not start, and offers nothing to a person who may not change it", () => {
    show({ ...daily, may_change: false }, { ...agent, enabled: false });
    expect(screen.getByText(/switched off, so it will not start/)).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    cleanup();
    show(daily, { ...agent, cap_minor: null });
    expect(screen.getByText(/no monthly cap, so it will not start/)).toBeInTheDocument();
  });

  it("is not shown without a database, and says when it could not be read", () => {
    show({ ...none, connected: false });
    expect(screen.queryByText("Schedule")).not.toBeInTheDocument();
    show("failed");
    expect(screen.getByText("Could not load the schedule.")).toBeInTheDocument();
  });
});
