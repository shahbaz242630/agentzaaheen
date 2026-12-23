import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";

import { ApiError, api, type BoardSummaries, type ProjectSummary, type RegistryPage } from "../api";
import { useSettings } from "../settings";
import { type Added, AddProject } from "./AddProject";
import { actionCount, greeting, healthSentence, type Seen, spendThisMonth, waitingSentence } from "./homeData";
import { LastDay, NeedsYou, type ProjectTab, ProjectTiles, WeekMinutes } from "./HomeSections";
import { ArchivedProjects } from "./RemoveProject";
import { BriefingsPanel } from "./Summaries";

// Home's tabs (UI clean-up, 11 Dec): only the greeting and its figures show until one is opened; a second
// click closes it again.
export const HOME_TABS = ["projects", "summary", "outstanding", "briefings", "minutes"] as const;
export type HomeTab = (typeof HOME_TABS)[number];
export const HOME_TAB_LABEL: Record<HomeTab, string> = {
  projects: "Connected projects",
  summary: "Daily summary",
  outstanding: "Action required",
  briefings: "Morning briefings",
  minutes: "Board minutes",
};

// Kept for older imports: the agents line now lives with the Home screen's other figures.
export { agentLine } from "./homeData";

// The address of the install's own workspace (tools/laptop_db.py INSTALL_SLUG). Every install has it
// from the start, so it never counts as a project the customer added.
export const INSTALL_WORKSPACE = "agentzaaheen";

// A fresh install (white label, G4): no projects yet, so Home says what Agent Zaaheen does and leads
// straight to adding the first one. Nothing of anyone else's is shown or made up.
function FirstProject({ onAdded }: { onAdded: (added: Added) => void }) {
  return (
    <section
      aria-labelledby="first-project"
      className="flex flex-col items-start gap-3 rounded-lg border border-line bg-panel p-5 shadow-panel"
    >
      <h2 id="first-project" className="text-[17px] leading-tight font-semibold text-ink">
        Add your first project
      </h2>
      <p className="max-w-[62ch] text-sm text-body">
        Agent Zaaheen looks after your projects: their code, money, uptime and the agents working on them. Start with
        one. Give it a name and, if you like, the GitHub repository it lives in. You can connect its other services from
        its page next.
      </p>
      <AddProject onAdded={onAdded} />
    </section>
  );
}

interface Props {
  workspaces: readonly ProjectSummary[];
  // The Customize page's waiting requests; ``null`` while unknown (not loaded, or it failed).
  registry: RegistryPage | null;
  // Open a project, on its Overview unless a tab is named (Action required sends emails to the Email tab).
  onOpen: (slug: string, tab?: ProjectTab) => void;
  onCustomize: (tab?: "projects") => void;
  // What just happened to a project that was removed, shown once at the top.
  notice: string | null;
  // A project was brought back: the workspace list must be read again.
  onChanged: () => void;
  // A project was added: read the list again and open it.
  onAdded: (added: Added) => void;
  // The clock, for tests; the computer's own time otherwise.
  now?: () => Date;
}

const systemNow = () => new Date();

// Without the database there can be no proposals at all: that is none waiting, not a failure.
const readProposals = (slug: string) =>
  api.proposals(slug).catch((failure: unknown) => {
    if (failure instanceof ApiError && failure.code === "proposals.read_only") return [];
    throw failure;
  });

// Without the database there can be no chain results either: none waiting, not a failure.
const readChainResults = (slug: string) =>
  api.chainResults(slug).catch((failure: unknown) => {
    if (failure instanceof ApiError && failure.code === "chain_result.not_connected") {
      return { connected: false, undecided: 0, results: [] };
    }
    throw failure;
  });

// Read one thing for every workspace, keeping each answer (or "failed") as it arrives.
// How many Healthchecks checks belong to no project (0 while not read, or if it cannot be read: never a guess).
function useUnowned(workspaces: readonly ProjectSummary[]): number {
  const [unowned, setUnowned] = useState(0);
  useEffect(() => {
    let live = true;
    api.assignments().then(
      (page) => {
        if (live) setUnowned(page.available && page.checked ? page.count : 0);
      },
      () => {
        if (live) setUnowned(0);
      },
    );
    return () => {
      live = false;
    };
  }, [workspaces]);
  return unowned;
}

