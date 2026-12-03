import { MessageSquare } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type BoardMessage } from "../api";

// The project's message board (ADR-038, F14 slice 1): notes agents leave each other and the Board.
// Requests and discussion, never orders. Every message passed the leak check before it was kept.
// The words were written by an agent or the Chairman: shown as plain text, never as markup.

// A read that fails says so quietly (it is background information, not something to act on now).
function said(failure: unknown): string {
  if (failure instanceof ApiError && failure.status === 503) return "The laptop database did not answer. Is it running?";
  return "The message board could not be read. Please try again.";
}

// "research-competitors" -> "Research competitors"
function roleName(role: string | null): string {
  if (role === null) return "An agent";
  const words = role.replaceAll("-", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function who(message: BoardMessage): string {
  return message.author === "chairman" ? "You" : `${roleName(message.role)} agent`;
}

interface Props {
  slug: string;
  name: string;
}

export function BoardPanel({ slug, name }: Props) {
  const [items, setItems] = useState<BoardMessage[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api.board(slug).then(
      (data) => {
        if (live) setItems(data);
      },
      (failure: unknown) => {
        if (live) {
          setItems([]);
          setProblem(said(failure));
        }
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  if (items === null) return <p className="text-sm text-muted">Loading the message board…</p>;

  return (
    <section aria-labelledby="board" className="flex flex-col gap-3">
      <h2 id="board" className="flex items-center gap-2 font-semibold text-ink">
        <MessageSquare aria-hidden="true" className="size-4" />
        Message board
      </h2>
      <p className="text-sm text-muted">
        Notes {name}'s agents leave each other and you: requests and discussion, never orders. Each one was checked
        for keys, passwords and customer details before it was kept.
      </p>
      {problem && (
        <p role="status" className="text-sm text-danger">
          {problem}
        </p>
      )}
      {items.length === 0 && !problem && <p className="text-sm text-muted">No messages yet.</p>}
      {items.length > 0 && (
        <ul className="flex flex-col gap-2">
          {items.map((message) => (
            <li key={message.id} className="rounded-lg border border-line bg-panel p-3">
              <p className="text-xs text-muted">
                <span className="font-medium text-ink">{who(message)}</span>
                {" · "}
                {message.kind === "request" ? "Request" : "Discussion"}
                {" · "}
                <time dateTime={message.posted_at}>{new Date(message.posted_at).toLocaleString()}</time>
              </p>
              <p className="mt-1 whitespace-pre-wrap break-words text-sm text-ink">{message.body}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
