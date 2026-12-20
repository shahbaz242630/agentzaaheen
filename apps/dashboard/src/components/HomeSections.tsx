import { CircleHelp, Fingerprint, ListChecks, Mail, SlidersHorizontal, Siren, TriangleAlert } from "lucide-react";
import { type ReactNode, useState } from "react";

import {
  api,
  type BoardMessage,
  type BoardSummaries,
  type ChainResults,
  type EmailsWaiting,
  type ProjectDetail,
  type ProjectSummary,
  type Proposal,
  type RegistryPage,
  type WorkspaceAgents,
} from "../api";
import { ago } from "../format";
import { dayName, useSettings } from "../settings";
import { HEALTH, HEALTH_STATUS } from "./health";
import {
  agentLine,
  chainResultsWaiting,
  keyFigure,
  type Seen,
  unownedWords,
  waitingProposals,
  weekMinutes,
} from "./homeData";
import { Panel } from "./ui/Panel";
import { LiveBadge } from "./ui/LiveBadge";
import { SAMPLE_HATCH, SampleBadge } from "./ui/SampleBadge";
import { StatusChip } from "./ui/StatusChip";
import { ChangeList, DayPicker, localTime, useDays } from "./DayPicker";
import { boardLine, dayWords, useChosen } from "./Summaries";
import { LINK_BUTTON } from "./ui/controlStyles";

// The parts of the Home screen (design A2): project tiles, the last day, what needs you, the minutes.

const FOCUS = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand";
const BUTTON = `inline-flex min-h-11 items-center gap-2 rounded-md border border-line-strong bg-raised px-3 text-[13px] font-medium text-ink hover:border-faint ${FOCUS}`;
// The project tabs Home's Action required can send you to.
export type ProjectTab = "overview" | "email" | "proposals";

const LINK = `min-h-11 text-[13px] text-brand-ink underline underline-offset-[3px] hover:text-brand-hover ${FOCUS}`;

// One tile per project: its health (icon and word) and one key number from its own cards.
export function ProjectTiles({
  workspaces,
  details,
  onOpen,
}: {
  workspaces: readonly ProjectSummary[];
  details: Seen<ProjectDetail>;
  onOpen: (slug: string) => void;
}) {
  return (
    <section aria-labelledby="home-tiles" className="@container">
      <h2 id="home-tiles" className="sr-only">
        Project health
      </h2>
      {/* Sized by the space the page really has (the chat column takes some): 5, 3 or 2 across. */}
      <ul className="grid grid-cols-2 gap-3 @min-[34rem]:grid-cols-3 @min-[56rem]:grid-cols-5">
        {workspaces.map((w) => (
          <li key={w.id} className="flex">
            <ProjectTile workspace={w} detail={details[w.id]} onOpen={onOpen} />
          </li>
        ))}
      </ul>
    </section>
  );
}

function ProjectTile({
  workspace: w,
  detail,
  onOpen,
}: {
  workspace: ProjectSummary;
  detail: ProjectDetail | "failed" | undefined;
  onOpen: (slug: string) => void;
}) {
  const figure = detail === undefined || detail === "failed" ? null : keyFigure(detail);
  const sample = figure !== null && !figure.live;
  const ground = sample ? SAMPLE_HATCH : "bg-panel hover:bg-tile-hover";
  return (
    <button
      type="button"
      onClick={() => {
        onOpen(w.id);
      }}
      className={`flex w-full flex-col gap-2.5 rounded-lg border border-line p-3.5 text-left shadow-panel transition-colors hover:border-line-strong motion-reduce:transition-none ${ground} ${FOCUS}`}
    >
      <span className="flex flex-col gap-0.5">
        <span className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5">
          <span className="text-[13.5px] font-medium text-ink">{w.name}</span>
          <StatusChip status={HEALTH_STATUS[w.health]} label={HEALTH[w.health].label} />
        </span>
        <span className="block truncate text-xs text-muted" title={w.summary}>
          {w.summary}
        </span>
      </span>
      <span>
        {figure === null ? (
          <>
            <span className="block font-mono text-[19px] leading-none font-medium text-muted min-[421px]:text-[22px]">
              {detail === undefined ? "…" : "unknown"}
            </span>
            <span className="text-xs text-muted">
              {detail === undefined
                ? "Reading its cards"
                : detail === "failed"
                  ? "Its cards could not be read"
                  : "No connected number yet"}
            </span>
          </>
        ) : (
          <>
            <span className="block font-mono text-[19px] leading-none font-medium tracking-[-0.02em] text-ink tabular min-[421px]:text-[22px]">
              {figure.value}
            </span>
            <span className="text-xs text-muted">{figure.label}</span>
          </>
        )}
      </span>
      {w.escalations > 0 && (
        <span className="flex items-center gap-1.5 text-xs text-warn">
          <TriangleAlert className="size-3.5 shrink-0" strokeWidth={1.8} aria-hidden="true" />
          {w.escalations === 1 ? "1 waiting for you" : `${String(w.escalations)} waiting for you`}
        </span>
      )}
      {figure?.live === true && <LiveBadge variant="tag" title="This number comes from a connected source" />}
      {sample && (
        <span className="flex flex-col items-start gap-1">
          <SampleBadge />
          <span className="text-xs text-muted">Not connected yet. Made up to show the layout.</span>
        </span>
      )}
      {!sample && w.sample && <span className="text-xs text-muted">Sample data</span>}
    </button>
  );
}

