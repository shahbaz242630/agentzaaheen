import { Bell, CircleCheck, CircleX } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import { api, type Notification } from "../api";
import { SEEN_EVENT } from "./AgentTasks";

// The bell in the top bar (Agents tab revamp, 12 Dec): every task an agent finished that has not been read
// yet, in every workspace this person may see, newest first: "<agent> finished <task>". Choosing one opens
// that agent's page, where its result is, and it leaves the bell. The task's words are the person's own;
// shown as plain text.

export const BELL_POLL_MS = 30_000;

const FOCUS = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand";

interface Props {
  // Opens one agent's page in its workspace.
  onOpen: (slug: string, agentId: string) => void;
  pollMs?: number;
}

export function NotificationBell({ onOpen, pollMs = BELL_POLL_MS }: Props) {
  const [items, setItems] = useState<Notification[]>([]);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const listId = useId();

  const load = useCallback(async () => {
    try {
      setItems((await api.notifications()).items);
    } catch {
      // Keep what was shown: a missed look is tried again at the next one.
    }
  }, []);

  useEffect(() => {
    let live = true;
    api.notifications().then(
      (found) => {
        if (live) setItems(found.items);
      },
      () => undefined, // looked at again at the next tick
    );
    const timer = window.setInterval(() => void load(), pollMs);
    const again = () => void load();
    window.addEventListener(SEEN_EVENT, again);
    return () => {
      live = false;
      window.clearInterval(timer);
      window.removeEventListener(SEEN_EVENT, again);
    };
  }, [load, pollMs]);

  // A click outside or Escape closes the list; Escape puts the focus back on the bell.
  useEffect(() => {
    if (!open) return;
    function onDown(event: MouseEvent) {
      if (box.current !== null && !box.current.contains(event.target as Node)) setOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
        trigger.current?.focus();
      }
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  async function choose(item: Notification) {
    setOpen(false);
    setItems((now) => now.filter((i) => i.task_id !== item.task_id));
    onOpen(item.workspace, item.agent_id);
    try {
      await api.tasksSeen(item.workspace, [item.task_id]);
    } catch {
      await load();
    }
  }

  async function allRead() {
    const workspaces = [...new Set(items.map((i) => i.workspace))];
    setItems([]);
    setOpen(false);
    await Promise.allSettled(workspaces.map((slug) => api.tasksSeen(slug)));
    await load();
  }

  const count = items.length;
  const label = count === 0 ? "Notifications, none new" : `Notifications, ${String(count)} new`;
  return (
    <div ref={box} className="relative">
      <button
        ref={trigger}
        type="button"
        aria-label={label}
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        onClick={() => {
          setOpen((was) => !was);
        }}
        className={`relative grid size-8 place-items-center rounded-md text-body hover:text-ink ${FOCUS}`}
      >
        <Bell className="size-[18px]" strokeWidth={1.7} aria-hidden="true" />
        {count > 0 && (
          <span
            aria-hidden="true"
            className="absolute -top-0.5 -right-0.5 grid h-4 min-w-4 place-items-center rounded-full bg-alert px-1 text-[10.5px] font-semibold text-on-brand tabular"
          >
            {count > 9 ? "9+" : count}
          </span>
        )}
      </button>
      {open && (
        <div
          id={listId}
          className="absolute right-0 z-20 mt-2 w-[min(22rem,calc(100vw-2rem))] rounded-lg border border-line bg-panel shadow-lg"
        >
          <div className="flex items-center justify-between gap-2 border-b border-line px-3.5 py-2.5">
            <span className="text-[13px] font-semibold text-ink">Finished tasks</span>
            {count > 0 && (
              <button type="button" onClick={() => void allRead()} className={`text-[12.5px] text-brand hover:underline ${FOCUS}`}>
                Mark all as read
              </button>
            )}
          </div>
          {count === 0 ? (
            <p className="px-3.5 py-3 text-[13px] text-muted">Nothing new. When an agent finishes a task, it shows here.</p>
          ) : (
            <ul className="max-h-[22rem] overflow-y-auto">
              {items.map((item) => (
                <li key={item.task_id} className="border-b border-line last:border-b-0">
                  <button
                    type="button"
                    onClick={() => void choose(item)}
                    className={`flex w-full gap-2.5 px-3.5 py-2.5 text-left hover:bg-well ${FOCUS}`}
                  >
                    {item.state === "finished" ? (
                      <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" strokeWidth={1.8} aria-hidden="true" />
                    ) : (
                      <CircleX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
                    )}
                    <span className="min-w-0">
                      <span className="block text-[13px] text-ink">
                        <b className="font-semibold">{item.agent_title}</b>
                        {item.state === "finished" ? " finished " : " could not finish "}
                        <span className="break-words">“{item.task}”</span>
                      </span>
                      <span className="block text-[12px] text-muted">
                        {item.workspace_name} · <time dateTime={item.finished_at}>{new Date(item.finished_at).toLocaleString()}</time>
                      </span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
