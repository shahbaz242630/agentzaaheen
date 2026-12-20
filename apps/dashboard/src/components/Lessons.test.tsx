import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, type Lesson, type Lessons } from "../api";
import { LearnedPanel, LessonsSection, NOTHING_LEARNED, evidenceWords } from "./Lessons";

// Made-up lessons and emails only (example.com).
const ID = "11111111-2222-4333-8444-555555555555";
const OTHER = "22222222-2222-4333-8444-555555555555";
const BASE = "/api/workspaces/eva/lessons";
const LESSON: Lesson = {
  id: ID,
  kind: "email.not_important",
  text: "Emails sorted as Newsletter, from the same sender domain and mailing list, were marked Not important 5 times on 3 days.",
  status: "candidate",
  trust: "trusted",
  evidence: 5,
  days: 3,
  emails: 7,
  used: 0,
  helped: 0,
  contradicted: 0,
  retire_suggested: false,
  category: "Newsletter",
  rule_ids: ["newsletter.list_id"],
  sender_domain: "news.example.com",
  list_id: "<b>weekly</b>.news.example.com",
  proposed_at: "2026-12-19T08:00:00Z",
  decided_by: null,
  decided_at: null,
};
const ACTIVE: Lesson = { ...LESSON, id: OTHER, status: "active", used: 4, helped: 3, contradicted: 1 };
const page = (lessons: Lesson[], may_decide = true): Lessons => ({ may_decide, lessons });

type Route = [status: number, body: unknown];

