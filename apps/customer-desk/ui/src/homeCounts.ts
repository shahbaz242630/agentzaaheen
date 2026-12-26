// Home's "Action required" counts what the project's own head counts: emails left to a person together with the
// replies that wait, and results together with lessons. The real Home leaves the replies and lessons out.
import { api, type ChainResults, type EmailsWaiting } from "../../../dashboard/src/api";

export async function emailsAndReplies(slug: string): Promise<EmailsWaiting> {
  const [emails, replies] = await Promise.all([api.emailsWaiting(slug), api.emailDraftCount(slug)]);
  return { ...emails, waiting: emails.waiting + replies };
}

export async function resultsAndLessons(slug: string): Promise<ChainResults> {
  const [results, learned] = await Promise.all([api.chainResults(slug), api.lessons(slug)]);
  const open = learned.lessons.filter((lesson) => lesson.status === "candidate").length;
  return { ...results, undecided: results.undecided + open };
}
