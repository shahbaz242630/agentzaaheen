// The Folders tab with one thing more: a file of the visitor's own. In the real app a folder on the owner's computer
// is connected instead, and this demo reads nobody's computer.
import { FileUp, Trash2 } from "lucide-react";
import { type ComponentProps, useEffect, useRef, useState } from "react";
import { z } from "zod";

import { api } from "../../../dashboard/src/api";
import { FoldersPanel as RealFoldersPanel } from "../../../dashboard/src/components/FoldersPanel";
import { BTN, BTN_PRIMARY } from "../../../dashboard/src/components/ui/AgentsKit";
import { Panel } from "../../../dashboard/src/components/ui/Panel";
import { useFresh } from "./live";

export * from "../../../dashboard/src/components/FoldersPanel";

const HEADERS = { "X-AgentZaaheen-Request": "1" };
const MOST = 100 * 1024; // bytes, as the server takes them
const PROBLEM: Record<string, string> = {
  "file.too_large": "That file is too large. The most is 100 KB.",
  "file.empty": "That file is empty. Choose one with words or prices in it.",
  "file.type": "Choose a text, Markdown or CSV file.",
  "file.name": "That file's name could not be used. Give it a simple name and try again.",
  "file.not_text": "That file holds no plain text. Choose a text, Markdown or CSV file.",
  "file.not_csv": "That file could not be read as a table. Save it as CSV and try again.",
  "file.too_many_lines": "That file has too many lines. The most is 2,000.",
  "file.too_many": "There are five files already. Remove one of yours first.",
  "file.too_often": "Many files came from this network. Please try again in a while.",
  "file.busy": "The demo is busy with other files. Please try again in a moment.",
};

interface Taken {
  name: string;
  lines: number;
  prices: number;
  warning: string | null;
}

export function FoldersPanel(props: ComponentProps<typeof RealFoldersPanel>) {
  const [version, setVersion] = useState(0);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const shelf = useShelf(version);
  const room = shelf === null ? null : aboutRoom(shelf);
  const full = shelf !== null && shelf.files.length + shelf.kept >= shelf.most;

  async function bring(file: File) {
    if (file.size > MOST) {
      setNote(null);
      setProblem(PROBLEM["file.too_large"] ?? null); // nothing is sent
      return;
    }
    setBusy(true);
    setNote(null);
    setProblem(null);
    try {
      const answer = await fetch(`/api/files?name=${encodeURIComponent(file.name)}`, { method: "POST", headers: HEADERS, body: file });
      const told = (await answer.json()) as Taken & { detail?: string };
      if (answer.ok) {
        const prices = told.prices > 0 ? ` with ${String(told.prices)} ${told.prices === 1 ? "price" : "prices"} in it` : "";
        setNote(`Your agents can use ${told.name} now: ${String(told.lines)} ${told.lines === 1 ? "line" : "lines"}${prices}.${told.warning === null ? "" : ` ${told.warning}`}`);
        setVersion((n) => n + 1);
      } else {
        setProblem(PROBLEM[told.detail ?? ""] ?? "That file could not be used. Choose a text, Markdown or CSV file.");
      }
    } catch {
      setProblem("The demo could not be reached. Please try again.");
    }
    setBusy(false);
  }

  if (props.slug !== "desert-rose") return <RealFoldersPanel {...props} />;
  return (
    <div className="flex flex-col gap-3">
      <Panel title="Bring a file" bodyClassName="flex flex-col gap-3 p-4">
        <p className="text-[13px] text-body">
          Such as a price list. Your agents work with it from then on. Text, Markdown or CSV, at most 100 KB. Bring made-up
          data only: parts of it go to the AI that answers here, and it is deleted with your demo.
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" className={busy || full ? BTN : BTN_PRIMARY} disabled={busy || full} onClick={() => picker.current?.click()}>
            <FileUp className="size-4" aria-hidden="true" />
            {busy ? "Reading it…" : "Choose a file"}
          </button>
          <input
            ref={picker}
            type="file"
            aria-label="A file for your agents"
            accept=".txt,.md,.csv"
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file !== undefined) void bring(file);
            }}
          />
          {room !== null && <p className="min-w-0 flex-1 basis-60 text-[13px] text-body">{room}</p>}
        </div>
        {note !== null && (
          <p role="status" className="text-[13px] text-ink">
            {note}
          </p>
        )}
        {problem !== null && (
          <p role="alert" className="text-[13px] text-alert">
            {problem}
          </p>
        )}
        <Yours
          files={shelf?.files.filter((one) => !one.sample) ?? []}
          onRemoved={(name) => {
            setProblem(null);
            setNote(`${name} is removed. Your agents no longer use it.`);
            setVersion((n) => n + 1);
          }}
        />
      </Panel>
      <RealFoldersPanel key={version} {...props} />
    </div>
  );
}

