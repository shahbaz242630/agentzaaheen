import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChainResult, PublishFile, PublishingPage } from "../api";
import { ChainResultsPanel } from "./ChainResultsPanel";
import { FILE, PAGE, PUBLICATION, PUBLISHER, REVIEW, SIGNED, passkey, sent, serve, type Answer } from "./publishTestKit";

const HERE = "/api/workspaces/shop/publishing";
const RESULT = `${HERE}/results/${REVIEW}`;
const AT = "2026-12-23T08:00:00Z";

function result(changes: Partial<ChainResult> = {}, decision: "accepted" | "set_aside" | "fixed" | null = "accepted"): ChainResult {
  return {
    id: REVIEW,
    kind: "chain",
    chain_id: "33333333-2222-4333-8444-555555555555",
    agent_id: null,
    task: null,
    own_version: null,
    chain_name: "Article writer",
    chain_run: "44444444-2222-4333-8444-555555555555",
    answers: [{ title: "Garden tips", body: "Water early." }],
    tainted: false,
    untrusted: false,
    round: 1,
    earlier: [],
    review: {
      verdict: "ready",
      summary: "Fine.",
      points: [],
      skipped: null,
      reason: null,
      model: null,
      cost_usd: "0",
      at: AT,
      decision,
      decided_by: decision === null ? null : "user:0f0f0f0f-0000-4000-8000-000000000001",
      decided_at: decision === null ? null : AT,
      decided_by_board: false,
      board_reason: null,
    },
    ...changes,
  };
}

function show(page: PublishingPage, one = result(), routes: Record<string, Answer[]> = {}) {
  const fetch = serve({
    "/api/workspaces/shop/chain-results": [[200, { connected: true, undecided: 0, results: [one] }]],
    [`${HERE}/read`]: [[200, page]],
    ...routes,
  });
  render(<ChainResultsPanel slug="shop" name="Corner Shop" />);
  return fetch;
}

const ready = (changes: Partial<PublishFile> = {}): Answer => [
  200,
  { ready: true, file: { ...FILE, ...changes }, code: null, says: null },
];

async function openPreview() {
  await userEvent.click(await screen.findByRole("button", { name: "Publish: Article writer" }));
}

