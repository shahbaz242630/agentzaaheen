import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, type Lesson, type Lessons } from "../api";
import { LearnedPanel, LessonsSection, NOTHING_LEARNED, UNTRUSTED_BADGE, evidenceWords, groupLessons } from "./Lessons";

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
  applies_to: null,
  applies_label: null,
  runs: 0,
};
const ACTIVE: Lesson = { ...LESSON, id: OTHER, status: "active", used: 4, helped: 3, contradicted: 1 };
const ROLES = [
  { applies_to: "role:writer", label: "Writer" },
  { applies_to: "role:researcher", label: "Researcher" },
  { applies_to: "task:email_reply", label: "Email replies (chat)" },
];
const page = (lessons: Lesson[], may_decide = true): Lessons => ({ may_decide, may_teach: may_decide, roles: ROLES, lessons });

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
    expect(await screen.findByRole("alert")).toHaveTextContent(/this lesson was based on was taken back/);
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
    const list = await screen.findByRole("list", { name: "Lessons for Email" });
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

// ---- ADR-050 slice 2: lessons for agents and for the chat's email replies ----

const WORK_ID = "44444444-2222-4333-8444-555555555555";
const REVIEW_ID = "55555555-2222-4333-8444-555555555555";
const EDITED: Lesson = {
  ...LESSON,
  id: WORK_ID,
  kind: "draft.edited",
  text: "People edited 3 of the drafts you wrote for Blog post before approving them, on 2 days.",
  evidence: 3,
  days: 2,
  emails: 0,
  category: null,
  rule_ids: null,
  sender_domain: null,
  list_id: null,
  applies_to: "role:writer",
  applies_label: "Writer",
};
const REVIEWED: Lesson = {
  ...EDITED,
  id: REVIEW_ID,
  kind: "chain.review",
  trust: "untrusted",
  text: "Check every figure against the source before you write the summary.",
  applies_to: "role:researcher",
  applies_label: "Researcher",
};
const LONG = `https://example.com/${"a".repeat(200)}`;
const WORK_ITEMS = {
  items: [
    {
      message_id: null,
      received_at: null,
      sender: null,
      subject: null,
      marked_at: null,
      body_gone: false,
      work: {
        kind: "edit",
        at: "2026-12-19T08:00:00Z",
        by: "Sam Example",
        before: "<b>Hello</b> there",
        after: `Hi there, see ${LONG}`,
        points: [],
        verdict: null,
      },
    },
    {
      message_id: null,
      received_at: null,
      sender: null,
      subject: null,
      marked_at: null,
      body_gone: false,
      work: {
        kind: "reject",
        at: "2026-12-20T08:00:00Z",
        by: null,
        before: "<script>alert(1)</script>A draft nobody wanted",
        after: null,
        points: [],
        verdict: null,
      },
    },
    {
      message_id: null,
      received_at: null,
      sender: null,
      subject: null,
      marked_at: null,
      body_gone: false,
      work: {
        kind: "review",
        at: "2026-12-20T09:00:00Z",
        by: null,
        before: null,
        after: null,
        points: ["The <em>totals</em> do not add up.", "Two sources are missing."],
        verdict: "needs_changes",
      },
    },
    {
      message_id: null,
      received_at: null,
      sender: null,
      subject: null,
      marked_at: null,
      body_gone: false,
      work: {
        kind: "review",
        at: "2026-12-20T10:00:00Z",
        by: "Sam Example",
        before: null,
        after: null,
        points: [],
        verdict: "set_aside",
      },
    },
  ],
};

// A pretend Windows Hello at localhost that signs with a fixed answer.
const SIGNED = { id: "made-up-credential" };
function windowsHello() {
  class FakeCredential {
    toJSON() {
      return SIGNED;
    }
  }
  const credentials = { get: vi.fn(() => Promise.resolve(new FakeCredential())) };
  vi.stubGlobal(
    "PublicKeyCredential",
    Object.assign(FakeCredential, {
      parseCreationOptionsFromJSON: (o: unknown) => ({ parsed: o }),
      parseRequestOptionsFromJSON: (o: unknown) => ({ parsed: o }),
    }),
  );
  vi.stubGlobal("navigator", { credentials });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
  return credentials;
}

