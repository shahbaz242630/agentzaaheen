// The chat follows its newest words. On a phone the chat stands under the page and shares its scroll bar, so there
// the page only moves for a question asked here, never because an earlier conversation was read back.
import type { Message } from "../../../dashboard/src/chatThreads";

const opened = new WeakSet<Element>();
const answeredHere = new Set<number>();

export function showChatEnd(end: HTMLElement | null, messages: readonly Message[]): void {
  if (end === null) return;
  const list = end.parentElement;
  if (list !== null) list.scrollTop = list.scrollHeight;
  const last = messages.at(-1);
  if (last?.pending === true || last?.growing === true) answeredHere.add(last.id);
  const first = !opened.has(end);
  opened.add(end);
  if (!first && last !== undefined && answeredHere.has(last.id)) end.scrollIntoView({ block: "nearest" });
}
