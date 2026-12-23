import {
  Archive,
  Check,
  Download,
  GraduationCap,
  KeyRound,
  Lightbulb,
  PenLine,
  Power,
  PowerOff,
  SquareX,
  Trash2,
} from "lucide-react";
import { useCallback, useEffect, useId, useState } from "react";

import {
  ApiError,
  EMAIL_LESSON,
  api,
  type Download as FileDownload,
  type Lesson,
  type LessonEvidenceItem,
  type LessonRole,
  type LessonWork,
  type Lessons,
} from "../api";
import { formatWhen } from "../format";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, acceptLessonWithPasskey } from "../passkey";
import { Panel } from "./ui/Panel";
import {
  BADGE,
  BUTTON,
  BUTTON_DANGER,
  BUTTON_PRIMARY,
  CHIP_BASE,
  CHIP_TONE,
  FIELD,
  LABEL,
  LINK_BUTTON,
  NOTE_PLAIN,
} from "./ui/controlStyles";

// What the agents learned (ADR-050). Slice 1: when a person marks emails "Not important", the server notices
// patterns and words them with a fixed template (never a model); an accepted one only *suggests* on Needs you.
// Slice 2: lessons for one agent role or for the chat's email replies, from drafts people edited or turned down,
// results (a chain's or one agent's scheduled work) the Board reviewer sent back, or a person's own sentence ("Teach your agents"); an active one is
// advice the agent reads before it works. A new pattern waits as a candidate in the Proposals tab's "Lessons"
// section; the project page's "What your agents learned" card lists the accepted ones, grouped by who they are for.
// Owners and admins only: members are refused even the reading. A lesson in the Board reviewer's own words is
// "untrusted": only the owner accepts it, with their passkey.
// Every sender, subject, domain, list id, draft and reviewer point is someone else's words: plain text only.

export const TEXT_MAX = 300;

// Who the chat's email-reply lessons are for (`task:email_reply`).
export const CHAT_REPLIES = "task:email_reply";
const CHAT_REPLIES_LABEL = "Email replies (chat)";

const REASON: Record<string, string> = {
  "lesson.evidence_gone":
    "Some of what this lesson was based on was taken back, so there is not enough to go on any more. It comes back if the same thing happens again.",
  "lesson.text_refused":
    "Those words were not accepted. Keep them under 300 characters, with no web links and no customer names.",
  "lesson.unknown_role": "That agent is not in this project any more. Please choose another.",
  "lesson.owner_passkey":
    "Only the project's owner can accept this one, with their passkey: it uses the Board reviewer's words.",
  "lesson.needs_passkey": "This needs Windows Hello. Please try again.",
  "lesson.unknown": "That lesson is not there any more.",
  "lesson.not_allowed": "Only the project's owners and admins can change lessons.",
};

export function lessonProblem(failure: unknown, otherwise = "That did not work. Please try again."): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  if (!(failure instanceof ApiError)) return otherwise;
  if (failure.code !== null && failure.code in REASON) return REASON[failure.code] ?? otherwise;
  if (failure.status === 403) return REASON["lesson.not_allowed"] ?? otherwise;
  if (failure.status === 404) return REASON["lesson.unknown"] ?? otherwise;
  return notDone(failure.code, otherwise);
}

// A member (403), a server without lessons yet (404) or one started without the database: nothing to show at all,
// not a failure.
export function lessonsHidden(failure: unknown): boolean {
  if (!(failure instanceof ApiError)) return false;
  if (failure.status === 403 || failure.status === 404) return true;
  return failure.code !== null && /\.(read_only|not_connected)$/.test(failure.code);
}

