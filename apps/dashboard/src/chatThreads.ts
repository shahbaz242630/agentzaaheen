import { api, type ChatAsk, type ChatDone, type ChatOpen, type ChatTurn } from "./api";

// A conversation per project (F19 slice 3; Chairman, 27 Oct 2026). Each chat (every workspace's, and
// the Board's) keeps its own messages here while the Chairman is signed in, so switching Zaaheen ↔
// Sandoq Kin and back keeps both, and an answer that arrives while another project is open is there
// on return. The first time a chat is opened its conversation is read back from the records. A new
// sign-in makes a new store (the server has ended every conversation by then), so it starts empty.

export interface Message {
  id: number;
  from: "you" | "agentzaaheen";
  text: string;
  pending?: boolean;
  growing?: boolean; // the answer is being written: its words so far are shown (streamed chat)
  stopping?: boolean; // Stop was pressed: words still arriving are no longer shown
  asks?: readonly ChatAsk[]; // questions before an action (ADR-SEC-019): answered only by the person's click
  done?: readonly ChatDone[]; // actions that ran at once under a standing "Always allow"
  opens?: readonly ChatOpen[] | undefined; // cards that open a screen, e.g. Connect (ADR-SEC-021): change nothing
}

// An answer with what it asks before acting, and what ran under a standing grant (ADR-SEC-019).
export interface Reply {
  text: string;
  asks: readonly ChatAsk[];
  done: readonly ChatDone[];
  opens?: readonly ChatOpen[] | undefined;
}

export interface Thread {
  messages: readonly Message[];
  waiting: boolean; // a question of this chat is being answered (or waits its turn)
  loading: boolean; // the conversation is being read back
  note: string | null; // a line about the conversation itself, never an answer
  lastAt: number | null; // when the last answer came (ms), for the 3 idle hours
  round: number; // bumped by New chat, so a late read-back never brings old turns back
}

export const SAMPLE_NOTE = "(Some of the numbers behind this answer are sample data.)";
// An answer that quoted the product documents: those are real; only the project's cards are sample data.
export const DOCUMENT_SAMPLE_NOTE =
  "(What is quoted from the documents is real. The dashboard cards are sample data.)";
export const IDLE_MS = 3 * 60 * 60 * 1000; // as the server: 3 h without a question starts a new one
export const LOAD_FAILED = "The earlier conversation could not be loaded. New questions still work.";
export const IDLE_ENDED = "The earlier conversation ended after 3 hours with no questions. It is kept as a record.";
export const NEW_FAILED = "A new chat could not be started (the records could not be reached). Try again.";
export const STOPPING = "Stopping…";
export const THINKING = "Thinking…";
export const STOP_FAILED = "The question could not be stopped (the dashboard did not answer). It may still finish.";

const EMPTY: Thread = { messages: [], waiting: false, loading: false, note: null, lastAt: null, round: 0 };

export class ChatThreads {
  private readonly threads = new Map<string | null, Thread>();
  private readonly listeners = new Set<() => void>();
  private nextId = 1;

  constructor(private readonly now: () => number = Date.now) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  // The chat of one workspace (null: the Board's). The same object until it changes.
  get = (workspace: string | null): Thread => this.threads.get(workspace) ?? EMPTY;

  private change(workspace: string | null, update: (thread: Thread) => Thread): void {
    this.threads.set(workspace, update(this.get(workspace)));
    for (const listener of this.listeners) listener();
  }

  private turnMessages(turn: ChatTurn): Message[] {
    const answer = turn.from_sample ? `${turn.answer}\n\n${SAMPLE_NOTE}` : turn.answer;
    return [
      { id: this.nextId++, from: "you", text: turn.question },
      { id: this.nextId++, from: "agentzaaheen", text: answer },
    ];
  }

