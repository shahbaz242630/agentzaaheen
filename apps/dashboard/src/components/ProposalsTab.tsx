import { useCallback, useEffect, useState } from "react";

import { ApiError, api } from "../api";
import { ChainResultsPanel } from "./ChainResultsPanel";
import { EmailDraftsPanel } from "./EmailDraftsPanel";
import { LessonsSection, lessonsHidden } from "./Lessons";
import { ProposalsPanel } from "./ProposalsPanel";
import { LINK_BUTTON } from "./ui/controlStyles";

// The Proposals tab (V1 review, Chairman 12 Dec): one place in each workspace for everything waiting for the
// Chairman's yes or no. Today that is what agents proposed to do, the email replies they drafted and the chains'
// results with the Board reviewer's note (ADR-049 slice d); each keeps its own approve step (Windows Hello where
// the golden rule asks; none for a chain result, as nothing leaves), unchanged. Home's Action required and the
// Email tab lead here.

// How many wait in a workspace's Proposals tab, for its count badge: ``null`` while unknown. Each part can be
// told again by the panels after a decision, so the badge follows without reading everything again.
export interface Waiting {
  proposals: number | null;
  drafts: number | null;
  chainResults: number | null;
  // Candidate lessons waiting for an owner's or admin's yes or no (ADR-050); always 0 for a member, who
  // cannot see lessons at all.
  lessons: number | null;
}

const UNKNOWN: Waiting = { proposals: null, drafts: null, chainResults: null, lessons: null };

// Without the database there can be no proposals, drafts or chain results: that is none waiting, not a failure.
const WITHOUT_DATABASE = new Set(["proposals.read_only", "email_draft.read_only", "chain_result.not_connected"]);
function noneWithoutDatabase(failure: unknown): number | null {
  return failure instanceof ApiError && failure.code !== null && WITHOUT_DATABASE.has(failure.code) ? 0 : null;
}

type Seen = { slug: string } & Waiting;

// One part of one workspace's count; a count from another workspace starts that workspace afresh.
function told(was: Seen, slug: string, part: keyof Waiting, n: number | null): Seen {
  const base = was.slug === slug ? was : { slug, ...UNKNOWN };
  return { ...base, [part]: n };
}

export function useWaiting(slug: string): {
  waiting: Waiting;
  setProposals: (n: number) => void;
  setDrafts: (n: number) => void;
  setChainResults: (n: number) => void;
  setLessons: (n: number) => void;
} {
  const [seen, setSeen] = useState<Seen>({ slug, ...UNKNOWN });
  useEffect(() => {
    let live = true;
    const tell = (part: keyof Waiting, n: number | null) => {
      if (live) {
        setSeen((was) => told(was, slug, part, n));
      }
    };
    api.proposals(slug).then(
      (found) => {
        tell("proposals", found.filter((p) => p.status === "proposed").length);
      },
      (failure: unknown) => {
        tell("proposals", noneWithoutDatabase(failure));
      },
    );
    api.emailDraftCount(slug).then(
      (n) => {
        tell("drafts", n);
      },
      (failure: unknown) => {
        tell("drafts", noneWithoutDatabase(failure));
      },
    );
    api.chainResults(slug).then(
      (found) => {
        tell("chainResults", found.connected ? found.undecided : 0);
      },
      (failure: unknown) => {
        tell("chainResults", noneWithoutDatabase(failure));
      },
    );
    // The same read as the Lessons section: a member (403) or a server without lessons counts none waiting.
    api.lessons(slug).then(
      (found) => {
        tell("lessons", found.may_decide ? found.lessons.filter((l) => l.status === "candidate").length : 0);
      },
      (failure: unknown) => {
        tell("lessons", lessonsHidden(failure) ? 0 : null);
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  const setProposals = useCallback(
    (n: number) => {
      setSeen((was) => told(was, slug, "proposals", n));
    },
    [slug],
  );
  const setDrafts = useCallback(
    (n: number) => {
      setSeen((was) => told(was, slug, "drafts", n));
    },
    [slug],
  );
  const setChainResults = useCallback(
    (n: number) => {
      setSeen((was) => told(was, slug, "chainResults", n));
    },
    [slug],
  );
  const setLessons = useCallback(
    (n: number) => {
      setSeen((was) => told(was, slug, "lessons", n));
    },
    [slug],
  );
  const waiting: Waiting =
    seen.slug === slug
      ? { proposals: seen.proposals, drafts: seen.drafts, chainResults: seen.chainResults, lessons: seen.lessons }
      : UNKNOWN;
  return { waiting, setProposals, setDrafts, setChainResults, setLessons };
}

// The badge's number: everything known to wait (an unknown part adds nothing).
export function waitingTotal(waiting: Waiting): number {
  return (waiting.proposals ?? 0) + (waiting.drafts ?? 0) + (waiting.chainResults ?? 0) + (waiting.lessons ?? 0);
}

interface Props {
  slug: string;
  name: string;
  // Whether the workspace has a connected mailbox: the reply drafts show where it has one (or while unknown),
  // and always while any wait.
  hasMailbox: boolean | null;
  drafts: number | null;
  onProposals: (n: number) => void;
  onDrafts: (n: number) => void;
  onChainResults?: ((n: number) => void) | undefined;
  onLessons?: ((n: number) => void) | undefined;
  onSetUpNames?: (() => void) | undefined;
}

export function ProposalsTab({
  slug,
  name,
  hasMailbox,
  drafts,
  onProposals,
  onDrafts,
  onChainResults,
  onLessons,
  onSetUpNames,
}: Props) {
  const showDrafts = hasMailbox !== false || (drafts ?? 0) > 0;
  return (
    <div className="grid gap-3">
      <p className="text-[13px] text-body">
        Everything in {name} waiting for your yes or no. Each item says who made it and what it would do; nothing
        goes out until you approve it.
      </p>
      {/* Keyed by workspace, so another workspace never shows this one's items while loading. */}
      <ProposalsPanel key={`proposals-${slug}`} slug={slug} name={name} onWaiting={onProposals} />
      {showDrafts && (
        <EmailDraftsPanel
          key={`email-drafts-${slug}`}
          slug={slug}
          name={name}
          onSetUpNames={onSetUpNames}
          onWaiting={onDrafts}
        />
      )}
      <ChainResultsPanel key={`chain-results-${slug}`} slug={slug} name={name} onWaiting={onChainResults} />
      {/* What the agents learned from the Not important marks (ADR-050): owners and admins only. */}
      <LessonsSection key={`lessons-${slug}`} slug={slug} name={name} onWaiting={onLessons} />
    </div>
  );
}

// The Email tab's one line about reply drafts: they wait in Proposals now.
export function DraftsInProposals({ drafts, onOpen }: { drafts: number | null; onOpen: () => void }) {
  const words =
    drafts === null
      ? "Reply drafts wait in Proposals."
      : drafts === 0
        ? "No reply drafts waiting. When an agent drafts a reply, it waits in Proposals."
        : `${String(drafts)} ${drafts === 1 ? "reply draft" : "reply drafts"} waiting in Proposals.`;
  return (
    <p className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-line bg-panel px-4 py-3 text-[13px] text-body shadow-panel">
      <span>{words}</span>
      <button type="button" className={LINK_BUTTON} onClick={onOpen}>
        Open Proposals
      </button>
    </p>
  );
}