function plural(n: number, one: string, more = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : more}`;
}

function isEmail(lesson: Pick<Lesson, "kind">): boolean {
  return lesson.kind === EMAIL_LESSON;
}

// The plain name of who a lesson is for: "Writer", "Email replies (chat)".
export function forWhom(lesson: Pick<Lesson, "applies_to" | "applies_label">): string {
  if (lesson.applies_label !== null && lesson.applies_label !== "") return lesson.applies_label;
  if (lesson.applies_to === CHAT_REPLIES) return CHAT_REPLIES_LABEL;
  return "An agent no longer in this project";
}

// "5 clicks on 3 days": a click is one press, however many emails it marked. For work lessons, one correction is
// one person's decision on one draft or result.
export function evidenceWords(lesson: Pick<Lesson, "evidence" | "days"> & Partial<Pick<Lesson, "kind" | "decided_by">>): string {
  if (lesson.kind === "person.taught") return `Taught by ${lesson.decided_by ?? "a person"}`;
  const unit = lesson.kind === undefined || lesson.kind === EMAIL_LESSON ? "click" : "correction";
  return `${plural(lesson.evidence, unit)} on ${plural(lesson.days, "day")}`;
}

// Hand a downloaded file to the browser as a download.
export function saveFile({ blob, filename }: FileDownload): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

type Load = { state: "loading" } | { state: "hidden" } | { state: "failed"; why: string } | { state: "ready"; data: Lessons };

function useLessons(slug: string): [Load, (data: Lessons) => void, () => Promise<void>] {
  const [load, setLoad] = useState<Load>({ state: "loading" });
  useEffect(() => {
    let live = true;
    api.lessons(slug).then(
      (data) => {
        if (live) setLoad({ state: "ready", data });
      },
      (failure: unknown) => {
        if (live) {
          setLoad(
            lessonsHidden(failure)
              ? { state: "hidden" }
              : { state: "failed", why: lessonProblem(failure, "The lessons could not be read. Please try again.") },
          );
        }
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  const set = useCallback((data: Lessons) => {
    setLoad({ state: "ready", data });
  }, []);
  const reload = useCallback(async () => {
    try {
      setLoad({ state: "ready", data: await api.lessons(slug) });
    } catch {
      // Keep what is shown; the next look tries again.
    }
  }, [slug]);
  return [load, set, reload];
}

// One lesson changed (or gone): the list as it now stands.
function withLesson(data: Lessons, id: string, next: Lesson | null): Lessons {
  return {
    ...data,
    lessons: next === null ? data.lessons.filter((l) => l.id !== id) : data.lessons.map((l) => (l.id === id ? next : l)),
  };
}

// The structured facts beside the sentence: never inside it.
function Facts({ lesson }: { lesson: Lesson }) {
  if (!isEmail(lesson)) {
    return (
      <ul aria-label="Who it is for" className="flex flex-wrap gap-1.5">
        <li className={`${BADGE} break-all whitespace-normal`}>For: {forWhom(lesson)}</li>
      </ul>
    );
  }
  return (
    <ul aria-label="What it matches" className="flex flex-wrap gap-1.5">
      {lesson.category !== null && <li className={BADGE}>Sorted as: {lesson.category}</li>}
      {lesson.sender_domain !== null && <li className={`${BADGE} break-all whitespace-normal`}>Sender domain: {lesson.sender_domain}</li>}
      {lesson.list_id !== null && <li className={`${BADGE} break-all whitespace-normal`}>Mailing list: {lesson.list_id}</li>}
    </ul>
  );
}

export const UNTRUSTED_BADGE = "From the Board reviewer's words: owner and passkey to accept";

function Untrusted() {
  return (
    <span className={`${CHIP_BASE} ${CHIP_TONE.plain} self-start whitespace-normal`}>
      <KeyRound className="size-3 shrink-0" aria-hidden="true" />
      {UNTRUSTED_BADGE}
    </span>
  );
}

function Message({ problem, note }: { problem: string | null; note: string | null }) {
  if (problem !== null) {
    return (
      <p role="alert" className="flex gap-2 rounded-md border border-alert-line bg-alert-soft px-3 py-2 text-[13px] text-ink">
        <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
        {problem}
      </p>
    );
  }
  if (note !== null) {
    return (
      <p role="status" className="rounded-md border border-line bg-raised px-3 py-2 text-[13px] text-ink">
        {note}
      </p>
    );
  }
  return null;
}

// ---- Proposals tab: the "Lessons" section ----

export function LessonsSection({
  slug,
  name,
  onWaiting,
}: {
  slug: string;
  name: string;
  // How many candidates wait, told after every read and decision (the Proposals tab's count).
  onWaiting?: ((n: number) => void) | undefined;
}) {
  const [load, set, reload] = useLessons(slug);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const waitingNow =
    load.state === "ready" ? (load.data.may_decide ? load.data.lessons.filter((l) => l.status === "candidate").length : 0) : null;
  useEffect(() => {
    if (waitingNow !== null) onWaiting?.(waitingNow);
  }, [waitingNow, onWaiting]);

  if (load.state === "hidden") return null;
  if (load.state === "ready" && !load.data.may_decide) return null;

  async function act(lesson: Lesson, how: "accept" | "set_aside", text: string | null = null): Promise<boolean> {
    if (load.state !== "ready" || busy !== null) return false;
    const data = load.data;
    setBusy(lesson.id);
    setProblem(null);
    setNote(null);
    try {
      const next =
        how === "set_aside"
          ? await api.setLessonAside(slug, lesson.id)
          : lesson.trust === "untrusted"
            ? await acceptLessonWithPasskey(slug, lesson.id, text)
            : await api.acceptLesson(slug, lesson.id, text);
      set(withLesson(data, lesson.id, next));
      setNote(
        how === "set_aside"
          ? "Set aside. Your agents will not suggest this pattern again."
          : isEmail(lesson)
            ? "Accepted. Your agents will now suggest this on the Email tab's Needs you list. Nothing is marked by itself."
            : `Accepted. ${forWhom(lesson)} reads this lesson before it works, from now on. It is advice only: it never changes what an agent may do.`,
      );
      return true;
    } catch (failure) {
      setProblem(lessonProblem(failure));
      if (failure instanceof ApiError && failure.code === "lesson.evidence_gone") void reload();
      return false;
    } finally {
      setBusy(null);
    }
  }

  const candidates = load.state === "ready" ? load.data.lessons.filter((l) => l.status === "candidate") : [];
  return (
    <Panel title="Lessons" meta={load.state === "ready" ? `${String(candidates.length)} waiting` : undefined} bodyClassName="">
      <div className="flex flex-col gap-3 border-b border-line px-4 py-3">
        <p className="text-[13px] text-body">
          Things {name}'s agents noticed in what you corrected: emails you marked Not important, drafts people edited or
          turned down, and results the Board reviewer sent back. Accept one and it becomes advice: you still decide
          every time.
        </p>
        <Message problem={problem} note={note} />
      </div>
      {load.state === "loading" && <p className="px-4 py-3.5 text-[13px] text-muted">Loading lessons…</p>}
      {load.state === "failed" && (
        <p role="alert" className="px-4 py-3.5 text-[13px] text-alert">
          {load.why}
        </p>
      )}
      {load.state === "ready" && candidates.length === 0 && (
        <p className="px-4 py-3.5 text-[13px] text-muted">
          No lessons waiting. When you mark emails Not important, or edit or turn down drafts, your agents notice
          patterns and suggest them here.
        </p>
      )}
      {candidates.length > 0 && (
        <ul aria-label="Lessons waiting" className="divide-y divide-line">
          {candidates.map((lesson) => (
            <li key={lesson.id} className="flex flex-col gap-2.5 px-4 py-3.5">
              <Candidate
                slug={slug}
                lesson={lesson}
                busy={busy !== null}
                onAccept={(text) => act(lesson, "accept", text)}
                onSetAside={() => void act(lesson, "set_aside")}
              />
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function Candidate({
  slug,
  lesson,
  busy,
  onAccept,
  onSetAside,
}: {
  slug: string;
  lesson: Lesson;
  busy: boolean;
  onAccept: (text: string | null) => Promise<boolean>;
  onSetAside: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(lesson.text);
  const box = useId();
  const counter = useId();
  const trimmed = text.trim();
  const untrusted = lesson.trust === "untrusted";
  const AcceptIcon = untrusted ? KeyRound : Check;
  return (
    <>
      {untrusted && <Untrusted />}
      <p className="text-[13.5px] wrap-anywhere whitespace-pre-wrap text-ink">{lesson.text}</p>
      <Facts lesson={lesson} />
      <p className="text-xs text-muted">
        {evidenceWords(lesson)}
        {isEmail(lesson) && ` · ${plural(lesson.emails, "email")} marked`} · noticed {formatWhen(lesson.proposed_at)}
      </p>
      <Evidence slug={slug} lesson={lesson} />
      {editing ? (
        <form
          className="flex flex-col gap-1.5"
          onSubmit={(event) => {
            event.preventDefault();
            if (trimmed === "") return;
            void onAccept(trimmed === lesson.text ? null : trimmed).then((done) => {
              if (done) setEditing(false);
            });
          }}
        >
          <label htmlFor={box} className="text-xs text-muted">
            The lesson in your own words
          </label>
          <textarea
            id={box}
            className={`${FIELD} min-h-20`}
            maxLength={TEXT_MAX}
            value={text}
            aria-describedby={counter}
            onChange={(event) => {
              setText(event.target.value);
            }}
          />
          <p id={counter} className="text-xs text-muted tabular">
            {text.length} / {TEXT_MAX} characters. No web links or customer names.
          </p>
          <div className="flex flex-wrap gap-2">
            <button type="submit" className={BUTTON_PRIMARY} disabled={busy || trimmed === ""}>
              <AcceptIcon className="size-4" aria-hidden="true" />
              {untrusted ? "Save and accept with passkey" : "Save and accept"}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => {
                setEditing(false);
                setText(lesson.text);
              }}
            >
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className={BUTTON_PRIMARY}
            disabled={busy}
            aria-label={`Accept: ${lesson.text}`}
            onClick={() => void onAccept(null)}
          >
            <AcceptIcon className="size-4" aria-hidden="true" />
            {untrusted ? "Accept with passkey" : "Accept"}
          </button>
          <button
            type="button"
            className={BUTTON}
            disabled={busy}
            aria-label={`Edit: ${lesson.text}`}
            onClick={() => {
              setEditing(true);
            }}
          >
            <PenLine className="size-4" aria-hidden="true" />
            Edit
          </button>
          <button
            type="button"
            className={BUTTON}
            disabled={busy}
            aria-label={`Set aside: ${lesson.text}`}
            onClick={onSetAside}
          >
            <Archive className="size-4" aria-hidden="true" />
            Set aside
          </button>
        </div>
      )}
    </>
  );
}

// The reviewer's verdicts in plain words; anything else is shown as it came.
const VERDICT: Record<string, string> = {
  needs_changes: "Needs changes",
  do_not_use: "Do not use",
  set_aside: "Set aside",
};

const TEXT_BLOCK = "rounded-md border border-line bg-well px-3 py-2 text-[13px] wrap-anywhere whitespace-pre-wrap text-body";

function who(work: LessonWork): string {
  return work.by === null || work.by === "" ? "" : ` by ${work.by}`;
}

// One correction behind a work lesson. Every text is someone else's words: rendered as text, never as markup.
function WorkItem({ work }: { work: LessonWork }) {
  const when = <time dateTime={work.at}>{formatWhen(work.at)}</time>;
  if (work.kind === "edit") {
    return (
      <>
        <p className="text-xs text-muted">
          Edited{who(work)} before approving · {when}
        </p>
        <div className="grid gap-1.5 sm:grid-cols-2">
          <div className="min-w-0">
            <p className={LABEL}>Before</p>
            <p className={TEXT_BLOCK}>{work.before ?? "(the text is gone)"}</p>
          </div>
          <div className="min-w-0">
            <p className={LABEL}>After</p>
            <p className={TEXT_BLOCK}>{work.after ?? "(the text is gone)"}</p>
          </div>
        </div>
      </>
    );
  }
  if (work.kind === "reject") {
    return (
      <>
        <p className="text-xs text-muted">
          Turned down{who(work)} · {when}
        </p>
        <p className={TEXT_BLOCK}>{work.before ?? "(the text is gone)"}</p>
      </>
    );
  }
  const setAside = work.verdict === "set_aside" || (work.points.length === 0 && work.verdict === null);
  const verdict = work.verdict === null ? null : (VERDICT[work.verdict] ?? work.verdict);
  return (
    <>
      <p className="text-xs text-muted">
        {setAside ? `Set aside${who(work)}` : "Sent back by the Board reviewer"} · {when}
        {verdict !== null && !setAside && <span className="wrap-anywhere"> · Verdict: {verdict}</span>}
      </p>
      {work.points.length > 0 && (
        <ul aria-label="The reviewer's points" className="ml-4 list-disc text-[13px] text-body">
          {work.points.map((point, i) => (
            <li key={i} className="wrap-anywhere whitespace-pre-wrap">
              {point}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function EmailItem({ item }: { item: LessonEvidenceItem }) {
  return (
    <>
      <p className="wrap-anywhere text-ink">{item.subject ?? "(no subject)"}</p>
      <p className="text-xs wrap-anywhere text-muted">
        {item.sender ?? "(no sender)"}
        {item.received_at !== null && (
          <>
            {" · "}
            <time dateTime={item.received_at}>{formatWhen(item.received_at)}</time>
          </>
        )}
        {item.body_gone && " · text blanked after 30 days"}
      </p>
    </>
  );
}

// "See the emails" / "See the evidence": what is behind a lesson, read the first time the fold opens.
function Evidence({ slug, lesson }: { slug: string; lesson: Lesson }) {
  const [items, setItems] = useState<LessonEvidenceItem[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [asked, setAsked] = useState(false);
  const email = isEmail(lesson);
  if (lesson.kind === "person.taught") return null; // a person's own words: nothing behind them

  function open() {
    if (asked) return;
    setAsked(true);
    api.lessonEvidence(slug, lesson.id).then(setItems, (failure: unknown) => {
      setProblem(lessonProblem(failure, "This could not be read. Please try again."));
      setAsked(false);
    });
  }

  return (
    <details
      className="rounded-md border border-line px-3 py-2"
      onToggle={(event) => {
        if (event.currentTarget.open) open();
      }}
    >
      <summary className="cursor-pointer text-[13px] font-medium text-ink">
        {email ? "See the emails" : "See the evidence"}
      </summary>
      {problem !== null && (
        <p role="alert" className="mt-2 text-[13px] text-alert">
          {problem}
        </p>
      )}
      {problem === null && items === null && <p className="mt-2 text-[13px] text-muted">Loading…</p>}
      {items !== null && items.length === 0 && (
        <p className="mt-2 text-[13px] text-muted">
          {email ? "No marked emails are behind it any more." : "Nothing is behind it any more."}
        </p>
      )}
      {items !== null && items.length > 0 && (
        <ul
          aria-label={email ? "The marked emails" : "What people corrected"}
          className="mt-2 flex flex-col gap-3 divide-line"
        >
          {items.map((item, i) => (
            <li key={item.message_id ?? `work-${String(i)}`} className="flex min-w-0 flex-col gap-1.5 text-[13px]">
              {item.work !== null ? <WorkItem work={item.work} /> : <EmailItem item={item} />}
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

// ---- Project page: the "What your agents learned" card ----

export const NOTHING_LEARNED =
  "Nothing learned yet. Your agents learn in two ways: from what you correct (marking emails Not important, editing or turning down their drafts), and from what you teach them with Teach your agents.";

export interface LessonGroup {
  key: string;
  label: string;
  lessons: Lesson[];
}

// Who each lesson is for, in the card's order: "Email" (the Not important lessons), then each agent role in the
// server's order, then any role no longer in the project, then "Email replies (chat)".
export function groupLessons(lessons: Lesson[], roles: LessonRole[]): LessonGroup[] {
  const groups = new Map<string, LessonGroup>();
  const add = (key: string, label: string, lesson: Lesson) => {
    const group = groups.get(key) ?? { key, label, lessons: [] };
    group.lessons.push(lesson);
    groups.set(key, group);
  };
  for (const lesson of lessons) {
    if (isEmail(lesson)) add("email", "Email", lesson);
    else {
      const key = lesson.applies_to ?? "unknown";
      const role = roles.find((r) => r.applies_to === key);
      add(key, role?.label ?? forWhom(lesson), lesson);
    }
  }
  const order = [
    "email",
    ...roles.map((r) => r.applies_to).filter((key) => key !== CHAT_REPLIES),
  ];
  const rank = (key: string) => {
    if (key === CHAT_REPLIES) return Number.MAX_SAFE_INTEGER;
    const at = order.indexOf(key);
    return at === -1 ? order.length : at;
  };
  return [...groups.values()].sort((a, b) => rank(a.key) - rank(b.key));
}

// How much a lesson was used: email lessons suggest; agent lessons are given to runs; chat lessons to replies.
function usageWords(lesson: Lesson): string {
  if (isEmail(lesson)) {
    return `Suggested ${plural(lesson.used, "time")} · helped ${plural(lesson.helped, "time")} · "Not this one" ${plural(lesson.contradicted, "time")}`;
  }
  const given =
    lesson.applies_to === CHAT_REPLIES ? `Given in ${plural(lesson.used, "chat reply", "chat replies")}` : `Given in ${plural(lesson.runs, "run")}`;
  return `${given} · helped ${plural(lesson.helped, "time")} · work corrected after it ${plural(lesson.contradicted, "time")}`;
}

export function LearnedPanel({ slug }: { slug: string }) {
  const [load, set, reload] = useLessons(slug);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null); // the lesson whose delete confirm is open
  const [teaching, setTeaching] = useState(false);

  if (load.state === "hidden") return null;
  if (load.state === "ready" && !load.data.may_decide && !load.data.may_teach) return null;

  async function run(id: string, step: () => Promise<Lesson | null>, done: string) {
    if (load.state !== "ready" || busy !== null) return;
    const data = load.data;
    setBusy(id);
    setProblem(null);
    setNote(null);
    try {
      set(withLesson(data, id, await step()));
      setDeleting(null);
      setNote(done);
    } catch (failure) {
      setProblem(lessonProblem(failure));
      void reload();
    } finally {
      setBusy(null);
    }
  }

  async function exportAll() {
    if (busy !== null) return;
    setBusy("export");
    setProblem(null);
    setNote(null);
    try {
      saveFile(await api.exportLessons(slug));
      setNote("Downloaded the lessons as a file.");
    } catch (failure) {
      setProblem(lessonProblem(failure, "The lessons could not be downloaded. Please try again."));
    } finally {
      setBusy(null);
    }
  }

  async function teach(appliesTo: string, text: string): Promise<boolean> {
    if (load.state !== "ready" || busy !== null) return false;
    const data = load.data;
    setBusy("teach");
    setProblem(null);
    setNote(null);
    try {
      const made = await api.teachLesson(slug, appliesTo, text);
      set({ ...data, lessons: [made, ...data.lessons.filter((l) => l.id !== made.id)] });
      setNote(`Saved. ${forWhom(made)} reads this before it works, from now on.`);
      return true;
    } catch (failure) {
      setProblem(lessonProblem(failure, "The lesson could not be saved. Please try again."));
      return false;
    } finally {
      setBusy(null);
    }
  }

  const ready = load.state === "ready" ? load.data : null;
  const shown = ready === null ? [] : ready.lessons.filter((l) => l.status === "active" || l.status === "off");
  const groups = groupLessons(shown, ready?.roles ?? []);
  const mayTeach = ready !== null && ready.may_teach && ready.roles.length > 0;
  return (
    <Panel
      title="What your agents learned"
      meta={ready !== null ? plural(shown.length, "lesson") : undefined}
      actions={
        ready !== null && (mayTeach || ready.lessons.length > 0) ? (
          <div className="ml-auto flex flex-wrap gap-2">
            {mayTeach && (
              <button
                type="button"
                className={BUTTON}
                disabled={busy !== null || teaching}
                onClick={() => {
                  setTeaching(true);
                  setNote(null);
                  setProblem(null);
                }}
              >
                <GraduationCap className="size-4" aria-hidden="true" />
                Teach your agents
              </button>
            )}
            {ready.lessons.length > 0 && ready.may_decide && (
              <button type="button" className={BUTTON} disabled={busy !== null} onClick={() => void exportAll()}>
                <Download className="size-4" aria-hidden="true" />
                Export
              </button>
            )}
          </div>
        ) : undefined
      }
      bodyClassName=""
    >
      {teaching && ready !== null && (
        <div className="border-b border-line px-4 py-3">
          <TeachForm
            roles={ready.roles}
            busy={busy !== null}
            onSave={async (appliesTo, text) => {
              if (await teach(appliesTo, text)) setTeaching(false);
            }}
            onCancel={() => {
              setTeaching(false);
            }}
          />
        </div>
      )}
      {(problem !== null || note !== null) && (
        <div className="border-b border-line px-4 py-3">
          <Message problem={problem} note={note} />
        </div>
      )}
      {load.state === "loading" && <p className="px-4 py-3.5 text-[13px] text-muted">Loading…</p>}
      {load.state === "failed" && (
        <p role="alert" className="px-4 py-3.5 text-[13px] text-alert">
          {load.why}
        </p>
      )}
      {ready !== null && shown.length === 0 && (
        <p className="flex items-start gap-2 px-4 py-3.5 text-[13px] text-muted">
          <Lightbulb className="mt-0.5 size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
          {NOTHING_LEARNED}
        </p>
      )}
      {groups.map((group) => (
        <section key={group.key} aria-label={`For ${group.label}`} className="border-b border-line last:border-b-0">
          <h3 className="px-4 pt-3 text-[12.5px] font-semibold tracking-[0.02em] text-muted uppercase">
            {group.label}
          </h3>
          <ul aria-label={`Lessons for ${group.label}`} className="divide-y divide-line">
            {group.lessons.map((lesson) => (
              <li key={lesson.id} className="flex flex-col gap-2 px-4 py-3.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className={`${CHIP_BASE} ${CHIP_TONE[lesson.status === "active" ? "ok" : "plain"]}`}>
                    {lesson.status === "active" ? <Power className="size-3" aria-hidden="true" /> : <PowerOff className="size-3" aria-hidden="true" />}
                    {lesson.status === "active" ? "On" : "Off"}
                  </span>
                  {lesson.kind === "person.taught" && (
                    <span className={`${CHIP_BASE} ${CHIP_TONE.plain}`}>
                      <GraduationCap className="size-3" aria-hidden="true" />
                      Taught by a person
                    </span>
                  )}
                  {lesson.retire_suggested && (
                    <span
                      className={`${CHIP_BASE} ${CHIP_TONE.warn}`}
                      title={
                        isEmail(lesson)
                          ? "It has not helped lately, or you said Not this one to it more than once. You could switch it off or delete it."
                          : "It has not helped lately, or people corrected the work done with it more than once. You could switch it off or delete it."
                      }
                    >
                      Retire?
                    </span>
                  )}
                </div>
                <p className="text-[13.5px] wrap-anywhere whitespace-pre-wrap text-ink">{lesson.text}</p>
                {isEmail(lesson) && <Facts lesson={lesson} />}
                <p className="text-xs text-muted">{usageWords(lesson)}</p>
                {lesson.retire_suggested && (
                  <p className="text-xs text-body">
                    This lesson has not helped lately. You could switch it off or delete it.
                  </p>
                )}
                {ready?.may_decide !== true ? null : deleting === lesson.id ? (
                  <div role="group" aria-label="Delete this lesson?" className={`${NOTE_PLAIN} flex flex-col gap-2`}>
                    <p>
                      {isEmail(lesson)
                        ? "Delete this lesson? Your agents forget it. The emails you marked stay marked."
                        : `Delete this lesson? ${forWhom(lesson)} forgets it. Nothing else changes.`}
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        className={BUTTON_DANGER}
                        disabled={busy !== null}
                        onClick={() =>
                          void run(
                            lesson.id,
                            async () => {
                              await api.deleteLesson(slug, lesson.id);
                              return null;
                            },
                            "Deleted. Your agents no longer use that lesson.",
                          )
                        }
                      >
                        <Trash2 className="size-4" aria-hidden="true" />
                        Yes, delete it
                      </button>
                      <button
                        type="button"
                        className={BUTTON}
                        disabled={busy !== null}
                        onClick={() => {
                          setDeleting(null);
                        }}
                      >
                        Keep it
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="flex flex-wrap gap-2">
                    {lesson.status === "active" ? (
                      <button
                        type="button"
                        className={BUTTON}
                        disabled={busy !== null}
                        aria-label={`Switch off: ${lesson.text}`}
                        onClick={() =>
                          void run(
                            lesson.id,
                            () => api.switchLessonOff(slug, lesson.id),
                            isEmail(lesson)
                              ? "Switched off. Your agents stop suggesting it until you switch it on."
                              : `Switched off. ${forWhom(lesson)} stops reading it until you switch it on.`,
                          )
                        }
                      >
                        <PowerOff className="size-4" aria-hidden="true" />
                        Switch off
                      </button>
                    ) : (
                      <button
                        type="button"
                        className={BUTTON}
                        disabled={busy !== null}
                        aria-label={`Switch on: ${lesson.text}`}
                        onClick={() =>
                          void run(
                            lesson.id,
                            () => api.switchLessonOn(slug, lesson.id),
                            isEmail(lesson)
                              ? "Switched on. Your agents suggest it again on Needs you."
                              : `Switched on. ${forWhom(lesson)} reads it again before it works.`,
                          )
                        }
                      >
                        <Power className="size-4" aria-hidden="true" />
                        Switch on
                      </button>
                    )}
                    <button
                      type="button"
                      className={`${LINK_BUTTON} text-[13px]`}
                      disabled={busy !== null}
                      aria-label={`Delete: ${lesson.text}`}
                      onClick={() => {
                        setDeleting(lesson.id);
                        setNote(null);
                        setProblem(null);
                      }}
                    >
                      Delete
                    </button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </Panel>
  );
}

// "Teach your agents": who the lesson is for and one sentence (300 characters at most). It is on at once; the server
// checks the words (no web links, no customer names) and refuses them with plain reasons.
function TeachForm({
  roles,
  busy,
  onSave,
  onCancel,
}: {
  roles: LessonRole[];
  busy: boolean;
  onSave: (appliesTo: string, text: string) => Promise<void>;
  onCancel: () => void;
}) {
  const [appliesTo, setAppliesTo] = useState("");
  const [text, setText] = useState("");
  const [tried, setTried] = useState(false);
  const pick = useId();
  const box = useId();
  const counter = useId();
  const trimmed = text.trim();
  const missing = appliesTo === "" ? "Choose who this lesson is for." : trimmed === "" ? "Write the lesson in one sentence." : null;
  return (
    <form
      aria-label="Teach your agents"
      className="flex flex-col gap-2"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        setTried(true);
        if (missing !== null || trimmed.length > TEXT_MAX) return;
        void onSave(appliesTo, trimmed);
      }}
    >
      <p className="text-[13px] text-body">
        Write one thing you want an agent to keep in mind. It reads this before it works, as advice: it never changes
        what the agent may do.
      </p>
      <div>
        <label htmlFor={pick} className={LABEL}>
          Who is it for?
        </label>
        <select
          id={pick}
          className={FIELD}
          value={appliesTo}
          aria-invalid={tried && appliesTo === "" ? true : undefined}
          onChange={(event) => {
            setAppliesTo(event.target.value);
          }}
        >
          <option value="">Choose…</option>
          {roles.map((role) => (
            <option key={role.applies_to} value={role.applies_to}>
              {role.label}
            </option>
          ))}
        </select>
      </div>
      <div>
        <label htmlFor={box} className={LABEL}>
          The lesson
        </label>
        <textarea
          id={box}
          className={`${FIELD} min-h-20`}
          maxLength={TEXT_MAX}
          value={text}
          placeholder="For example: keep replies under five sentences."
          aria-describedby={counter}
          aria-invalid={tried && trimmed === "" ? true : undefined}
          onChange={(event) => {
            setText(event.target.value);
          }}
        />
        <p id={counter} className="text-xs text-muted tabular">
          {text.length} / {TEXT_MAX} characters. No web links or customer names.
        </p>
      </div>
      {tried && missing !== null && (
        <p role="alert" className="text-[13px] text-alert">
          {missing}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={BUTTON_PRIMARY} disabled={busy}>
          <Check className="size-4" aria-hidden="true" />
          Save
        </button>
        <button type="button" className={BUTTON} disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
