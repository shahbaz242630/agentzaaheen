// The Folders tab with one thing more: a file of the visitor's own. In the real app a folder on the owner's computer
// is connected instead, and this demo reads nobody's computer.
import { FileUp, Trash2 } from "lucide-react";
import { type ComponentProps, useEffect, useRef, useState } from "react";
import { z } from "zod";

import { FoldersPanel as RealFoldersPanel } from "../../../dashboard/src/components/FoldersPanel";
import { BTN, BTN_PRIMARY } from "../../../dashboard/src/components/ui/AgentsKit";
import { Panel } from "../../../dashboard/src/components/ui/Panel";
import { useFresh } from "./live";

export * from "../../../dashboard/src/components/FoldersPanel";

const HEADERS = { "X-AgentZaaheen-Request": "1" };
const MOST = 100 * 1024; // bytes, as the server takes them
const PROBLEM: Record<string, string> = {
  "file.too_large": "That file is too large. The most is 100 KB.",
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
        <div>
          <button type="button" className={busy ? BTN : BTN_PRIMARY} disabled={busy} onClick={() => picker.current?.click()}>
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
          key={version}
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
const Held = z.object({ files: z.array(z.object({ id: z.string(), name: z.string(), sample: z.boolean() })) });
type Kept = z.infer<typeof Held>["files"][number];

// The visitor's own files, each with a way to take it back. The sample files belong to the made-up business.
function Yours({ onRemoved }: { onRemoved: (name: string) => void }) {
  const fresh = useFresh();
  const [files, setFiles] = useState<Kept[]>([]);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    void fetch(FILES, { headers: { Accept: "application/json" } })
      .then(async (answer) => Held.parse(await answer.json()).files.filter((one) => !one.sample))
      .then(
        (found) => {
          if (live) setFiles(found);
        },
        () => undefined, // the list below still shows every file
      );
    return () => {
      live = false;
    };
  }, [fresh]);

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
