import { Archive, Check, Download, Lightbulb, PenLine, Power, PowerOff, SquareX, Trash2 } from "lucide-react";
import { useCallback, useEffect, useId, useState } from "react";

import { ApiError, api, type Download as FileDownload, type Lesson, type LessonEvidenceItem, type Lessons } from "../api";
import { formatWhen } from "../format";
import { Panel } from "./ui/Panel";
import {
  BADGE,
  BUTTON,
  BUTTON_DANGER,
  BUTTON_PRIMARY,
  CHIP_BASE,
  CHIP_TONE,
  FIELD,
  LINK_BUTTON,
  NOTE_PLAIN,
} from "./ui/controlStyles";

// What the agents learned (ADR-050 slice 1). When a person marks emails "Not important", the server notices
// patterns and words them with a fixed template (never a model). A new pattern waits as a candidate in the
// Proposals tab's "Lessons" section; once accepted it only *suggests* on Needs you, so nothing changes by itself.
// The project page's "What your agents learned" card lists the accepted ones to switch off, delete or export.
// Owners and admins only: members are refused even the reading (the card shows sender domains).
// Every sender, subject, domain and list id is someone else's words: shown as plain text only.

export const TEXT_MAX = 300;

const REASON: Record<string, string> = {
  "lesson.evidence_gone":
    "Some of the marks behind this lesson were taken back, so there is not enough to go on any more. It comes back if you mark more emails like these.",
  "lesson.text_refused":
    "Those words were not accepted. Keep them under 300 characters, with no web links and no customer names.",
  "lesson.unknown": "That lesson is not there any more.",
  "lesson.not_allowed": "Only the project's owners and admins can change lessons.",
};

