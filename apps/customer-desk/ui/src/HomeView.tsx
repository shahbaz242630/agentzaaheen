// Home as the owner finds it after the set-up: one framed window with where things stand, the five areas and the team.
// The real Home (its figures, tiles and briefings) joins it once the team has worked. With several businesses the
// real Home comes first, and the business the agents work for stands under it.
import "./home.css";

import { ArrowRight, Store } from "lucide-react";
import type { ComponentProps, ReactNode } from "react";

import { agentIcon } from "../../../dashboard/src/components/agentIcons";
import { BoardView as RealBoardView } from "../../../dashboard/src/components/BoardView";
import { FOCUS_RING, LINK_BUTTON } from "../../../dashboard/src/components/ui/controlStyles";
import { AddProject } from "./AddProject";
import { areaIcon } from "./areaIcons";
import { openPlace, pointAt } from "./guideState";
import { useHeld } from "./held";
import { LIVE } from "./guideSteps";
import { useTell } from "./homeTells";
import { Doing, RoundLine, useDoing } from "./RoundProgress";
import { canRun, Mark, putRight, RoundActions, ShowOthers, stoppedWords, titleOf, unread } from "./RoundStrip";
import { Pic, Tick } from "./SetupParts";
import { roleOf } from "./setupRoles";
import { type Area, type Mate, type Round, type Setup, useHasRun, useSetup } from "./setupState";

export * from "../../../dashboard/src/components/BoardView";

type Props = ComponentProps<typeof RealBoardView>;

export function BoardView(props: Props) {
  const setup = useSetup();
  const hasRun = useHasRun();
  const here = props.workspaces.some((one) => one.name === LIVE); // not once it is archived
  const alone = setup != null && here && !setup.samples.some((one) => one.added);
  useTell(alone);
  if (setup === undefined) return null; // asked for already
  if (setup === null || !here) return <RealBoardView {...props} />;
  if (!alone) {
    return (
      <div className="home-window">
        <div className="home-real">
          <RealBoardView {...props} />
        </div>
        <div className="home-part">
          <h2 className="text-[15px] font-semibold text-ink">{LIVE}</h2>
          <p className="mt-0.5 text-[13px] text-body">Your agents work for this business. {setup.samples.filter((one) => one.added).length === 1 ? "The other one is a sample" : "The others are samples"} to look at.</p>
          <RoundLine round={setup.round} />
        </div>
        {/* A phone's strip has room for one button, so the rest stands here. */}
        <div className="home-part min-[860px]:hidden">
          <RoundActions setup={setup} />
        </div>
        <Areas setup={setup} />
        <Team setup={setup} />
      </div>
    );
  }
  return (
    <div className="home-window">
      <Head setup={setup} />
      {setup.round.state === "done" && <Did round={setup.round} team={setup.team} />}
      <Several ran={hasRun} />
      <Areas setup={setup} />
      <Team setup={setup} />
      {hasRun && (
        <div className="home-real home-real-below">
          <RealBoardView {...props} />
        </div>
      )}
    </div>
  );
}

// One Agent Zaaheen looks after several businesses: said before the first round, offered right under its result.
function Several({ ran }: { ran: boolean }) {
  return (
    <section
      aria-label="Several businesses"
      className={`home-part flex flex-wrap items-center gap-x-4 gap-y-3 text-[13px] text-body ${ran ? "bg-brand-soft" : "home-quiet"}`}
    >
      {!ran && <Store className="size-4 shrink-0 text-muted" strokeWidth={1.8} aria-hidden="true" />}
      <p className="min-w-0 flex-1 basis-64">
        {ran && <strong className="block text-[14px] font-semibold text-ink">Do you run more than one business?</strong>}
        One Agent Zaaheen looks after several businesses, each with its own team and its own data.
        {!ran && " Add a project to see it."}
      </p>
      <div className="flex flex-wrap gap-2">
        <AddProject />
        {ran && <ShowOthers />}
      </div>
    </section>
  );
}

