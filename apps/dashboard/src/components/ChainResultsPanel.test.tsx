import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ChainResult, ChainResults, ReviewOut } from "../api";
import { ChainResultsPanel, decisionWords } from "./ChainResultsPanel";

// Made-up chains, answers and reviews only.
const ID = "11111111-2222-4333-8444-555555555555";
const OTHER = "22222222-2222-4333-8444-555555555555";
const CHAIN = "33333333-2222-4333-8444-555555555555";
const RUN = "44444444-2222-4333-8444-555555555555";
const DECIDE = `/api/workspaces/eva/chain-results/${ID}/decide`;
const minutesAgo = (m: number) => new Date(Date.now() - m * 60_000).toISOString();

const REVIEW: ReviewOut = {
  verdict: "needs_changes",
  summary: "Mostly fine, but <b>one date</b> looks wrong.",
  points: ["Check the date in story two.", "<i>Shorten</i> the last paragraph."],
  skipped: null,
  reason: null,
  model: "claude-sonnet-5-5",
  cost_usd: "0.0123",
  at: minutesAgo(5),
  decision: null,
  decided_by: null,
  decided_at: null,
  decided_by_board: false,
  board_reason: null,
};
const RESULT: ChainResult = {
  id: ID,
  kind: "chain",
  chain_id: CHAIN,
  agent_id: null,
  task: null,
  own_version: null,
  chain_name: "Morning news",
  chain_run: RUN,
  answers: [
    { title: "Garden tips", body: "Water early.\n<script>alert(1)</script>" },
    { title: "Weather", body: "Sunny all week." },
  ],
  tainted: true,
  untrusted: null,
  review: REVIEW,
  round: 1,
  earlier: [],
};
const NOT_REVIEWED: ChainResult = {
  ...RESULT,
  id: OTHER,
  chain_name: "Weekly digest",
  answers: [],
  tainted: false,
  review: {
    ...REVIEW,
    verdict: null,
    summary: null,
    points: [],
    skipped: "review.no_model",
    reason: "Not reviewed: no Claude key is saved for the Board reviewer.",
    model: null,
    cost_usd: "0",
  },
};
const list = (...results: ChainResult[]): ChainResults => ({
  connected: true,
  undecided: results.filter((r) => r.review.decision === null).length,
  results,
});

type Route = [status: number, body: unknown];