const readBoardOn = (day: string) => api.summariesOn(day);
const readBoardActivity = (day: string) => api.activity(day);

// The last day, per project: the daily summary line (written by code at the gathering time, 05:00 by
// default, from the day before) and its agents; any earlier day by the date picker, with that day's
// changes from the timeline (V1 review 4 and 5).
export function LastDay({
  workspaces,
  summaries,
  agents,
}: {
  workspaces: readonly ProjectSummary[];
  summaries: BoardSummaries | "failed" | undefined;
  agents: Seen<WorkspaceAgents>;
}) {
  const gatherAt = useSettings().briefing_gather_time;
  const days = useDays(api.summaryDays, "board");
  const [chosen, setChosen] = useState<string | null>(null);
  const picked = useChosen(chosen, readBoardOn);
  const lines: BoardSummaries | "failed" | undefined =
    picked === null ? summaries : picked.state === "ready" ? picked.data : picked.state === "failed" ? "failed" : undefined;
  const connected = summaries !== undefined && summaries !== "failed" && summaries.connected;
  const shown = chosen ?? days?.days[0] ?? days?.today ?? null;
  return (
    <Panel
      title={chosen === null ? "Last 24 hours" : `Daily summaries, ${dayWords(chosen)}`}
      meta={`daily summaries, made ${gatherAt}`}
      bodyClassName=""
    >
      {connected && shown !== null && (
        <div className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-2.5">
          <DayPicker label="Summary day" value={shown} days={days} onPick={setChosen} />
          {chosen !== null && (
            <button
              type="button"
              className={`text-[13px] ${LINK_BUTTON}`}
              onClick={() => {
                setChosen(null);
              }}
            >
              Back to the newest
            </button>
          )}
        </div>
      )}
      {workspaces.length === 0 ? (
        <p className="p-4 text-sm text-muted">No workspaces yet.</p>
      ) : (
        <ul className="divide-y divide-line">
          {workspaces.map((w) => {
            const line = lines !== undefined && lines !== "failed" ? lines.workspaces[w.id] : undefined;
            const words =
              chosen !== null && lines !== undefined && lines !== "failed" && line === undefined
                ? "No summary was made that day."
                : boardLine(lines, w.id, gatherAt);
            return (
              <li
                key={w.id}
                className="grid gap-x-3 gap-y-1 px-4 py-3 min-[860px]:grid-cols-[8.5rem_minmax(0,1fr)] min-[860px]:items-baseline"
              >
                <span className="flex items-center justify-between gap-2 text-[13px] font-medium text-body min-[860px]:block">
                  {w.name}
                  {line !== undefined && (
                    <StatusChip
                      status={HEALTH_STATUS[line.health]}
                      label={HEALTH[line.health].label}
                      className="min-[860px]:mt-1 min-[860px]:flex"
                    />
                  )}
                </span>
                <span className="flex min-w-0 flex-col gap-0.5 text-[13px]">
                  <span className="text-ink">
                    {words}
                    {line !== undefined && (
                      <span className="text-faint"> · made at {localTime(line.made_at)} your time</span>
                    )}
                  </span>
                  {chosen === null && <span className="text-muted">{agentLine(agents[w.id])}</span>}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {connected && shown !== null && <BoardChanges day={shown} workspaces={workspaces} />}
    </Panel>
  );
}

// What changed on the day shown, per project, from the timeline. Quiet when it fails or is not kept.
function BoardChanges({ day, workspaces }: { day: string; workspaces: readonly ProjectSummary[] }) {
  const found = useChosen(day, readBoardActivity);
  if (found === null || found.state === "loading") return null;
  if (found.state === "failed") {
    return <p className="border-t border-line px-4 py-3 text-sm text-muted">That day's changes could not be loaded.</p>;
  }
  if (!found.data.connected) return null;
  const changed = workspaces.filter((w) => (found.data.workspaces[w.id]?.length ?? 0) > 0);
  return (
    <div className="border-t border-line px-4 py-3">
      <h3 className="mb-1.5 text-sm font-semibold text-ink">Changes on {dayWords(day)}</h3>
      {changed.length === 0 ? (
        <p className="text-sm text-muted">No changes recorded that day.</p>
      ) : (
        <div className="flex flex-col gap-3">
          {changed.map((w) => (
            <div key={w.id}>
              <h4 className="mb-1 text-[13px] font-medium text-body">{w.name}</h4>
              <ChangeList changes={found.data.workspaces[w.id] ?? []} empty="" />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

const KIND_WORDS = { connector: "connector", skill: "skill", plugin: "plugin bundle" } as const;

function Item({
  icon,
  tone,
  children,
}: {
  icon: ReactNode;
  tone: "brand" | "warn" | "alert";
  children: ReactNode;
}) {
  const ground =
    tone === "brand" ? "bg-brand-soft text-brand-ink" : tone === "alert" ? "bg-alert-soft text-alert" : "bg-warn-soft text-warn";
  return (
    <li className="grid grid-cols-[auto_minmax(0,1fr)] gap-3 px-4 py-3.5">
      <span className={`grid size-[30px] place-items-center rounded-md ${ground}`} aria-hidden="true">
        {icon}
      </span>
      <div className="min-w-0">{children}</div>
    </li>
  );
}

// What needs the Chairman (V1 review, item 2): Urgent projects, things escalated in a project, emails waiting
// for a person, agents' proposals waiting for Windows Hello, chain results waiting to be accepted or set aside
// (ADR-049 slice d), Customize requests, and Healthchecks checks that belong to no project (one item, on Customize,
// Connectors). Each line says what it is and leads to where it is dealt with.
// Proposals are approved only on the project's Proposals tab, with Windows Hello; chain results are decided there too.
export function NeedsYou({
  workspaces,
  proposals,
  emails = {},
  chains = {},
  registry,
  unowned = 0,
  onOpen,
  onCustomize,
}: {
  workspaces: readonly ProjectSummary[];
  proposals: Seen<readonly Proposal[]>;
  emails?: Seen<EmailsWaiting>;
  chains?: Seen<ChainResults>;
  registry: RegistryPage | null;
  // Healthchecks checks no project shows yet (0: none, or not read).
  unowned?: number;
  onOpen: (slug: string, tab?: ProjectTab) => void;
  // Opens Customize; "projects" opens its Project connections tab.
  onCustomize: (tab?: "projects") => void;
}) {
  const urgent = workspaces.filter((w) => w.health === "alert");
  const escalated = workspaces.filter((w) => w.escalations > 0);
  const waiting = workspaces.flatMap((w) => {
    const found = proposals[w.id];
    return found === undefined || found === "failed" ? [] : waitingProposals(found).map((p) => ({ w, p }));
  });
  const mail = workspaces.flatMap((w) => {
    const found = emails[w.id];
    return found === undefined || found === "failed" || found.waiting === 0 ? [] : [{ w, found }];
  });
  const results = workspaces.flatMap((w) => {
    const found = chains[w.id];
    const n = found === undefined || found === "failed" ? 0 : chainResultsWaiting(found);
    return n === 0 ? [] : [{ w, n }];
  });
  const unchecked = workspaces.filter((w) => proposals[w.id] === "failed").map((w) => w.name);
  const mailUnchecked = workspaces.filter((w) => emails[w.id] === "failed").map((w) => w.name);
  const chainsUnchecked = workspaces.filter((w) => chains[w.id] === "failed").map((w) => w.name);
  const requests = registry?.requests ?? [];
  // Items, not projects: three emails waiting are three things to do.
  const total =
    urgent.length +
    escalated.reduce((sum, w) => sum + w.escalations, 0) +
    mail.reduce((sum, m) => sum + m.found.waiting, 0) +
    waiting.length +
    results.reduce((sum, r) => sum + r.n, 0) +
    requests.length +
    (unowned > 0 ? 1 : 0);
  const meta = total === 0 ? undefined : total === 1 ? "1 item" : `${String(total)} items`;
  return (
    <Panel title="Action required" meta={meta} bodyClassName="">
      {total === 0 ? (
        <p className="px-4 py-3.5 text-sm text-muted">Nothing needs action right now.</p>
      ) : (
        <ul className="divide-y divide-line">
          {urgent.map((w) => (
            <Item key={`urgent-${w.id}`} tone="alert" icon={<Siren className="size-4" strokeWidth={1.6} />}>
              <b className="block font-medium text-ink">{w.name} is Urgent.</b>
              <small className="mt-px block text-[12.5px] text-muted">
                A connected service shows a problem. Its Overview says which one and what to do.
              </small>
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => {
                    onOpen(w.id, "overview");
                  }}
                  className={BUTTON}
                >
                  Open {w.name}'s Overview
                </button>
              </div>
            </Item>
          ))}
          {mail.map(({ w, found }) => (
            <Item key={`mail-${w.id}`} tone="warn" icon={<Mail className="size-4" strokeWidth={1.6} />}>
              <b className="block font-medium text-ink">
                {found.waiting === 1
                  ? `1 email in ${w.name} from the last 7 days is waiting for a person.`
                  : `${String(found.waiting)} emails in ${w.name} from the last 7 days are waiting for a person.`}
              </b>
              <small className="mt-px block text-[12.5px] text-muted">
                High priority or severe, with no reply approved and not marked dealt with
                {found.severe > 0 ? ` · ${String(found.severe)} severe` : ""}
              </small>
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => {
                    onOpen(w.id, "email");
                  }}
                  className={BUTTON}
                >
                  Open {w.name}'s Email
                </button>
              </div>
            </Item>
          ))}
          {waiting.map(({ w, p }) => (
            <Item key={p.id} tone="brand" icon={<Fingerprint className="size-4" strokeWidth={1.6} />}>
              {/* The tool's name was chosen by an agent: plain text only. */}
              <b className="block font-medium text-ink">Proposal: {p.server_tool ?? p.tool}</b>
              <small className="mt-px block text-[12.5px] text-muted">
                From an agent in {w.name}
                {p.server === null ? "" : ` · to ${p.server}`}
                {p.created_at === null ? "" : ` · proposed ${ago(p.created_at)}`}
                {p.held ? " · holds something that must not leave, so it can only be rejected" : ""}
              </small>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    onOpen(w.id, "proposals");
                  }}
                  className={BUTTON}
                >
                  Review in {w.name}
                </button>
                <span className="text-xs text-muted">Approve it on {w.name}'s Proposals tab, with Windows Hello.</span>
              </div>
            </Item>
          ))}
          {results.map(({ w, n }) => (
            <Item key={`chains-${w.id}`} tone="brand" icon={<ListChecks className="size-4" strokeWidth={1.6} />}>
              <b className="block font-medium text-ink">
                {n === 1
                  ? `1 chain result in ${w.name} is waiting for your decision.`
                  : `${String(n)} chain results in ${w.name} are waiting for your decision.`}
              </b>
              <small className="mt-px block text-[12.5px] text-muted">
                Accept each one or set it aside. The Board reviewer's note on each is advice only.
              </small>
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => {
                    onOpen(w.id, "proposals");
                  }}
                  className={BUTTON}
                >
                  Open {w.name}'s Proposals
                </button>
              </div>
            </Item>
          ))}
          {escalated.map((w) => (
            <Item key={w.id} tone="warn" icon={<TriangleAlert className="size-4" strokeWidth={1.6} />}>
              <b className="block font-medium text-ink">
                {w.escalations === 1 ? "1 thing is waiting for you." : `${String(w.escalations)} things are waiting for you.`}
              </b>
              <small className="mt-px block text-[12.5px] text-muted">Escalated in {w.name}</small>
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => {
                    onOpen(w.id);
                  }}
                  className={BUTTON}
                >
                  Open {w.name}
                </button>
              </div>
            </Item>
          ))}
          {unowned > 0 && (
            <Item key="unowned" tone="warn" icon={<CircleHelp className="size-4" strokeWidth={1.6} />}>
              <b className="block font-medium text-ink">{unownedWords(unowned)}.</b>
              <small className="mt-px block text-[12.5px] text-muted">
                Customize · Project connections: no tag or name matched a project, so choose where each belongs
              </small>
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => {
                    onCustomize("projects");
                  }}
                  className={BUTTON}
                >
                  Choose
                </button>
              </div>
            </Item>
          )}
          {requests.map((r) => (
            <Item key={r.id} tone="brand" icon={<SlidersHorizontal className="size-4" strokeWidth={1.6} />}>
              <b className="block font-medium text-ink">
                A request to switch on the {KIND_WORDS[r.kind]} “{r.item_id}” is waiting for your approval.
              </b>
              <small className="mt-px block text-[12.5px] text-muted">Customize · asked {ago(r.requested_at)}</small>
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => {
                    onCustomize();
                  }}
                  className={BUTTON}
                >
                  Review
                </button>
              </div>
            </Item>
          ))}
        </ul>
      )}
      {unchecked.length > 0 && (
        <p className="border-t border-line px-4 py-2.5 text-xs text-muted">
          Proposals could not be checked for {unchecked.join(", ")}.
        </p>
      )}
      {mailUnchecked.length > 0 && (
        <p className="border-t border-line px-4 py-2.5 text-xs text-muted">
          Emails could not be checked for {mailUnchecked.join(", ")}.
        </p>
      )}
      {chainsUnchecked.length > 0 && (
        <p className="border-t border-line px-4 py-2.5 text-xs text-muted">
          Chain results could not be checked for {chainsUnchecked.join(", ")}.
        </p>
      )}
    </Panel>
  );
}

// This week's minutes from each project's Board Secretary (written by code from counts, never anyone's
// words). Shown as plain text; the full board is on the project's Agents tab.
export function WeekMinutes({
  workspaces,
  boards,
  now,
  onOpen,
}: {
  workspaces: readonly ProjectSummary[];
  boards: Seen<readonly BoardMessage[]>;
  now: Date;
  onOpen: (slug: string) => void;
}) {
  const settings = useSettings();
  const found = workspaces.flatMap((w) => {
    const board = boards[w.id];
    const minutes = board === undefined || board === "failed" ? null : weekMinutes(board, now);
    return minutes === null ? [] : [{ w, minutes }];
  });
  const reading = workspaces.some((w) => boards[w.id] === undefined);
  const unread = workspaces.filter((w) => boards[w.id] === "failed").map((w) => w.name);
  return (
    <Panel title="This week's board minutes" meta="the last 7 days" bodyClassName="px-4 pt-3 pb-4">
      {found.length === 0 ? (
        <p className="text-sm text-muted">
          {reading
            ? "Reading the boards…"
            : `No minutes this week. The Board Secretary writes them on ${dayName(settings.weekly_meeting_day)}s.`}
        </p>
      ) : (
        <ul className="flex flex-col gap-3">
          {found.map(({ w, minutes }) => (
            <li key={minutes.id} className="flex flex-col gap-1">
              <span className="text-[13px] font-medium text-ink">
                {w.name} <span className="font-normal text-muted">· {ago(minutes.posted_at, now)}</span>
              </span>
              <p className="line-clamp-4 text-[13px] whitespace-pre-line text-body">{minutes.body}</p>
              <button
                type="button"
                onClick={() => {
                  onOpen(w.id);
                }}
                className={`self-start ${LINK}`}
              >
                Read the full minutes in {w.name}
              </button>
            </li>
          ))}
        </ul>
      )}
      {unread.length > 0 && (
        <p className="mt-2 text-xs text-muted">The board could not be read for {unread.join(", ")}.</p>
      )}
    </Panel>
  );
}