export function lessonProblem(failure: unknown, otherwise = "That did not work. Please try again."): string {
  if (!(failure instanceof ApiError)) return otherwise;
  if (failure.code !== null && failure.code in REASON) return REASON[failure.code] ?? otherwise;
  if (failure.status === 403) return REASON["lesson.not_allowed"] ?? otherwise;
  if (failure.status === 404) return REASON["lesson.unknown"] ?? otherwise;
  return otherwise;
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

// "5 clicks on 3 days": a click is one press, however many emails it marked.
export function evidenceWords(lesson: Pick<Lesson, "evidence" | "days">): string {
  return `${plural(lesson.evidence, "click")} on ${plural(lesson.days, "day")}`;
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
  return (
    <ul aria-label="What it matches" className="flex flex-wrap gap-1.5">
      <li className={BADGE}>Sorted as: {lesson.category}</li>
      {lesson.sender_domain !== null && <li className={`${BADGE} break-all whitespace-normal`}>Sender domain: {lesson.sender_domain}</li>}
      {lesson.list_id !== null && <li className={`${BADGE} break-all whitespace-normal`}>Mailing list: {lesson.list_id}</li>}
    </ul>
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
      const next = how === "accept" ? await api.acceptLesson(slug, lesson.id, text) : await api.setLessonAside(slug, lesson.id);
      set(withLesson(data, lesson.id, next));
      setNote(
        how === "accept"
          ? "Accepted. Your agents will now suggest this on the Email tab's Needs you list. Nothing is marked by itself."
          : "Set aside. Your agents will not suggest this pattern again.",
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
          Patterns {name}'s agents noticed in the emails you marked Not important. If you accept one, they only suggest
          it on similar emails: you still decide every time.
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
          No lessons waiting. When you mark emails Not important, your agents notice patterns and suggest them here.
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
  return (
    <>
      <p className="text-[13.5px] whitespace-pre-wrap break-words text-ink">{lesson.text}</p>
      <Facts lesson={lesson} />
      <p className="text-xs text-muted">
        {evidenceWords(lesson)} · {plural(lesson.emails, "email")} marked · noticed {formatWhen(lesson.proposed_at)}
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
              <Check className="size-4" aria-hidden="true" />
              Save and accept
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
            <Check className="size-4" aria-hidden="true" />
            Accept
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

// "See the emails": the marked emails behind a lesson, read the first time the fold opens.
function Evidence({ slug, lesson }: { slug: string; lesson: Lesson }) {
  const [items, setItems] = useState<LessonEvidenceItem[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [asked, setAsked] = useState(false);

  function open() {
    if (asked) return;
    setAsked(true);
    api.lessonEvidence(slug, lesson.id).then(setItems, (failure: unknown) => {
      setProblem(lessonProblem(failure, "The emails could not be read. Please try again."));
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
      <summary className="cursor-pointer text-[13px] font-medium text-ink">See the emails</summary>
      {problem !== null && (
        <p role="alert" className="mt-2 text-[13px] text-alert">
          {problem}
        </p>
      )}
      {problem === null && items === null && <p className="mt-2 text-[13px] text-muted">Loading…</p>}
      {items !== null && items.length === 0 && (
        <p className="mt-2 text-[13px] text-muted">No marked emails are behind it any more.</p>
      )}
      {items !== null && items.length > 0 && (
        <ul aria-label="The marked emails" className="mt-2 flex flex-col gap-2">
          {items.map((item) => (
            <li key={item.message_id} className="text-[13px]">
              <p className="break-words text-ink">{item.subject}</p>
              <p className="text-xs break-words text-muted">
                {item.sender} · <time dateTime={item.received_at}>{formatWhen(item.received_at)}</time>
                {item.body_gone && " · text blanked after 30 days"}
              </p>
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

// ---- Project page: the "What your agents learned" card ----

export const NOTHING_LEARNED =
  "Nothing learned yet: when you mark emails Not important, your agents notice patterns and suggest them here.";

export function LearnedPanel({ slug }: { slug: string }) {
  const [load, set, reload] = useLessons(slug);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null); // the lesson whose delete confirm is open

  if (load.state === "hidden") return null;
  if (load.state === "ready" && !load.data.may_decide) return null;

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

  const shown =
    load.state === "ready" ? load.data.lessons.filter((l) => l.status === "active" || l.status === "off") : [];
  return (
    <Panel
      title="What your agents learned"
      meta={load.state === "ready" ? plural(shown.length, "lesson") : undefined}
      actions={
        load.state === "ready" && load.data.lessons.length > 0 ? (
          <button type="button" className={`ml-auto ${BUTTON}`} disabled={busy !== null} onClick={() => void exportAll()}>
            <Download className="size-4" aria-hidden="true" />
            Export
          </button>
        ) : undefined
      }
      bodyClassName=""
    >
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
      {load.state === "ready" && shown.length === 0 && (
        <p className="flex items-start gap-2 px-4 py-3.5 text-[13px] text-muted">
          <Lightbulb className="mt-0.5 size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
          {NOTHING_LEARNED}
        </p>
      )}
      {shown.length > 0 && (
        <ul aria-label="Lessons your agents use" className="divide-y divide-line">
          {shown.map((lesson) => (
            <li key={lesson.id} className="flex flex-col gap-2 px-4 py-3.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`${CHIP_BASE} ${CHIP_TONE[lesson.status === "active" ? "ok" : "plain"]}`}>
                  {lesson.status === "active" ? <Power className="size-3" aria-hidden="true" /> : <PowerOff className="size-3" aria-hidden="true" />}
                  {lesson.status === "active" ? "On" : "Off"}
                </span>
                {lesson.retire_suggested && (
                  <span
                    className={`${CHIP_BASE} ${CHIP_TONE.warn}`}
                    title="It has not helped lately, or you said Not this one to it more than once. You could switch it off or delete it."
                  >
                    Retire?
                  </span>
                )}
              </div>
              <p className="text-[13.5px] whitespace-pre-wrap break-words text-ink">{lesson.text}</p>
              <Facts lesson={lesson} />
              <p className="text-xs text-muted">
                Suggested {plural(lesson.used, "time")} · helped {plural(lesson.helped, "time")} · "Not this one"{" "}
                {plural(lesson.contradicted, "time")}
              </p>
              {lesson.retire_suggested && (
                <p className="text-xs text-body">
                  This lesson has not helped lately. You could switch it off or delete it.
                </p>
              )}
              {deleting === lesson.id ? (
                <div role="group" aria-label="Delete this lesson?" className={`${NOTE_PLAIN} flex flex-col gap-2`}>
                  <p>Delete this lesson? Your agents forget it. The emails you marked stay marked.</p>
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
                          "Switched off. Your agents stop suggesting it until you switch it on.",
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
                          "Switched on. Your agents suggest it again on Needs you.",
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
      )}
    </Panel>
  );
}