// A pretend server: a GET answers the list as it stands; each POST answers the next reply queued for its path.
function serve(start: ChainResults, replies: Record<string, Route[]> = {}) {
  let now = start;
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    if (init?.method !== "POST") return Promise.resolve(new Response(JSON.stringify(now), { status: 200 }));
    const [status, body] = replies[path]?.shift() ?? [404, { detail: "nope" }];
    if (status === 200) now = body as ChainResults;
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function posts(fetch: ReturnType<typeof serve>) {
  return (fetch.mock.calls as unknown as [string, RequestInit | undefined][])
    // Reading what may be published is a POST too, but changes nothing.
    .filter(([path, init]) => init?.method === "POST" && !path.endsWith("/publishing/read"))
    .map(([path, init]) => ({ path, body: JSON.parse(init?.body as string) as Record<string, unknown> }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the Chain results panel", () => {
  it("shows a long point whole, also one with a very long word", async () => {
    const long = `${"Say which week the count is from. ".repeat(13)}${"x".repeat(58)}`;
    expect(long).toHaveLength(500);
    serve(list({ ...RESULT, review: { ...RESULT.review, points: [long] } }));
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    const points = await screen.findByRole("list", { name: "The reviewer's points" });
    expect(within(points).getByRole("listitem")).toHaveTextContent(long);
    expect(points).toHaveClass("wrap-anywhere");
  });

  it("shows each result with the reviewer's note: verdict, summary and points, all as plain text", async () => {
    serve(list(RESULT));
    const { container } = render(<ChainResultsPanel slug="eva" name="Eva" />);
    const panel = await screen.findByRole("region", { name: "Results" });
    expect(await within(panel).findByText("Morning news")).toBeInTheDocument();
    expect(within(panel).getByText("1 waiting")).toBeInTheDocument();
    expect(within(panel).getByText("May hold customer data")).toBeInTheDocument();
    const note = within(panel).getByRole("region", { name: "Board reviewer's note on Morning news" });
    expect(within(note).getByText("Needs changes")).toBeInTheDocument();
    expect(within(note).getByText("Mostly fine, but <b>one date</b> looks wrong.")).toBeInTheDocument();
    const points = within(note).getByRole("list", { name: "The reviewer's points" });
    expect(within(points).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Check the date in story two.",
      "<i>Shorten</i> the last paragraph.",
    ]);
    expect(note).toHaveTextContent("advice only");
    // The result: the answers' titles and bodies, plain text too.
    expect(within(panel).getByText("The result (2 answers)")).toBeInTheDocument();
    expect(within(panel).getByText("Garden tips")).toBeInTheDocument();
    expect(within(panel).getByText(/<script>alert\(1\)<\/script>/)).toBeInTheDocument();
    expect(container.querySelector("b, i, script")).toBeNull();
    // The reviewer never approves anything: the copy says so.
    expect(panel).not.toHaveTextContent(/approved/i);
  });

  it("shows a scheduled agent's result with its task, and one the Board finished itself", async () => {
    const own = { title: "Final post", body: "Water <b>early</b>.", finished: true, refused: null, reason: null, is_final: true, read_outside: true };
    const fixed: ChainResult = {
      ...RESULT,
      kind: "agent",
      chain_id: null,
      agent_id: CHAIN,
      chain_name: "Article writer",
      task: "Write today's post.",
      own_version: own,
      review: {
        ...REVIEW,
        decision: "fixed",
        decided_by: "system:board",
        decided_at: minutesAgo(1),
        decided_by_board: true,
        board_reason: "The Board wrote the final version itself.",
      },
      round: 3,
    };
    serve(list(fixed));
    const { container } = render(<ChainResultsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Scheduled agent")).toBeInTheDocument();
    expect(screen.getByText("Task: Write today's post.")).toBeInTheDocument();
    expect(screen.getByText("Finished by the Board")).toBeInTheDocument();
    const version = screen.getByRole("region", { name: "The Board's own version" });
    expect(version).toHaveTextContent("The final result, written by the Board");
    expect(within(version).getByText("Water <b>early</b>.")).toBeInTheDocument();
    expect(version).not.toHaveTextContent("Accepting");
    expect(version).toHaveTextContent("Made from outside text (web pages or tools): treat it as untrusted when you reuse it.");
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByText("The agent's last result (2 answers)")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Accept/ })).not.toBeInTheDocument();
  });

  it.each([
    [true, "Accepting this result means the Board's version."],
    [false, "Accepting this result means the agent's version, not this one."],
  ])("says why a person decides on the Board's version, and which one Accept takes (%s)", async (is_final, words) => {
    const own = { title: "Final post", body: "Water early.", finished: true, refused: "board.x", reason: "It read the web.", is_final, read_outside: false };
    serve(list({ ...RESULT, kind: "agent", chain_id: null, agent_id: CHAIN, answers: [], own_version: own }));
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    const version = await screen.findByRole("region", { name: "The Board's own version" });
    expect(version).toHaveTextContent("A person decides: It read the web.");
    expect(version).toHaveTextContent(words);
    expect(version).not.toHaveTextContent("Made from outside text");
    expect(screen.getByRole("button", { name: "Accept: Morning news" })).toBeEnabled();
    expect(screen.getByText("The agent gave no answers.")).toBeInTheDocument();
  });

  it("says when the Board's own version was cut off", async () => {
    const own = { title: null, body: null, finished: false, refused: null, reason: null, is_final: false, read_outside: true };
    serve(list({ ...RESULT, kind: "agent", own_version: own }));
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/was cut off\. It does not try again\./)).toBeInTheDocument();
  });

  it("shows bold in the answers and the reviewer's words as bold, not stars", async () => {
    const review = { ...RESULT.review, summary: "A **clear** post.", points: ["Fix the **title**."] };
    serve(list({ ...RESULT, review, answers: [{ title: "Post", body: "Water **early**." }] }));
    const { container } = render(<ChainResultsPanel slug="eva" name="Eva" />);
    for (const word of ["clear", "title", "early"]) {
      expect((await screen.findByText(word)).tagName).toBe("STRONG");
    }
    expect(container).not.toHaveTextContent("**");
  });

  it("shows our own words when a result was not reviewed", async () => {
    serve(list(NOT_REVIEWED));
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    const note = await screen.findByRole("region", { name: "Board reviewer's note on Weekly digest" });
    expect(within(note).getByText("Not reviewed: no Claude key is saved for the Board reviewer.")).toBeInTheDocument();
    expect(within(note).queryByRole("list")).not.toBeInTheDocument();
    expect(screen.getByText("The last step gave no answers.")).toBeInTheDocument();
    expect(screen.queryByText("May hold customer data")).not.toBeInTheDocument();
  });

  it("Accept sends the decision with no passkey and shows the new state", async () => {
    const accepted = {
      ...RESULT,
      review: { ...REVIEW, decision: "accepted" as const, decided_by: "user:00000000-0000-4000-8000-000000000001", decided_at: minutesAgo(0) },
    };
    const fetch = serve(list(RESULT, NOT_REVIEWED), { [DECIDE]: [[200, list(accepted, NOT_REVIEWED)]] });
    const onWaiting = vi.fn();
    render(<ChainResultsPanel slug="eva" name="Eva" onWaiting={onWaiting} />);
    await waitFor(() => {
      expect(onWaiting).toHaveBeenLastCalledWith(2);
    });
    await userEvent.click(await screen.findByRole("button", { name: "Accept: Morning news" }));
    expect(posts(fetch)).toEqual([{ path: DECIDE, body: { decision: "accepted" } }]);
    expect(await screen.findByRole("status")).toHaveTextContent("Accepted Morning news's result.");
    expect(screen.getByText("Accepted · just now by an owner or admin")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Accept: Morning news" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Accept: Weekly digest" })).toBeInTheDocument();
    await waitFor(() => {
      expect(onWaiting).toHaveBeenLastCalledWith(1);
    });
  });

  it("Set aside sends that decision", async () => {
    const aside = { ...RESULT, review: { ...REVIEW, decision: "set_aside" as const, decided_by: "user:x", decided_at: minutesAgo(0) } };
    const fetch = serve(list(RESULT), { [DECIDE]: [[200, list(aside)]] });
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Set aside: Morning news" }));
    expect(posts(fetch)).toEqual([{ path: DECIDE, body: { decision: "set_aside" } }]);
    expect(await screen.findByText("Set aside · just now by an owner or admin")).toBeInTheDocument();
    expect(screen.getByText("0 waiting")).toBeInTheDocument();
  });

  it("says a refusal in plain words and reads the list again", async () => {
    const fetch = serve(list(RESULT), { [DECIDE]: [[409, { detail: "chain_result.not_allowed" }]] });
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Accept: Morning news" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "You can read results here, but only an owner or admin can accept one or set it aside.",
    );
    await waitFor(() => {
      expect(fetch.mock.calls.filter(([, init]) => init?.method !== "POST")).toHaveLength(2);
    });
  });

  it("says an already-decided result in words, and an unknown code itself", async () => {
    serve(list(RESULT), {
      [DECIDE]: [
        [409, { detail: "chain_result.decided" }],
        [409, { detail: "chain_result.something_new" }],
      ],
    });
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Accept: Morning news" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That result was already decided.");
    await userEvent.click(screen.getByRole("button", { name: "Accept: Morning news" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That did not work (chain_result.something_new).");
  });

  it("marks a result the Board accepted, with its reason, and no buttons", async () => {
    const byBoard: ChainResult = {
      ...RESULT,
      tainted: false,
      untrusted: true,
      review: {
        ...REVIEW,
        verdict: "ready",
        points: [],
        decision: "accepted",
        decided_by: "board",
        decided_at: minutesAgo(0),
        decided_by_board: true,
        board_reason: "Ready with no points, <b>no customer data</b>, every check passed.",
      },
    };
    serve(list(byBoard));
    const { container } = render(<ChainResultsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Accepted by the Board")).toBeInTheDocument();
    expect(screen.getByText("Ready with no points, <b>no customer data</b>, every check passed.")).toBeInTheDocument();
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByText("Read outside text (web): treat it as untrusted when you reuse it.")).toBeInTheDocument();
    expect(screen.getByText("Accepted · just now by the Board")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Accept: Morning news" })).not.toBeInTheDocument();
  });

  const sent: ReviewOut = {
    ...REVIEW,
    decision: "sent_back",
    decided_by: "system:board",
    decided_at: minutesAgo(3),
    decided_by_board: true,
    board_reason: "The reviewer said it needs changes, so its agent does the last step again.",
  };

  it("shows a result the Board sent back as being fixed, with why and nothing to decide", async () => {
    serve(list({ ...RESULT, tainted: false, review: sent }));
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText("Sent back by the Board: being fixed")).toBeInTheDocument();
    expect(screen.queryByText("Accepted by the Board")).not.toBeInTheDocument();
    expect(screen.getByText(/its agent does the last step again/)).toBeInTheDocument();
    expect(screen.getByText("Check the date in story two.")).toBeInTheDocument();
    expect(screen.getByText("Sent back · 3 min ago by the Board")).toBeInTheDocument();
    expect(screen.getByText("0 waiting")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Morning news/ })).not.toBeInTheDocument();
  });

  it("shows the newest result first, then each round sent back and why, as plain text", async () => {
    const newest: ChainResult = {
      ...RESULT,
      round: 3,
      answers: [{ title: "Third try", body: "Newest words." }],
      review: { ...REVIEW, points: ["Still one date to check."] },
      earlier: [
        { round: 2, answers: [{ title: "Second try", body: "Better words." }], review: { ...sent, points: ["Add a source."] } },
        { round: 1, answers: [], review: { ...sent, points: ["<b>Shorten</b> it."] } },
      ],
    };
    serve(list(newest));
    const { container } = render(<ChainResultsPanel slug="eva" name="Eva" />);
    const rounds = await screen.findByRole("region", { name: "Sent back before: Morning news" });
    expect(within(rounds).getAllByText(/^Round \d: sent back by the Board/).map((r) => r.textContent.slice(0, 7))).toEqual([
      "Round 2",
      "Round 1",
    ]);
    expect(within(rounds).getByText("Add a source.")).toBeInTheDocument();
    expect(within(rounds).getByText("Better words.")).toBeInTheDocument();
    expect(within(rounds).getByText("<b>Shorten</b> it.")).toBeInTheDocument();
    expect(within(rounds).queryByText("Newest words.")).not.toBeInTheDocument();
    expect(container.querySelector("b")).toBeNull();
    const text = container.textContent;
    expect(text.indexOf("Newest words.")).toBeLessThan(text.indexOf("Better words."));
    // One run, one result: one Accept button, for the newest round.
    expect(screen.getAllByRole("button", { name: "Accept: Morning news" })).toHaveLength(1);
  });

  it("reads an older result without the Board's fields and shows neither mark", async () => {
    const older = JSON.parse(JSON.stringify(RESULT)) as Record<string, unknown> & { review: Record<string, unknown> };
    delete older.untrusted;
    delete older.round;
    delete older.earlier;
    delete older.review.decided_by_board;
    delete older.review.board_reason;
    serve({ connected: true, undecided: 1, results: [older] } as unknown as ChainResults);
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("button", { name: "Accept: Morning news" })).toBeInTheDocument();
    expect(screen.queryByText("Accepted by the Board")).not.toBeInTheDocument();
    expect(screen.queryByText(/treat it as untrusted/)).not.toBeInTheDocument();
  });

  it("says when there are no results yet", async () => {
    serve(list());
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/No results yet\./)).toBeInTheDocument();
  });

  it("shows nothing without the database", async () => {
    const fetch = serve({ connected: false, undecided: 0, results: [] });
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    await waitFor(() => {
      expect(fetch).toHaveBeenCalled();
    });
    await waitFor(() => {
      expect(screen.queryByRole("region", { name: "Results" })).not.toBeInTheDocument();
    });
  });

  it("says a failed read in words", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(JSON.stringify({ detail: "chain_result.store_unavailable" }), { status: 503 }))),
    );
    render(<ChainResultsPanel slug="eva" name="Eva" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("The database did not answer. Is it running?");
  });
});

describe("decisionWords", () => {
  it("says the decision, when and by whom, or nothing while undecided", () => {
    const now = new Date("2026-12-18T10:00:00Z");
    expect(decisionWords(REVIEW, now)).toBeNull();
    expect(
      decisionWords({ ...REVIEW, decision: "accepted", decided_by: "user:abc", decided_at: "2026-12-18T09:55:00Z" }, now),
    ).toBe("Accepted · 5 min ago by an owner or admin");
    expect(decisionWords({ ...REVIEW, decision: "set_aside", decided_by: null, decided_at: null }, now)).toBe("Set aside");
  });
});