  // Read back the conversation going on, the first time this chat is opened.
  open(workspace: string | null): void {
    if (this.threads.has(workspace)) return;
    this.change(workspace, (thread) => ({ ...thread, loading: true }));
    const round = this.get(workspace).round;
    api.conversation(workspace).then(
      (kept) => {
        if (this.get(workspace).round !== round) return; // New chat came first
        const earlier = kept.turns.flatMap((turn) => this.turnMessages(turn));
        const last = kept.turns.at(-1);
        this.change(workspace, (thread) => ({
          ...thread,
          loading: false,
          // Anything asked while it loaded comes after the earlier turns.
          messages: [...earlier, ...thread.messages],
          lastAt: thread.lastAt ?? (last === undefined ? null : Date.parse(last.at)),
        }));
      },
      () => {
        this.change(workspace, (thread) => ({ ...thread, loading: false, note: LOAD_FAILED }));
      },
    );
  }

  // A reply the page gives by itself (no model connected): shown, never sent or kept.
  say(workspace: string | null, question: string, reply: string): void {
    this.change(workspace, (thread) => ({
      ...thread,
      messages: [
        ...thread.messages,
        { id: this.nextId++, from: "you", text: question },
        { id: this.nextId++, from: "agentzaaheen", text: reply },
      ],
    }));
  }

  // Ask the model. `answer` gives the reply in words (with its questions before acting), a failure too; it must
  // not throw. While it comes, it may `grow` the answer with its words so far ("" when they were taken back);
  // the reply it ends with replaces them.
  send(
    workspace: string | null,
    question: string,
    answer: (grow: (text: string) => void) => Promise<string | Reply>,
  ): void {
    const before = this.get(workspace);
    if (before.waiting) return;
    const idle = before.lastAt !== null && this.now() - before.lastAt >= IDLE_MS;
    const id = this.nextId++;
    const asked: Message = { id: this.nextId++, from: "you", text: question };
    this.change(workspace, (thread) => ({
      ...thread,
      waiting: true,
      note: idle ? IDLE_ENDED : thread.note,
      messages: [
        ...(idle ? [] : thread.messages),
        asked,
        { id, from: "agentzaaheen", text: THINKING, pending: true },
      ],
    }));
    const round = before.round;
    const settle = (reply: string | Reply) => {
      if (this.get(workspace).round !== round) return; // New chat came first: this answer is not shown
      const shown: Message =
        typeof reply === "string"
          ? { id, from: "agentzaaheen", text: reply }
          : { id, from: "agentzaaheen", text: reply.text, asks: reply.asks, done: reply.done, opens: reply.opens };
      this.change(workspace, (thread) => ({
        ...thread,
        waiting: false,
        lastAt: this.now(),
        messages: thread.messages.map((m) => (m.id === id ? shown : m)),
      }));
    };
    const grow = (text: string) => {
      if (this.get(workspace).round !== round) return; // New chat came first
      this.change(workspace, (thread) => ({
        ...thread,
        messages: thread.messages.map((m) =>
          m.id === id && m.pending === true && m.stopping !== true
            ? { ...m, text: text === "" ? THINKING : text, growing: text !== "" }
            : m,
        ),
      }));
    };
    answer(grow).then(settle, () => {
      settle("Something went wrong asking the model. Nothing was changed.");
    });
  }

  // Stop: the server drops this chat's question (the model stops working on it); the answer that was
  // coming then says it was stopped. Nothing of a stopped question is kept.
  async stop(workspace: string | null): Promise<boolean> {
    if (!this.get(workspace).waiting) return true;
    this.change(workspace, (thread) => ({
      ...thread,
      messages: thread.messages.map((m) =>
        m.pending === true ? { ...m, text: STOPPING, growing: false, stopping: true } : m,
      ),
    }));
    try {
      await api.stopChat(workspace);
      return true;
    } catch {
      this.change(workspace, (thread) => ({ ...thread, note: STOP_FAILED }));
      return false;
    }
  }

  // New chat: a question still being answered is stopped first; then the server ends the conversation
  // (its record stays), and this chat clears.
  async newChat(workspace: string | null): Promise<void> {
    if (!(await this.stop(workspace))) return;
    try {
      await api.newChat(workspace);
    } catch {
      this.change(workspace, (thread) => ({ ...thread, note: NEW_FAILED }));
      return;
    }
    // A stopped answer that still comes back belongs to the old chat, never this one.
    this.change(workspace, (thread) => ({ ...EMPTY, round: thread.round + 1 }));
  }
}