const FILES = "/api/workspaces/desert-rose/files";
const Held = z.object({ files: z.array(z.object({ id: z.string(), name: z.string(), sample: z.boolean() })), most: z.number(), kept: z.number().default(0) });
type Kept = z.infer<typeof Held>["files"][number];
interface Shelf extends z.infer<typeof Held> {
  off: boolean; // the agents may not read the folder now
}

// What the folder holds, read again on every change; null until it is known.
function useShelf(version: number): Shelf | null {
  const fresh = useFresh();
  const [shelf, setShelf] = useState<Shelf | null>(null);
  useEffect(() => {
    let live = true;
    const read = async () => {
      const [answer, folders] = await Promise.all([fetch(FILES, { headers: { Accept: "application/json" } }), api.folders("desert-rose")]);
      return { ...Held.parse(await answer.json()), off: folders.folders.every((one) => one.setting === "off") };
    };
    read().then(
      (found) => {
        if (live) setShelf(found);
      },
      () => undefined, // the list below still shows every file, and the server still says no in words
    );
    return () => {
      live = false;
    };
  }, [fresh, version]);
  return shelf;
}

const NUMBER = ["no", "one", "two", "three", "four", "five", "six"];
const word = (n: number) => NUMBER[n] ?? String(n);

function aboutRoom({ files, most, kept, off }: Shelf): string | null {
  if (off && kept >= most) return `The folder is Off, so the agents read nothing in it. Its ${word(kept)} files are kept, the most this demo takes. Set the folder below to The demo's model to use or remove them.`;
  if (off) return "The folder is Off, so the agents read nothing in it. The files are kept. Bringing a file opens the folder again for the agents.";
  if (files.length < most) return null;
  const samples = files.filter((one) => one.sample).length;
  const rest = samples === 1 ? `; the sample price list is the ${most === 5 ? "fifth" : "last"}` : samples > 1 ? `; ${word(samples)} more are samples` : "";
  return `You can bring ${word(most - samples)} files${rest}. Remove one of yours to bring another.`;
}

// The visitor's own files, each with a way to take it back. The sample files belong to the made-up business.
function Yours({ files, onRemoved }: { files: readonly Kept[]; onRemoved: (name: string) => void }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function remove(file: Kept) {
    setBusy(true);
    setFailed(false);
    const answer = await fetch(`${FILES}/${encodeURIComponent(file.id)}/remove`, {
      method: "POST",
      headers: { ...HEADERS, "Content-Type": "application/json" },
      body: "{}",
    }).catch(() => null);
    if (answer?.ok === true) onRemoved(file.name);
    else setFailed(true);
    setBusy(false);
  }
  if (files.length === 0) return null;
  return (
    <div>
      <h3 className="text-[13px] font-medium text-ink">Your files</h3>
      <ul className="mt-1.5 divide-y divide-line rounded-md border border-line">
        {files.map((file) => (
          <li key={file.id} className="flex items-center gap-3 px-3 py-1.5 text-[13px] text-ink">
            <span className="min-w-0 flex-1 truncate font-mono">{file.name}</span>
            <button type="button" className={BTN} disabled={busy} aria-label={`Remove ${file.name}`} onClick={() => void remove(file)}>
              <Trash2 className="size-4" aria-hidden="true" />
              Remove
            </button>
          </li>
        ))}
      </ul>
      {failed && (
        <p role="alert" className="mt-1.5 text-[13px] text-alert">
          It was not removed. Please try again.
        </p>
      )}
    </div>
  );
}