// A pretend server: each path answers the next reply queued for it (the last one again once they run out).
function serve(replies: Record<string, Route[]>) {
  const fetch = vi.fn((path: string) => {
    const queue = replies[path];
    const [status, body] = (queue && queue.length > 1 ? queue.shift() : queue?.[0]) ?? [500, {}];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function bodyOf(fetch: ReturnType<typeof serve>, path: string): unknown {
  const call = (fetch.mock.calls as unknown as [string, RequestInit | undefined][]).find(([p]) => p === path);
  return call?.[1]?.body === undefined ? undefined : JSON.parse(call[1].body as string);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("evidenceWords", () => {
  it("counts clicks and days in plain words", () => {
    expect(evidenceWords({ evidence: 5, days: 3 })).toBe("5 clicks on 3 days");
    expect(evidenceWords({ evidence: 1, days: 1 })).toBe("1 click on 1 day");
  });
});

describe("the Proposals tab's Lessons section", () => {
  it("shows a candidate's sentence, counts and facts as plain text", async () => {
    serve({ [`${BASE}/read`]: [[200, page([LESSON, ACTIVE])]] });
    render(<LessonsSection slug="eva" name="Eva" />);
    const list = await screen.findByRole("list", { name: "Lessons waiting" });
    expect(within(list).getByText(LESSON.text)).toBeInTheDocument();
    expect(screen.getByText(/5 clicks on 3 days · 7 emails marked/)).toBeInTheDocument();
    expect(screen.getByText("Sender domain: news.example.com")).toBeInTheDocument();
    // Someone else's words stay text: no markup is made from them.
    expect(screen.getByText("Mailing list: <b>weekly</b>.news.example.com")).toBeInTheDocument();
    expect(document.querySelector("b")).toBeNull();
    // Only the candidate waits here; the active one lives on the project page.
    expect(screen.getByText("1 waiting")).toBeInTheDocument();
  });

  it("shows nothing to a member (403) or when the person may not decide", async () => {
    serve({ [`${BASE}/read`]: [[403, { detail: "lesson.not_allowed" }]] });
    const { container } = render(<LessonsSection slug="eva" name="Eva" />);
    await waitFor(() => {
      expect(container).toBeEmptyDOMElement();
    });
    cleanup();
    serve({ [`${BASE}/read`]: [[200, page([LESSON], false)]] });
    const again = render(<LessonsSection slug="eva" name="Eva" />);
    await waitFor(() => {
      expect(again.container).toBeEmptyDOMElement();
    });
  });

  it("says so when no lesson waits", async () => {
    serve({ [`${BASE}/read`]: [[200, page([ACTIVE])]] });
    render(<LessonsSection slug="eva" name="Eva" />);
    expect(await screen.findByText(/No lessons waiting/)).toBeInTheDocument();
  });

  it("accepts a candidate with its words kept (text null)", async () => {
    const fetch = serve({
      [`${BASE}/read`]: [[200, page([LESSON])]],
      [`${BASE}/${ID}/accept`]: [[200, { ...LESSON, status: "active" }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Accept: ${LESSON.text}` }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Accepted\. .*Nothing is marked by itself\./);
    expect(bodyOf(fetch, `${BASE}/${ID}/accept`)).toEqual({ text: null });
    expect(screen.queryByRole("list", { name: "Lessons waiting" })).not.toBeInTheDocument();
  });

  it("edits the words (300 at most, with a counter) and sends them on accept", async () => {
    const fetch = serve({
      [`${BASE}/read`]: [[200, page([LESSON])]],
      [`${BASE}/${ID}/accept`]: [[200, { ...LESSON, status: "active", text: "Weekly newsletters can wait." }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Edit: ${LESSON.text}` }));
    const box = screen.getByLabelText("The lesson in your own words");
    expect(box).toHaveAttribute("maxLength", "300");
    await userEvent.clear(box);
    await userEvent.type(box, "Weekly newsletters can wait.");
    expect(screen.getByText(/28 \/ 300 characters/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save and accept" }));
    await screen.findByRole("status");
    expect(bodyOf(fetch, `${BASE}/${ID}/accept`)).toEqual({ text: "Weekly newsletters can wait." });
  });

  it("says in plain words when edited text is refused, and keeps the box open", async () => {
    serve({
      [`${BASE}/read`]: [[200, page([LESSON])]],
      [`${BASE}/${ID}/accept`]: [[422, { detail: "lesson.text_refused" }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Edit: ${LESSON.text}` }));
    await userEvent.type(screen.getByLabelText("The lesson in your own words"), " See www.example.com");
    await userEvent.click(screen.getByRole("button", { name: "Save and accept" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Those words were not accepted. Keep them under 300 characters, with no web links and no customer names.",
    );
    expect(screen.getByLabelText("The lesson in your own words")).toBeInTheDocument();
  });

  it("explains when the marks behind it were taken back, and reads the list again", async () => {
    const fetch = serve({
      [`${BASE}/read`]: [
        [200, page([LESSON])],
        [200, page([])],
      ],
      [`${BASE}/${ID}/accept`]: [[409, { detail: "lesson.evidence_gone" }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Accept: ${LESSON.text}` }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/marks behind this lesson were taken back/);
    await waitFor(() => {
      expect(fetch.mock.calls.filter(([p]) => p === `${BASE}/read`)).toHaveLength(2);
    });
    expect(await screen.findByText(/No lessons waiting/)).toBeInTheDocument();
  });

  it("sets a candidate aside", async () => {
    serve({
      [`${BASE}/read`]: [[200, page([LESSON])]],
      [`${BASE}/${ID}/set-aside`]: [[200, { ...LESSON, status: "set_aside" }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Set aside: ${LESSON.text}` }));
    expect(await screen.findByRole("status")).toHaveTextContent("Set aside. Your agents will not suggest this pattern again.");
  });

  it("opens the marked emails behind it as plain text, and says when text was blanked", async () => {
    const fetch = serve({
      [`${BASE}/read`]: [[200, page([LESSON])]],
      [`${BASE}/${ID}/evidence/read`]: [
        [
          200,
          {
            items: [
              {
                message_id: "00000000-0000-4000-8000-00000000e001",
                received_at: "2026-12-10T08:00:00Z",
                sender: "news@news.example.com",
                subject: "<i>This week</i> in gardening",
                marked_at: "2026-12-10T09:00:00Z",
                body_gone: false,
              },
              {
                message_id: "00000000-0000-4000-8000-00000000e002",
                received_at: "2026-11-01T08:00:00Z",
                sender: "news@news.example.com",
                subject: "Autumn issue",
                marked_at: "2026-11-01T09:00:00Z",
                body_gone: true,
              },
            ],
          },
        ],
      ],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByText("See the emails"));
    const emails = await screen.findByRole("list", { name: "The marked emails" });
    expect(within(emails).getByText("<i>This week</i> in gardening")).toBeInTheDocument();
    expect(document.querySelector("i")).toBeNull();
    expect(within(emails).getByText(/text blanked after 30 days/)).toBeInTheDocument();
    expect(within(emails).getAllByText(/text blanked/)).toHaveLength(1);
    // Read once, however often the fold opens.
    await userEvent.click(screen.getByText("See the emails"));
    await userEvent.click(screen.getByText("See the emails"));
    expect(fetch.mock.calls.filter(([p]) => p === `${BASE}/${ID}/evidence/read`)).toHaveLength(1);
  });
});

describe("the project page's What your agents learned card", () => {
  it("shows the empty state when nothing is active or off", async () => {
    serve({ [`${BASE}/read`]: [[200, page([LESSON])]] });
    render(<LearnedPanel slug="eva" />);
    expect(await screen.findByText(NOTHING_LEARNED)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "What your agents learned" })).toBeInTheDocument();
  });

  it("is not there for a member", async () => {
    serve({ [`${BASE}/read`]: [[403, { detail: "lesson.not_allowed" }]] });
    const { container } = render(<LearnedPanel slug="eva" />);
    await waitFor(() => {
      expect(container).toBeEmptyDOMElement();
    });
  });

  it("lists active and off lessons with used and helped, and a Retire? badge", async () => {
    const off: Lesson = { ...ACTIVE, id: "33333333-2222-4333-8444-555555555555", status: "off", text: "Off lesson.", retire_suggested: true };
    serve({ [`${BASE}/read`]: [[200, page([LESSON, ACTIVE, off])]] });
    render(<LearnedPanel slug="eva" />);
    const list = await screen.findByRole("list", { name: "Lessons your agents use" });
    expect(within(list).getAllByText(/^(On|Off)$/)).toHaveLength(2);
    expect(within(list).getAllByText(/Suggested 4 times · helped 3 times/)).toHaveLength(2);
    expect(within(list).getByText("Retire?")).toBeInTheDocument();
    expect(within(list).getAllByText("Sorted as: Newsletter")).toHaveLength(2);
    expect(screen.getByRole("button", { name: `Switch off: ${ACTIVE.text}` })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Switch on: Off lesson." })).toBeInTheDocument();
    expect(screen.getByText("2 lessons")).toBeInTheDocument();
  });

  it("switches a lesson off and on", async () => {
    serve({
      [`${BASE}/read`]: [[200, page([ACTIVE])]],
      [`${BASE}/${OTHER}/switch-off`]: [[200, { ...ACTIVE, status: "off" }]],
      [`${BASE}/${OTHER}/switch-on`]: [[200, ACTIVE]],
    });
    render(<LearnedPanel slug="eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Switch off: ${ACTIVE.text}` }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Switched off/);
    await userEvent.click(screen.getByRole("button", { name: `Switch on: ${ACTIVE.text}` }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Switched on/);
  });

  it("says why switching on was refused when the marks are gone", async () => {
    serve({
      [`${BASE}/read`]: [[200, page([{ ...ACTIVE, status: "off" }])]],
      [`${BASE}/${OTHER}/switch-on`]: [[409, { detail: "lesson.evidence_gone" }]],
    });
    render(<LearnedPanel slug="eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Switch on: ${ACTIVE.text}` }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/taken back/);
  });

  it("deletes only after an inline confirm, and Keep it cancels", async () => {
    const fetch = serve({
      [`${BASE}/read`]: [[200, page([ACTIVE])]],
      [`${BASE}/${OTHER}/delete`]: [[200, { deleted: true }]],
    });
    const confirm = vi.spyOn(window, "confirm");
    render(<LearnedPanel slug="eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Delete: ${ACTIVE.text}` }));
    expect(screen.getByRole("group", { name: "Delete this lesson?" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
    expect(fetch.mock.calls.some(([p]) => p === `${BASE}/${OTHER}/delete`)).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: `Delete: ${ACTIVE.text}` }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, delete it" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Deleted/);
    expect(await screen.findByText(NOTHING_LEARNED)).toBeInTheDocument();
    expect(confirm).not.toHaveBeenCalled();
  });

  it("exports the lessons as a downloaded file with the server's name", async () => {
    const fetch = vi.fn((path: string) => {
      if (path === `${BASE}/read`) return Promise.resolve(new Response(JSON.stringify(page([ACTIVE])), { status: 200 }));
      return Promise.resolve(
        new Response(JSON.stringify({ exported_at: "2026-12-20T10:00:00Z", workspace: "eva", lessons: [ACTIVE] }), {
          status: 200,
          headers: { "Content-Disposition": 'attachment; filename="lessons-eva-2026-12-20.json"' },
        }),
      );
    });
    vi.stubGlobal("fetch", fetch);
    const made = vi.fn(() => "blob:made-up");
    const revoked = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: made, revokeObjectURL: revoked }));
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe("lessons-eva-2026-12-20.json");
    });
    render(<LearnedPanel slug="eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Export" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Downloaded the lessons as a file.");
    expect(clicked).toHaveBeenCalledOnce();
    expect(made).toHaveBeenCalledOnce();
    expect(revoked).toHaveBeenCalledWith("blob:made-up");
    const [path, init] = fetch.mock.calls[1] as unknown as [string, RequestInit];
    expect(path).toBe(`${BASE}/export`);
    expect(init.method).toBe("POST");
  });
});

describe("the lessons calls", () => {
  it("sends the email's id on a dismiss", async () => {
    const fetch = serve({
      "/api/workspaces/eva/lessons/x/dismiss": [[200, { dismissed: true }]],
    });
    await api.dismissLesson("eva", "x", "00000000-0000-4000-8000-00000000e001");
    expect(bodyOf(fetch, "/api/workspaces/eva/lessons/x/dismiss")).toEqual({
      message_id: "00000000-0000-4000-8000-00000000e001",
    });
  });

  it("falls back to lessons-<slug>-<date>.json when the server names no file", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response("{}", { status: 200 }))),
    );
    const got = await api.exportLessons("eva");
    expect(got.filename).toMatch(/^lessons-eva-\d{4}-\d{2}-\d{2}\.json$/);
  });
});