function now(round: Round): string {
  if (!canRun(round)) return "Give an agent a task on its own page.";
  if (round.state === "working") return `Step ${String(Math.max(1, round.step))} of ${String(round.steps)}. The Board checks each draft.`;
  if (round.state === "failed") return stoppedWords(round);
  if (round.state === "done") return "Nothing is sent or changed without your yes.";
  return "Nothing has run yet. Press Run now: the agents work one after the other, and the Board checks each draft.";
}

function Head({ setup }: { setup: Setup }) {
  const { round } = setup;
  const held = useHeld();
  return (
    <section aria-label="Your team's round" className="home-part flex flex-wrap items-center gap-x-5 gap-y-3">
      <div role="status" className="min-w-0 flex-1 basis-72">
        <p className="text-[13px] text-muted">{LIVE}</p>
        <h1 className="mt-0.5 flex items-center gap-2 text-[20px] leading-tight font-semibold tracking-[-0.015em] text-ink">
          {round.state !== "never" && <Mark state={round.state} />}
          {titleOf(round, held !== null)}
        </h1>
        <p className="mt-1 max-w-[62ch] text-[13.5px] text-body">{held !== null && round.state !== "done" ? held : now(round)}</p>
      </div>
      <RoundActions setup={setup} />
      <RoundLine round={round} />
    </section>
  );
}

// What the round did, in the numbers the project's own pages show.
function Did({ round, team }: { round: Round; team: readonly Mate[] }) {
  const checked = round.website_faults > 0 || team.some((one) => one.on && one.area === "website" && wentIn(one, round));
  const drafts = round.replies_waiting + round.posts_waiting;
  const figures = [
    { n: round.emails_read, name: round.emails_read === 1 ? "email read" : "emails read" },
    { n: drafts, name: drafts === 1 ? "reply or post waits for your yes" : "replies and posts wait for your yes" },
    {
      n: round.left_to_you,
      name: round.emails_read === 0 && round.left_to_you > 0 ? unread(round.left_to_you).replace(/^\d+ /, "") : round.left_to_you === 1 ? "email left to you" : "emails left to you",
    },
    { n: checked ? round.website_faults : "–", name: !checked ? "website not checked: no agent for it" : `${round.website_faults === 1 ? "website fault found" : "website faults found"}${putRight(round)}` },
  ];
  return (
    <Part title="What was done">
      <dl className="grid grid-cols-2 gap-x-5 gap-y-4 @min-[40rem]:grid-cols-4">
        {figures.map((one) => (
          <div key={one.name} className="flex flex-col-reverse justify-end">
            <dt className="mt-1 text-[12.5px] leading-snug text-muted">{one.name}</dt>
            <dd className="font-mono text-[22px] leading-none font-medium text-ink tabular">{one.n}</dd>
          </div>
        ))}
      </dl>
    </Part>
  );
}

// The agents that work on an area here. The other areas only show sample numbers.
const WORKS: Record<string, readonly string[]> = { communication: ["customers"], content: ["website", "marketing"] };

function areaSays(area: Area, team: readonly Mate[]): { text: string; works: boolean } {
  const agents = WORKS[area.id];
  if (agents === undefined) return { text: "Sample numbers", works: false };
  const works = team.some((one) => one.on && agents.includes(one.area));
  return { text: works ? "Agents work here" : "No agent chosen", works };
}

// Each area opens where it stands: the mailbox has a tab of its own, the others a card on Overview.
async function openArea(area: string): Promise<void> {
  const mail = area === "communication";
  await openPlace({ project: LIVE, tab: mail ? "Email" : "Overview" });
  if (!mail) await pointAt(`article[aria-labelledby="card-${area}"]`);
}