function useEach<T>(workspaces: readonly ProjectSummary[], read: (slug: string) => Promise<T>): Seen<T> {
  const [seen, setSeen] = useState<Seen<T>>({});
  useEffect(() => {
    let live = true;
    for (const w of workspaces) {
      read(w.id).then(
        (data) => {
          if (live) setSeen((was) => ({ ...was, [w.id]: data }));
        },
        () => {
          if (live) setSeen((was) => ({ ...was, [w.id]: "failed" }));
        },
      );
    }
    return () => {
      live = false;
    };
  }, [workspaces, read]);
  return seen;
}

// The time now, checked every 10 s so the greeting's minute changes on time.
function useNow(now: () => Date): Date {
  const [at, setAt] = useState(now);
  useEffect(() => {
    const timer = setInterval(() => {
      setAt(now());
    }, 10_000);
    return () => {
      clearInterval(timer);
    };
  }, [now]);
  return at;
}

// Home, the Board (ADR-039, design A2): the morning headline, every project's health, the last day,
// what needs the Chairman and this week's minutes. Each workspace's summary only, never its raw data.
export function BoardView({ workspaces, registry, onOpen, onCustomize, notice, onChanged, onAdded, now = systemNow }: Props) {
  const at = useNow(now);
  const settings = useSettings();
  const [open, setOpen] = useState<HomeTab | null>(null);
  const ids = useId();
  const tabRefs = useRef<Partial<Record<HomeTab, HTMLButtonElement | null>>>({});
  const agents = useEach(workspaces, api.agents);
  const details = useEach(workspaces, api.project);
  const proposals = useEach(workspaces, readProposals);
  const emails = useEach(workspaces, api.emailsWaiting);
  const chains = useEach(workspaces, readChainResults);
  const boards = useEach(workspaces, api.board);
  const [summaries, setSummaries] = useState<BoardSummaries | "failed" | undefined>(undefined);
  const [made, setMade] = useState(0); // read the lines again after "make now"
  useEffect(() => {
    let live = true;
    api.summaries().then(
      (data) => {
        if (live) setSummaries(data);
      },
      () => {
        if (live) setSummaries("failed");
      },
    );
    return () => {
      live = false;
    };
  }, [workspaces, made]);

  const requests = registry?.requests.length ?? 0;
  const unowned = useUnowned(workspaces);
  const needCount = actionCount(workspaces, proposals, emails, requests, chains, unowned);
  const good = workspaces.filter((w) => w.health === "ok").length;
  const spend = spendThisMonth(workspaces, agents);
  const { hello, time } = greeting(at, settings.time_zone);
  const stats = [
    { value: `${String(good)}/${String(workspaces.length)}`, label: "projects all good" },
    { value: String(needCount), label: "action required" },
    { value: spend ?? "…", label: "agent spend this month" },
  ];
  const added = workspaces.filter((w) => w.id !== INSTALL_WORKSPACE).length;
  const badge: Partial<Record<HomeTab, number>> = { projects: added, outstanding: needCount };

  // Arrow keys move between the tabs, Home and End jump to the first and last (the ARIA tabs pattern).
  function onKey(event: KeyboardEvent<HTMLDivElement>) {
    const at = open === null ? -1 : HOME_TABS.indexOf(open);
    const last = HOME_TABS.length - 1;
    const next =
      event.key === "ArrowRight"
        ? HOME_TABS[(at + 1) % HOME_TABS.length]
        : event.key === "ArrowLeft"
          ? HOME_TABS[at <= 0 ? last : at - 1]
          : event.key === "Home"
            ? HOME_TABS[0]
            : event.key === "End"
              ? HOME_TABS[last]
              : null;
    if (next == null) return;
    event.preventDefault();
    setOpen(next);
    tabRefs.current[next]?.focus();
  }

  return (
    <section aria-labelledby="board-title" className="flex flex-col gap-3">
      <header className="mb-2 grid gap-6 border-b border-line pt-1 pb-[22px] min-[860px]:grid-cols-[minmax(0,1fr)_auto] min-[860px]:items-end">
        <div>
          <h1 id="board-title" className="text-[22px] leading-tight font-semibold tracking-[-0.015em] text-ink min-[860px]:text-[26px]">
            {hello} <span className="font-medium text-muted">{time}</span>
          </h1>
          <p className="mt-2 max-w-[68ch] text-[15px] text-body">
            <strong className="font-semibold text-ink">{healthSentence(workspaces)}</strong>{" "}
            {waitingSentence(workspaces, proposals, requests, emails, chains, unowned)}
          </p>
        </div>
        <dl className="flex gap-5 min-[421px]:gap-7">
          {stats.map((s) => (
            <div key={s.label} className="flex flex-col-reverse min-[860px]:text-right">
              <dt className="text-xs text-muted">{s.label}</dt>
              <dd className="font-mono text-2xl leading-[1.1] font-medium text-ink tabular">{s.value}</dd>
            </div>
          ))}
        </dl>
      </header>

      {notice !== null && (
        <p role="status" className="rounded-lg border border-line bg-raised px-4 py-2.5 text-sm text-ink">
          {notice}
        </p>
      )}

      {added === 0 && <FirstProject onAdded={onAdded} />}

      <div
        role="tablist"
        aria-label="Home sections"
        onKeyDown={onKey}
        className="flex gap-0.5 overflow-x-auto shadow-[inset_0_-1px_0_var(--color-line)]"
      >
        {HOME_TABS.map((t, n) => (
          <button
            key={t}
            ref={(button) => {
              tabRefs.current[t] = button;
            }}
            type="button"
            role="tab"
            id={`${ids}-${t}`}
            aria-selected={t === open}
            aria-controls={t === open ? `${ids}-panel` : undefined}
            tabIndex={t === open || (open === null && n === 0) ? 0 : -1}
            onClick={() => {
              setOpen(t === open ? null : t);
            }}
            className={[
              "min-h-11 shrink-0 border-b-2 px-3.5 text-[13.5px] whitespace-nowrap focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand",
              t === open ? "border-brand text-ink" : "border-transparent text-muted hover:text-ink",
            ].join(" ")}
          >
            {HOME_TAB_LABEL[t]}
            {badge[t] !== undefined && (
              <span
                className={`ml-1.5 font-mono text-xs tabular ${t === "outstanding" && needCount > 0 ? "font-semibold text-alert" : "text-muted"}`}
              >
                {badge[t]}
              </span>
            )}
          </button>
        ))}
      </div>

      {open !== null && (
        <div
          role="tabpanel"
          id={`${ids}-panel`}
          aria-labelledby={`${ids}-${open}`}
          tabIndex={0}
          className="flex flex-col gap-3 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand"
        >
          {open === "projects" && (
            <>
              {added > 0 && (
                <>
                  <ProjectTiles workspaces={workspaces} details={details} onOpen={onOpen} />
                  <AddProject onAdded={onAdded} />
                </>
              )}
              <ArchivedProjects onChanged={onChanged} />
            </>
          )}
          {open === "summary" && <LastDay workspaces={workspaces} summaries={summaries} agents={agents} />}
          {open === "outstanding" && (
            <NeedsYou
              workspaces={workspaces}
              proposals={proposals}
              emails={emails}
              chains={chains}
              registry={registry}
              unowned={unowned}
              onOpen={onOpen}
              onCustomize={onCustomize}
            />
          )}
          {open === "briefings" && (
            <BriefingsPanel
              onMade={() => {
                setMade((n) => n + 1);
              }}
            />
          )}
          {open === "minutes" && <WeekMinutes workspaces={workspaces} boards={boards} now={at} onOpen={onOpen} />}
        </div>
      )}
    </section>
  );
}