beforeEach(() => {
  passkey();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("publishing an accepted result", () => {
  it("shows exactly the file, where it goes and every link, then opens one pull request with a passkey", async () => {
    const fetch = show(PAGE, result(), {
      [`${RESULT}/preview`]: [ready()],
      [`${RESULT}/options`]: [[200, { ready: true, options: { challenge: "x" }, code: null, says: null }]],
      [`${RESULT}/publish`]: [
        [
          200,
          {
            code: "publish.opened",
            says: PUBLICATION.says,
            pull_url: PUBLICATION.pull_url,
            publishing: { ...PAGE, publications: [PUBLICATION] },
          },
        ],
      ],
    });
    await openPreview();
    const card = await screen.findByRole("region", { name: "Publishing: Article writer" });
    expect(within(card).getByRole("heading", { name: "Check exactly what will be published" })).toHaveFocus();
    expect(card).toHaveTextContent(FILE.path);
    expect(card).toHaveTextContent("corner-shop/website (Public: anyone can read it)");
    expect(within(card).getByRole("region", { name: "The whole file" }).textContent).toBe(FILE.text);
    const links = within(card).getByRole("list", { name: "Every link in the text (1)" });
    expect(links).toHaveTextContent("https://example.com/water");
    expect(within(card).queryAllByRole("link")).toEqual([]); // a model's links are read here, never followed
    const before = within(card).getByRole("list", { name: "Before you approve" });
    expect(before).toHaveTextContent("The repository is public");
    expect(before).toHaveTextContent("may start the website's own preview build");
    expect(before).not.toHaveTextContent("outside text");
    await userEvent.click(within(card).getByRole("button", { name: "Approve and open the pull request" }));
    const link = await screen.findByRole("link", { name: /Open the pull request/ });
    expect(link).toHaveAttribute("href", PUBLICATION.pull_url);
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByText("Pull request opened")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Publish: Article writer" })).toBeNull(); // once
    expect(sent(fetch).slice(2)).toEqual([
      { path: `${RESULT}/preview`, body: {} },
      { path: `${RESULT}/options`, body: { digest: FILE.digest } },
      { path: `${RESULT}/publish`, body: { digest: FILE.digest, credential: SIGNED } },
    ]);
  });

  it("says what of the accepted result is not in the file, and nothing when it is all there", async () => {
    show(PAGE, result(), { [`${RESULT}/preview`]: [ready({ left_out: ["The source numbers in the text, such as [1]."] })] });
    await openPreview();
    const left = await screen.findByRole("list", { name: "Left out of the file, because it is only for you" });
    expect(left).toHaveTextContent("The source numbers in the text, such as [1].");
    cleanup();
    show(PAGE, result(), { [`${RESULT}/preview`]: [ready()] });
    await openPreview();
    expect(await screen.findByRole("region", { name: "The whole file" })).toBeInTheDocument();
    expect(screen.queryByText(/Left out of the file/)).toBeNull();
  });

  it("shows the source numbers that are still in the file", async () => {
    show(PAGE, result(), { [`${RESULT}/preview`]: [ready({ still_in: ["According to [1], a list"] })] });
    await openPreview();
    const still = await screen.findByRole("list", { name: "Source numbers still in the file: check if they belong there" });
    expect(still).toHaveTextContent("According to [1], a list");
  });

  it("warns plainly about outside text, an unprotected branch, and one it could not check", async () => {
    show(PAGE, result({ untrusted: null }), {
      [`${RESULT}/preview`]: [ready({ outside_text: true, public: false, protection: "none", links: [] })],
    });
    await openPreview();
    const before = await screen.findByRole("list", { name: "Before you approve" });
    expect(before).toHaveTextContent("made from outside text (web pages or tools), or we do not know that it was not");
    expect(before).toHaveTextContent("main is not protected");
    expect(before).not.toHaveTextContent("is public");
    expect(screen.getByText("No links in the text")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Publish: Article writer" })).toBeInTheDocument();
    cleanup();
    show(PAGE, result(), { [`${RESULT}/preview`]: [ready({ protection: "unknown" })] });
    await openPreview();
    expect(await screen.findByText(/could not check whether main is protected/)).toBeInTheDocument();
  });

  it("says why a result cannot be published, and signs nothing when it changed since", async () => {
    const signer = passkey();
    show(PAGE, result(), {
      [`${RESULT}/preview`]: [[200, { ready: false, file: null, code: "publish.html", says: "It holds a '<'." }], ready()],
      [`${RESULT}/options`]: [[200, { ready: false, options: null, code: "publish.changed", says: "Look again." }]],
    });
    await openPreview();
    expect(await screen.findByRole("alert")).toHaveTextContent("It holds a '<'.");
    await openPreview();
    await userEvent.click(await screen.findByRole("button", { name: "Approve and open the pull request" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Look again.");
    expect(signer.get).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Approve and open the pull request" })).toBeNull();
  });

  it("says a refusal that came after signing, and a server that did not answer", async () => {
    show(PAGE, result(), {
      [`${RESULT}/preview`]: [ready()],
      [`${RESULT}/options`]: [[200, { ready: true, options: {}, code: null, says: null }]],
      [`${RESULT}/publish`]: [
        [200, { code: "publish.stop_all", says: "STOP ALL is on.", pull_url: null, publishing: PAGE }],
      ],
    });
    await openPreview();
    await userEvent.click(await screen.findByRole("button", { name: "Approve and open the pull request" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("STOP ALL is on.");
    cleanup();
    show(PAGE, result(), { [`${RESULT}/preview`]: [[503, { detail: "publishing.store_unavailable" }]] });
    await openPreview();
    expect(await screen.findByRole("alert")).toHaveTextContent("The database did not answer");
  });

  it("offers a look at GitHub while it is not clear, and Publish again only after a failure", async () => {
    const maybe = { ...PUBLICATION, state: "maybe" as const, says: "GitHub gave no clear answer.", pull_url: null, finished_at: null };
    const failed = { ...maybe, state: "failed" as const, says: "It never reached GitHub.", finished_at: AT };
    const fetch = show({ ...PAGE, publications: [maybe] }, result(), {
      [`${HERE}/check`]: [
        [200, { says: "It is too early to tell.", publishing: { ...PAGE, publications: [maybe] } }],
        [200, { says: "Looked on GitHub.", publishing: { ...PAGE, publications: [failed] } }],
      ],
    });
    expect(await screen.findByText("Checking on GitHub")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Publish: Article writer" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Check on GitHub now" }));
    expect(await screen.findByText("It is too early to tell.")).toBeInTheDocument(); // it always says something
    expect(screen.queryByRole("button", { name: /close this one/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Check on GitHub now" }));
    expect(await screen.findByText("It never reached GitHub.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Publish: Article writer" })).toBeInTheDocument();
    expect(sent(fetch).at(-1)?.path).toBe(`${HERE}/check`);
  });

  it("closes one that stayed unclear with a passkey, naming our branch to look for first", async () => {
    const maybe = { ...PUBLICATION, state: "maybe" as const, pull_url: null, finished_at: null, may_close: true };
    const closed = { ...maybe, state: "failed" as const, code: "publish.closed_by_a_person", says: "Closed by a person.", may_close: false };
    const one = `${HERE}/publications/${PUBLICATION.id}/close`;
    const fetch = show({ ...PAGE, publications: [maybe] }, result(), {
      [`${one}/options`]: [
        [200, { ready: false, options: null, code: "publish.too_soon_to_close", says: "Wait a little." }],
        [200, { ready: true, options: {}, code: null, says: null }],
      ],
      [one]: [[200, { code: closed.code, says: closed.says, pull_url: null, publishing: { ...PAGE, publications: [closed] } }]],
    });
    expect(await screen.findByText(PUBLICATION.branch)).toBeInTheDocument();
    expect(screen.getByText(/You have to look on GitHub first/)).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "I checked GitHub: close this one" });
    await userEvent.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent("Wait a little.");
    await userEvent.click(button);
    expect(await screen.findByText("Closed by a person.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Publish: Article writer" })).toBeInTheDocument();
    expect(sent(fetch).at(-1)).toEqual({ path: one, body: { credential: SIGNED } });
  });

  it.each<[string, Answer]>([
    ["the connection was lost", "no answer"],
    ["the server failed", [502, {}]],
    ["the answer made no sense", [200, { odd: true }]],
  ])("says it does not know yet when %s after signing, and never says try again", async (_, answer) => {
    const fetch = show(PAGE, result(), {
      [`${HERE}/read`]: [[200, PAGE], [200, PAGE], [200, { ...PAGE, publications: [PUBLICATION] }]],
      [`${RESULT}/preview`]: [ready()],
      [`${RESULT}/options`]: [[200, { ready: true, options: {}, code: null, says: null }]],
      [`${RESULT}/publish`]: [answer],
    });
    await openPreview();
    await userEvent.click(await screen.findByRole("button", { name: "Approve and open the pull request" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("we do not know yet whether this was published");
    expect(alert).not.toHaveTextContent(/try again/i);
    expect(sent(fetch).filter((s) => s.path === `${HERE}/read`)).toHaveLength(2); // read again by itself
    expect(screen.queryByRole("button", { name: "Publish: Article writer" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Look again" }));
    expect(await screen.findByRole("link", { name: /Open the pull request/ })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each([
    ["never published before", PAGE],
    ["failed before", { ...PAGE, publications: [{ ...PUBLICATION, state: "failed" as const, pull_url: null }] }],
  ])("offers Publish again only once a later look found nothing written down (%s)", async (_, page) => {
    show(page, result(), {
      [`${HERE}/read`]: [[200, page], [200, page], [200, page]],
      [`${RESULT}/preview`]: [ready()],
      [`${RESULT}/options`]: [[200, { ready: true, options: {}, code: null, says: null }]],
      [`${RESULT}/publish`]: ["no answer"],
    });
    await openPreview();
    await userEvent.click(await screen.findByRole("button", { name: "Approve and open the pull request" }));
    const look = await screen.findByRole("button", { name: "Look again" });
    expect(await screen.findByText(/we do not know yet/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Publish: Article writer" })).toBeNull();
    await userEvent.click(look);
    expect(await screen.findByText(/Nothing is written down yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Publish: Article writer" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Look again" })); // a second look says so too
    expect(await screen.findByText(/Nothing is written down yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Look again" })).toBeInTheDocument();
  });

  it("tells of a pull request opened after its publication had ended, with its link", async () => {
    const closed = { ...PUBLICATION, state: "failed" as const, code: "publish.closed_by_a_person", says: "Closed.", pull_url: null };
    show(PAGE, result(), {
      [`${RESULT}/preview`]: [ready()],
      [`${RESULT}/options`]: [[200, { ready: true, options: {}, code: null, says: null }]],
      [`${RESULT}/publish`]: [
        [
          200,
          {
            code: "publish.opened_late",
            says: "A pull request was opened on GitHub, but only after it ended.",
            pull_url: PUBLICATION.pull_url,
            publishing: { ...PAGE, publications: [closed] },
          },
        ],
      ],
    });
    await openPreview();
    await userEvent.click(await screen.findByRole("button", { name: "Approve and open the pull request" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("only after it ended");
    expect(screen.getByRole("link", { name: /Look at that pull request/ })).toHaveAttribute("href", PUBLICATION.pull_url);
  });

  it("knows nothing was published when the server refused the request itself", async () => {
    show(PAGE, result(), {
      [`${RESULT}/preview`]: [ready({ names: ["example.com", "Node.js"] })],
      [`${RESULT}/options`]: [[200, { ready: true, options: {}, code: null, says: null }]],
      [`${RESULT}/publish`]: [[403, {}]],
    });
    await openPreview();
    const names = await screen.findByRole("list", { name: "Names some sites turn into links" });
    expect(names).toHaveTextContent("example.comNode.js");
    expect(screen.getByRole("list", { name: "Every link in the text (1)" })).not.toHaveTextContent("Node.js");
    expect(screen.getByText(/there may be others in the text/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Approve and open the pull request" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That did not work");
    expect(screen.queryByRole("button", { name: "Look again" })).toBeNull();
  });

  it("points to the set-up instead of the button when the project has no publisher", async () => {
    for (const publisher of [null, { ...PUBLISHER, connected: false }]) {
      show({ ...PAGE, publisher });
      expect(await screen.findByText(/set it up under Customize, Project connections, GitHub publishing/)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Publish: Article writer" })).toBeNull();
      cleanup();
    }
  });

  it("never offers a result that may hold customer data", async () => {
    show(PAGE, result({ tainted: true }));
    expect(await screen.findByText(/may hold customer data, so it can never be published/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Publish: Article writer" })).toBeNull();
  });

  it("shows a member where it went but offers nothing", async () => {
    show({ ...PAGE, may_publish: false, publications: [PUBLICATION] });
    expect(await screen.findByRole("link", { name: /Open the pull request/ })).toBeInTheDocument();
    cleanup();
    const fetch = show({ ...PAGE, may_publish: false });
    await screen.findByText("Article writer");
    await vi.waitFor(() => {
      expect(sent(fetch)).toHaveLength(2);
    });
    expect(screen.queryByRole("region", { name: "Publishing: Article writer" })).toBeNull();
  });

  it("asks nothing about publishing while no result is accepted, and hides it where it is not available", async () => {
    for (const decision of [null, "set_aside"] as const) {
      const fetch = show(PAGE, result({}, decision));
      await screen.findByText("Article writer");
      expect(sent(fetch).map((s) => s.path)).toEqual(["/api/workspaces/shop/chain-results"]);
      cleanup();
    }
    show({ ...PAGE, available: false }, result({}, "fixed"));
    await screen.findByText("Article writer");
    expect(screen.queryByRole("button", { name: "Publish: Article writer" })).toBeNull();
  });
});
