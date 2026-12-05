import { useEffect, useState } from "react";

import { ApiError, api, type BoardSummaries, type ProjectSummary, type RegistryPage } from "../api";
import { useSettings } from "../settings";
import { AddProject } from "./AddProject";
import { greeting, healthSentence, type Seen, spendThisMonth, waitingProposals, waitingSentence } from "./homeData";
import { LastDay, NeedsYou, ProjectTiles, WeekMinutes } from "./HomeSections";
import { ArchivedProjects } from "./RemoveProject";
import { BriefingsPanel } from "./Summaries";

// Kept for older imports: the agents line now lives with the Home screen's other figures.
export { agentLine } from "./homeData";

// The address of the install's own workspace (tools/laptop_db.py INSTALL_SLUG). Every install has it
// from the start, so it never counts as a project the customer added.
export const INSTALL_WORKSPACE = "agentzaaheen";

// A fresh install (white label, G4): no projects yet, so Home says what Agent Zaaheen does and leads
// straight to adding the first one. Nothing of anyone else's is shown or made up.
function FirstProject({ onAdded }: { onAdded: (slug: string) => void }) {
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
  onOpen: (slug: string) => void;
  onCustomize: () => void;
  // What just happened to a project that was removed, shown once at the top.
  notice: string | null;
  // A project was brought back: the workspace list must be read again.
  onChanged: () => void;
  // A project was added: read the list again and open it.
  onAdded: (slug: string) => void;
  // The clock, for tests; the computer's own time otherwise.
  now?: () => Date;
}

const systemNow = () => new Date();

// Without the laptop database there can be no proposals at all: that is none waiting, not a failure.
const readProposals = (slug: string) =>
  api.proposals(slug).catch((failure: unknown) => {
    if (failure instanceof ApiError && failure.code === "proposals.read_only") return [];
    throw failure;
  });

// Read one thing for every workspace, keeping each answer (or "failed") as it arrives.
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
  const agents = useEach(workspaces, api.agents);
  const details = useEach(workspaces, api.project);
  const proposals = useEach(workspaces, readProposals);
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
  const proposalCount = workspaces.reduce((sum, w) => {
    const found = proposals[w.id];
    return sum + (found === undefined || found === "failed" ? 0 : waitingProposals(found).length);
  }, 0);
  const needCount =
    workspaces.filter((w) => w.escalations > 0).length + proposalCount + requests;
  const good = workspaces.filter((w) => w.health === "ok").length;
  const spend = spendThisMonth(workspaces, agents);
  const { hello, time } = greeting(at, settings.time_zone);
  const stats = [
    { value: `${String(good)}/${String(workspaces.length)}`, label: "projects all good" },
    { value: String(needCount), label: needCount === 1 ? "item needs you" : "items need you" },
    { value: spend ?? "…", label: "agent spend this month" },
  ];

  return (
    <section aria-labelledby="board-title" className="flex flex-col gap-3">
      <header className="mb-2 grid gap-6 border-b border-line pt-1 pb-[22px] min-[860px]:grid-cols-[minmax(0,1fr)_auto] min-[860px]:items-end">
        <div>
          <h1 id="board-title" className="text-[22px] leading-tight font-semibold tracking-[-0.015em] text-ink min-[860px]:text-[26px]">
            {hello} <span className="font-medium text-muted">{time}</span>
          </h1>
          <p className="mt-2 max-w-[68ch] text-[15px] text-body">
            <strong className="font-semibold text-ink">{healthSentence(workspaces)}</strong>{" "}
            {waitingSentence(workspaces, proposals, requests)}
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

      {workspaces.some((w) => w.id !== INSTALL_WORKSPACE) ? (
        <>
          <ProjectTiles workspaces={workspaces} details={details} onOpen={onOpen} />
          <AddProject onAdded={onAdded} />
        </>
      ) : (
        <FirstProject onAdded={onAdded} />
      )}

      {/* Two columns once the page itself is wide enough (the chat column takes some of the screen). */}
      <div className="@container">
        <div className="grid items-start gap-3 @min-[45rem]:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
          <div className="grid gap-3">
            <LastDay workspaces={workspaces} summaries={summaries} agents={agents} />
            <WeekMinutes workspaces={workspaces} boards={boards} now={at} onOpen={onOpen} />
          </div>
          <div className="grid gap-3">
            <NeedsYou
              workspaces={workspaces}
              proposals={proposals}
              registry={registry}
              onOpen={onOpen}
              onCustomize={onCustomize}
            />
            <BriefingsPanel
              onMade={() => {
                setMade((n) => n + 1);
              }}
            />
          </div>
        </div>
      </div>

      <ArchivedProjects onChanged={onChanged} />
    </section>
  );
}