function Areas({ setup }: { setup: Setup }) {
  return (
    <Part title="Your five areas" note="All connected as samples. No account of yours is touched.">
      <ul className="home-areas">
        {setup.pillars.map((one) => {
          const Icon = areaIcon(one.id);
          const says = areaSays(one, setup.team);
          return (
            <li key={one.id} className="flex">
              <button
                type="button"
                className={`home-area transition-colors hover:border-line-strong hover:bg-tile-hover ${FOCUS_RING}`}
                onClick={() => void openArea(one.id)}
              >
                <Pic icon={Icon} />
                <span className="min-w-0">
                  <span className="block text-[13px] font-medium text-ink">{one.name}</span>
                  <span className="block text-[13px] text-muted">
                    {one.options.find((option) => option.id === one.connected)?.name ?? "Not connected"}
                  </span>
                </span>
                <span className={`home-area-says text-[12px] ${says.works ? "font-medium text-ok" : "text-muted"}`}>{says.text}</span>
              </button>
            </li>
          );
        })}
      </ul>
    </Part>
  );
}

type State = "ready" | "waits" | "working" | "done" | "next";
const STATE: Record<State, string> = { ready: "Ready", waits: "Waits for its turn", working: "At work", done: "Done", next: "Joins the next round" };

// An agent that was added since the round began did not work in it.
const wentIn = (mate: Mate, { areas = [] }: Round) => areas.length === 0 || areas.includes(mate.area);

// Where each agent is in the round. The owner may put them in another order: then only the one at work is known.
function stateOf(mate: Mate, team: readonly Mate[], round: Round): State {
  if (round.state !== "done" && round.state !== "working") return "ready";
  if (!wentIn(mate, round)) return "next";
  if (round.state === "done") return "done";
  if (round.agent === mate.agent) return "working";
  const went = team.filter((one) => wentIn(one, round));
  const inOrder = went[round.step - 1]?.agent === round.agent;
  return inOrder && went.indexOf(mate) < round.step - 1 ? "done" : "waits";
}

function Team({ setup }: { setup: Setup }) {
  const team = setup.team.filter((one) => one.on);
  const doing = useDoing(setup.round);
  return (
    <Part
      title="Your team"
      note={`${String(team.length)} ${team.length === 1 ? "agent" : "agents"}, led by the Board`}
      more={
        <button
          type="button"
          className={`${LINK_BUTTON} inline-flex min-h-8 items-center gap-1 text-[13px]`}
          onClick={() => void openPlace({ project: LIVE, tab: "Agents" })}
        >
          Open the agents
          <ArrowRight className="size-3.5" aria-hidden="true" />
        </button>
      }
    >
      <ul className="divide-y divide-line overflow-hidden rounded-[10px] border border-line">
        {team.map((one) => {
          const state = stateOf(one, team, setup.round);
          return (
            <li key={one.area} className="flex min-h-[52px] items-center gap-3 px-3.5 py-2">
              <Pic icon={agentIcon(roleOf(one.area))} done={state === "done"} />
              <span className="min-w-0 flex-1">
                <span className="block text-[13.5px] font-medium text-ink">{one.agent}</span>
                {state === "working" && doing?.agent === one.agent ? (
                  <Doing round={setup.round} own className="text-[13px]" />
                ) : (
                  <span className="block text-[13px] text-muted">{one.what}</span>
                )}
              </span>
              <span
                className={`flex shrink-0 items-center gap-1.5 text-[13px] ${state === "done" ? "text-ok" : state === "working" ? "font-medium text-brand-ink" : "text-muted"}`}
              >
                {state === "done" && <Tick className="size-3.5" />}
                {state === "working" && <span className="size-2 rounded-full bg-brand motion-safe:animate-pulse" aria-hidden="true" />}
                {STATE[state]}
              </span>
            </li>
          );
        })}
      </ul>
    </Part>
  );
}

function Part({ title, note, more, children }: { title: string; note?: string; more?: ReactNode; children: ReactNode }) {
  return (
    <section aria-label={title} className="home-part @container">
      <div className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
        <h2 className="text-[14px] font-semibold text-ink">{title}</h2>
        {note !== undefined && <p className="text-[13px] text-muted">{note}</p>}
        {more !== undefined && <span className="ml-auto">{more}</span>}
      </div>
      {children}
    </section>
  );
}
