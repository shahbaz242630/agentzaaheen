// Home's "Action required" counts what the project's own head counts: emails left to a person together with the
// replies that wait, results together with lessons, and the agents' questions. The real Home leaves the last three out.
import { api, type ChainResults, type EmailsWaiting } from "../../../dashboard/src/api";
import { askingCount } from "../../../dashboard/src/components/BoardPanel";

export async function emailsAndReplies(slug: string): Promise<EmailsWaiting> {
  const [emails, replies] = await Promise.all([api.emailsWaiting(slug), api.emailDraftCount(slug)]);
  return { ...emails, waiting: emails.waiting + replies };
}

// ``undecided`` is all of them, as every count of what waits adds it up; ``asked`` is the questions' part of it.
interface Counted extends ChainResults {
  asked: number;
}

export async function resultsAndLessons(slug: string): Promise<Counted> {
  const [results, learned, board] = await Promise.all([api.chainResults(slug), api.lessons(slug), api.board(slug)]);
  const open = learned.lessons.filter((lesson) => lesson.status === "candidate").length;
  const asked = askingCount(board);
  return { ...results, undecided: results.undecided + open + asked, asked };
}

// The questions among them: they have a line of their own under Action required.
export const askedIn = (found: ChainResults | "failed" | undefined): number =>
  found === undefined || found === "failed" ? 0 : ((found as Partial<Counted>).asked ?? 0);
