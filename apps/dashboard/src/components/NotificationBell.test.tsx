import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Notification } from "../api";
import { SEEN_EVENT } from "./AgentTasks";
import { NotificationBell } from "./NotificationBell";

const done: Notification = {
  workspace: "eva",
  workspace_name: "Eva",
  agent_id: "11111111-2222-4333-8444-555555555555",
  agent_title: "Research",
  task_id: "22222222-2222-4333-8444-555555555555",
  task: "Find <b>status</b> pages.",
  state: "finished",
  finished_at: "2026-12-12T08:02:00Z",
};
const cut: Notification = {
  ...done,
  workspace: "shop",
  workspace_name: "Shop",
  agent_title: "Writer",
  task_id: "33333333-2222-4333-8444-555555555555",
  task: "Draft a post.",
  state: "failed",
};

function serve(pages: Notification[][]) {
  const queue = [...pages];
  const fetch = vi.fn((_path: string, init?: RequestInit) => {
    if (init?.method === "POST") return Promise.resolve(new Response(JSON.stringify({ marked: 1 }), { status: 200 }));
    const next = queue.length > 1 ? queue.shift() : queue[0];
    return Promise.resolve(new Response(JSON.stringify({ connected: true, items: next }), { status: 200 }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posts(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][])
    .filter(([, init]) => init?.method === "POST")
    .map(([path, init]) => ({ path, body: JSON.parse(init?.body as string) as unknown }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the bell", () => {
  it("counts finished tasks and lists them as '<agent> finished <task>', the words as plain text", async () => {
    serve([[done, cut]]);
    render(<NotificationBell onOpen={vi.fn()} />);
    const bell = await screen.findByRole("button", { name: "Notifications, 2 new" });
    await userEvent.click(bell);
    expect(screen.getByText("Research").closest("span")).toHaveTextContent("Research finished “Find <b>status</b> pages.”");
    expect(screen.getByText("Writer").closest("span")).toHaveTextContent("Writer could not finish “Draft a post.”");
    expect(screen.getByText(/^Shop ·/)).toBeInTheDocument();
  });

  it("opens the agent's page from a line, and that line leaves the bell", async () => {
    const fetch = serve([[done, cut]]);
    const onOpen = vi.fn();
    render(<NotificationBell onOpen={onOpen} />);
    await userEvent.click(await screen.findByRole("button", { name: "Notifications, 2 new" }));
    await userEvent.click(screen.getByText("Research"));
    expect(onOpen).toHaveBeenCalledWith("eva", done.agent_id);
    expect(screen.getByRole("button", { name: "Notifications, 1 new" })).toBeInTheDocument();
    await waitFor(() => {
      expect(posts(fetch)).toEqual([{ path: "/api/workspaces/eva/tasks/seen", body: { task_ids: [done.task_id] } }]);
    });
  });

  it("marks every one read, workspace by workspace", async () => {
    const fetch = serve([[done, cut], []]);
    render(<NotificationBell onOpen={vi.fn()} />);
    await userEvent.click(await screen.findByRole("button", { name: "Notifications, 2 new" }));
    await userEvent.click(screen.getByRole("button", { name: "Mark all as read" }));
    expect(await screen.findByRole("button", { name: "Notifications, none new" })).toBeInTheDocument();
    expect(posts(fetch)).toEqual([
      { path: "/api/workspaces/eva/tasks/seen", body: {} },
      { path: "/api/workspaces/shop/tasks/seen", body: {} },
    ]);
  });

  it("looks again when tasks were read on an agent's page, and says when there is nothing new", async () => {
    serve([[done], []]);
    render(<NotificationBell onOpen={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "Notifications, 1 new" })).toBeInTheDocument();
    window.dispatchEvent(new Event(SEEN_EVENT));
    const bell = await screen.findByRole("button", { name: "Notifications, none new" });
    await userEvent.click(bell);
    expect(screen.getByText(/Nothing new/)).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(bell).toHaveFocus();
  });
});
