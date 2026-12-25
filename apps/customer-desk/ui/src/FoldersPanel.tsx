// The Folders tab with one thing more: a file of the visitor's own. In the real app a folder on the owner's computer
// is connected instead, and this demo reads nobody's computer.
import { FileUp } from "lucide-react";
import { type ComponentProps, useRef, useState } from "react";

import { FoldersPanel as RealFoldersPanel } from "../../../dashboard/src/components/FoldersPanel";
import { BTN, BTN_PRIMARY } from "../../../dashboard/src/components/ui/AgentsKit";
import { Panel } from "../../../dashboard/src/components/ui/Panel";

export * from "../../../dashboard/src/components/FoldersPanel";

const HEADERS = { "X-AgentZaaheen-Request": "1" };
const PROBLEM: Record<string, string> = {
  "file.too_large": "That file is too large. The most is 100 KB.",
  "file.too_many": "There are five files already. Start the demo again to bring others.",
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
    setBusy(true);
    setNote(null);
    setProblem(null);
    try {
      const answer = await fetch(`/api/files?name=${encodeURIComponent(file.name)}`, { method: "POST", headers: HEADERS, body: file });
      const told = (await answer.json()) as Taken & { detail?: string };
      if (answer.ok) {
        const prices = told.prices > 0 ? ` with ${String(told.prices)} prices in it` : "";
        setNote(`Your agents can use ${told.name} now: ${String(told.lines)} lines${prices}.${told.warning === null ? "" : ` ${told.warning}`}`);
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
      </Panel>
      <RealFoldersPanel key={version} {...props} />
    </div>
  );
}