describe("groupLessons", () => {
  it("puts Email first, then each role in order, then roles no longer here, then Email replies (chat)", () => {
    const chat: Lesson = { ...EDITED, id: "c", applies_to: "task:email_reply", applies_label: "Email replies (chat)" };
    const gone: Lesson = { ...EDITED, id: "g", applies_to: "role:old", applies_label: null };
    const researcher: Lesson = { ...EDITED, id: "r", applies_to: "role:researcher", applies_label: "Researcher" };
    const groups = groupLessons([chat, gone, researcher, EDITED, LESSON], ROLES);
    expect(groups.map((g) => g.label)).toEqual([
      "Email",
      "Writer",
      "Researcher",
      "An agent no longer in this project",
      "Email replies (chat)",
    ]);
    expect(groups.map((g) => g.lessons.map((l) => l.id))).toEqual([[ID], [WORK_ID], ["r"], ["g"], ["c"]]);
  });
});

describe("work lessons in the Proposals tab", () => {
  it("says who a lesson is for and counts corrections, not clicks", async () => {
    serve({ [`${BASE}/read`]: [[200, page([EDITED])]] });
    render(<LessonsSection slug="eva" name="Eva" />);
    const list = await screen.findByRole("list", { name: "Lessons waiting" });
    expect(within(list).getByText("For: Writer")).toBeInTheDocument();
    expect(within(list).getByText(/3 corrections on 2 days · noticed/)).toBeInTheDocument();
    expect(within(list).queryByText(/emails marked/)).not.toBeInTheDocument();
    expect(within(list).queryByText(/Board reviewer's words/)).not.toBeInTheDocument();
  });

  it("shows edits before → after, turned-down drafts and the reviewer's points as plain text", async () => {
    serve({
      [`${BASE}/read`]: [[200, page([EDITED])]],
      [`${BASE}/${WORK_ID}/evidence/read`]: [[200, WORK_ITEMS]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByText("See the evidence"));
    const list = await screen.findByRole("list", { name: "What people corrected" });
    expect(within(list).getByText(/Edited by Sam Example before approving/)).toBeInTheDocument();
    expect(within(list).getByText("Before")).toBeInTheDocument();
    expect(within(list).getByText("<b>Hello</b> there")).toBeInTheDocument();
    const after = within(list).getByText(`Hi there, see ${LONG}`);
    expect(after.className).toMatch(/wrap-anywhere/);
    expect(within(list).getByText(/^Turned down ·/)).toBeInTheDocument();
    expect(within(list).getByText("<script>alert(1)</script>A draft nobody wanted")).toBeInTheDocument();
    const points = within(list).getByRole("list", { name: "The reviewer's points" });
    expect(within(points).getByText("The <em>totals</em> do not add up.")).toBeInTheDocument();
    expect(within(list).getByText(/Verdict: Needs changes/)).toBeInTheDocument();
    // A person set this one aside: never said to be the reviewer's doing.
    expect(within(list).getByText(/^Set aside by Sam Example ·/)).not.toHaveTextContent(/Board reviewer|Verdict/);
    // Nothing became markup or a link.
    expect(document.querySelector("b, em, script, a")).toBeNull();
  });

  it("accepts a trusted work lesson without a passkey and says the agent reads it", async () => {
    const fetch = serve({
      [`${BASE}/read`]: [[200, page([EDITED])]],
      [`${BASE}/${WORK_ID}/accept`]: [[200, { ...EDITED, status: "active" }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Accept: ${EDITED.text}` }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Writer reads this lesson before it works/);
    expect(bodyOf(fetch, `${BASE}/${WORK_ID}/accept`)).toEqual({ text: null });
    expect(fetch.mock.calls.some(([p]) => p === `${BASE}/${WORK_ID}/accept/options`)).toBe(false);
  });

  it("marks an untrusted lesson and accepts it only through the passkey", async () => {
    const credentials = windowsHello();
    const fetch = serve({
      [`${BASE}/read`]: [[200, page([REVIEWED])]],
      [`${BASE}/${REVIEW_ID}/accept/options`]: [[200, { options: { challenge: "made-up" } }]],
      [`${BASE}/${REVIEW_ID}/accept`]: [[200, { ...REVIEWED, status: "active" }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    expect(await screen.findByText(UNTRUSTED_BADGE)).toBeInTheDocument();
    const accept = screen.getByRole("button", { name: `Accept: ${REVIEWED.text}` });
    expect(accept).toHaveTextContent("Accept with passkey");
    await userEvent.click(accept);
    expect(await screen.findByRole("status")).toHaveTextContent(/Researcher reads this lesson/);
    expect(credentials.get).toHaveBeenCalledTimes(1);
    expect(bodyOf(fetch, `${BASE}/${REVIEW_ID}/accept/options`)).toEqual({ text: null });
    expect(bodyOf(fetch, `${BASE}/${REVIEW_ID}/accept`)).toEqual({ text: null, credential: SIGNED });
  });

  it("sends the edited words through the passkey too", async () => {
    windowsHello();
    const fetch = serve({
      [`${BASE}/read`]: [[200, page([REVIEWED])]],
      [`${BASE}/${REVIEW_ID}/accept/options`]: [[200, { options: { challenge: "made-up" } }]],
      [`${BASE}/${REVIEW_ID}/accept`]: [[200, { ...REVIEWED, status: "active", text: "Check the figures." }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Edit: ${REVIEWED.text}` }));
    const box = screen.getByLabelText("The lesson in your own words");
    await userEvent.clear(box);
    await userEvent.type(box, "Check the figures.");
    await userEvent.click(screen.getByRole("button", { name: /Save and accept with passkey/ }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Accepted/);
    expect(bodyOf(fetch, `${BASE}/${REVIEW_ID}/accept/options`)).toEqual({ text: "Check the figures." });
    expect(bodyOf(fetch, `${BASE}/${REVIEW_ID}/accept`)).toEqual({ text: "Check the figures.", credential: SIGNED });
  });

  it("tells an admin only the owner can accept an untrusted lesson, with no Windows Hello", async () => {
    const credentials = windowsHello();
    const fetch = serve({
      [`${BASE}/read`]: [[200, page([REVIEWED])]],
      [`${BASE}/${REVIEW_ID}/accept/options`]: [[403, { detail: "lesson.owner_passkey" }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Accept: ${REVIEWED.text}` }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Only the project's owner can accept this one/);
    expect(credentials.get).not.toHaveBeenCalled();
    expect(fetch.mock.calls.some(([p]) => p === `${BASE}/${REVIEW_ID}/accept`)).toBe(false);
    expect(screen.getByRole("list", { name: "Lessons waiting" })).toBeInTheDocument();
  });

  it("says nothing changed when Windows Hello is closed", async () => {
    const credentials = windowsHello();
    credentials.get.mockImplementation(() => Promise.reject(new DOMException("closed", "NotAllowedError")));
    serve({
      [`${BASE}/read`]: [[200, page([REVIEWED])]],
      [`${BASE}/${REVIEW_ID}/accept/options`]: [[200, { options: { challenge: "made-up" } }]],
    });
    render(<LessonsSection slug="eva" name="Eva" />);
    await userEvent.click(await screen.findByRole("button", { name: `Accept: ${REVIEWED.text}` }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/nothing changed/);
  });
});

describe("the learned card for slice 2", () => {
  const writerOn: Lesson = { ...EDITED, status: "active", runs: 12, helped: 5, contradicted: 1 };
  const chatOn: Lesson = {
    ...EDITED,
    id: "66666666-2222-4333-8444-555555555555",
    status: "active",
    text: "Greet people by their first name.",
    applies_to: "task:email_reply",
    applies_label: "Email replies (chat)",
    used: 4,
  };

  it("groups lessons by who they are for and shows runs, helped and corrected", async () => {
    serve({ [`${BASE}/read`]: [[200, page([chatOn, writerOn, ACTIVE])]] });
    render(<LearnedPanel slug="eva" />);
    await screen.findByRole("list", { name: "Lessons for Writer" });
    const sections = screen.getAllByRole("region");
    expect(sections.map((s) => s.getAttribute("aria-label"))).toEqual([
      null, // the card itself (named by its heading)
      "For Email",
      "For Writer",
      "For Email replies (chat)",
    ]);
    const writer = screen.getByRole("list", { name: "Lessons for Writer" });
    expect(within(writer).getByText(/Given in 12 runs · helped 5 times · work corrected after it 1 time/)).toBeInTheDocument();
    const chat = screen.getByRole("list", { name: "Lessons for Email replies (chat)" });
    expect(within(chat).getByText(/Given in 4 chat replies/)).toBeInTheDocument();
    expect(screen.getByText("3 lessons")).toBeInTheDocument();
  });

  it("names both ways to learn when nothing is learned", async () => {
    serve({ [`${BASE}/read`]: [[200, page([])]] });
    render(<LearnedPanel slug="eva" />);
    const empty = await screen.findByText(NOTHING_LEARNED);
    expect(empty).toHaveTextContent(/editing or turning down their drafts/);
    expect(empty).toHaveTextContent(/Teach your agents/);
  });

  it("offers Teach your agents only to owners and admins", async () => {
    serve({ [`${BASE}/read`]: [[200, { ...page([ACTIVE]), may_teach: false }]] });
    render(<LearnedPanel slug="eva" />);
    await screen.findByRole("list", { name: "Lessons for Email" });
    expect(screen.queryByRole("button", { name: "Teach your agents" })).not.toBeInTheDocument();
  });

  it("checks the teach form, counts characters and sends who and the sentence", async () => {
    const taught: Lesson = {
      ...EDITED,
      id: "77777777-2222-4333-8444-555555555555",
      kind: "person.taught",
      status: "active",
      text: "Keep posts under 600 words.",
    };
    const fetch = serve({
      [`${BASE}/read`]: [[200, page([])]],
      [`${BASE}/teach`]: [[200, taught]],
    });
    render(<LearnedPanel slug="eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Teach your agents" }));
    const form = screen.getByRole("form", { name: "Teach your agents" });
    const pick = within(form).getByLabelText("Who is it for?");
    expect(within(pick).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Choose…",
      "Writer",
      "Researcher",
      "Email replies (chat)",
    ]);
    // Nothing chosen and nothing written: plain reasons, no call.
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("Choose who this lesson is for.");
    await userEvent.selectOptions(pick, "role:writer");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("Write the lesson in one sentence.");
    expect(fetch.mock.calls.some(([p]) => p === `${BASE}/teach`)).toBe(false);
    const box = within(form).getByLabelText("The lesson");
    expect(box).toHaveAttribute("maxLength", "300");
    await userEvent.type(box, "  Keep posts under 600 words.");
    expect(within(form).getByText(/29 \/ 300 characters/)).toBeInTheDocument();
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved. Writer reads this before it works, from now on.");
    expect(bodyOf(fetch, `${BASE}/teach`)).toEqual({ applies_to: "role:writer", text: "Keep posts under 600 words." });
    expect(screen.queryByRole("form", { name: "Teach your agents" })).not.toBeInTheDocument();
    const writer = screen.getByRole("list", { name: "Lessons for Writer" });
    expect(within(writer).getByText("Keep posts under 600 words.")).toBeInTheDocument();
    expect(within(writer).getByText("Taught by a person")).toBeInTheDocument();
  });

  it("keeps the form open and says why when the words are refused", async () => {
    serve({
      [`${BASE}/read`]: [[200, page([])]],
      [`${BASE}/teach`]: [[422, { detail: "lesson.text_refused" }]],
    });
    render(<LearnedPanel slug="eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Teach your agents" }));
    const form = screen.getByRole("form", { name: "Teach your agents" });
    await userEvent.selectOptions(within(form).getByLabelText("Who is it for?"), "task:email_reply");
    await userEvent.type(within(form).getByLabelText("The lesson"), "See www.example.com first.");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/Those words were not accepted/)).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "Teach your agents" })).toBeInTheDocument();
  });

  it("says so when the role is gone", async () => {
    serve({
      [`${BASE}/read`]: [[200, page([])]],
      [`${BASE}/teach`]: [[422, { detail: "lesson.unknown_role" }]],
    });
    render(<LearnedPanel slug="eva" />);
    await userEvent.click(await screen.findByRole("button", { name: "Teach your agents" }));
    const form = screen.getByRole("form", { name: "Teach your agents" });
    await userEvent.selectOptions(within(form).getByLabelText("Who is it for?"), "role:researcher");
    await userEvent.type(within(form).getByLabelText("The lesson"), "Name your sources.");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/That agent is not in this project any more/)).toBeInTheDocument();
  });
});

describe("the lessons read", () => {
  it("reads a slice 1 server's answer with slice 2's defaults", async () => {
    serve({ [`${BASE}/read`]: [[200, { may_decide: true, lessons: [LESSON] }]] });
    const got = await api.lessons("eva");
    expect(got.may_teach).toBe(false);
    expect(got.roles).toEqual([]);
    expect(got.lessons[0]?.runs).toBe(0);
    expect(got.lessons[0]?.applies_to).toBeNull();
  });
});
