// "Add a project", where the real app has it. In the demo it adds one of the sample businesses: no name of one's own,
// no repository, no key and no upload.
import { Building2, Plus } from "lucide-react";
import { type FC, useState } from "react";

import { BUTTON, BUTTON_PRIMARY } from "../../../dashboard/src/components/ui/controlStyles";
import { notDone } from "./demoWords";
import { openPlace, pointAt } from "./guideState";
import { Modal } from "./Modal";
import { Pic, Thin, Tick } from "./SetupParts";
import { readSetup, useSetup } from "./setupState";

export type { Added } from "../../../dashboard/src/components/AddProject";

const CONNECTS_MS = 1000; // as long as the line below takes to fill
const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// The real page also hands over what to do once a project is there (``onAdded``); here the new card is shown.
export const AddProject: FC<{ onAdded?: unknown }> = () => {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={`${BUTTON} min-h-9 self-start whitespace-nowrap`}
        onClick={() => {
          setOpen(true);
        }}
      >
        <Plus aria-hidden="true" className="size-4" />
        Add a project
      </button>
      {open && (
        <Choose
          onClose={() => {
            setOpen(false);
          }}
        />
      )}
    </>
  );
};

function Choose({ onClose }: { onClose: () => void }) {
  const samples = useSetup()?.samples ?? [];
  const left = samples.filter((one) => !one.added);
  const [picked, setPicked] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const chosen = left.find((one) => one.id === picked);

  async function add(id: string) {
    setBusy(true);
    setProblem(null);
    try {
      await wait(CONNECTS_MS);
      const answer = await fetch(`/api/setup/others/${encodeURIComponent(id)}`, {
        method: "POST",
        headers: { "X-AgentZaaheen-Request": "1" },
      });
      if (!answer.ok) throw new Error(String(answer.status));
      await readSetup();
      window.dispatchEvent(new Event("focus")); // Home and the menu read their projects again
      onClose();
      await openPlace("Home");
      await pointAt(`#business-${id}`);
    } catch {
      setProblem(notDone(null, "That did not work, and nothing was added. Please try again."));
      setBusy(false);
    }
  }

  if (left.length === 0) {
    return (
      <Modal title="All sample businesses are added" onClose={onClose}>
        <p className="mt-2 text-[13.5px] text-body">
          This demo has no more of them. In your own install you add any project of yours, each with its own team and its
          own data.
        </p>
        <div className="mt-5 flex justify-end">
          <button type="button" className={`${BUTTON_PRIMARY} min-h-10`} onClick={onClose}>
            Close
          </button>
        </div>
      </Modal>
    );
  }
  return (
    <Modal
      title="Which business do you want to add?"
      wide
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <p className="mt-1.5 text-[13.5px] text-body">
        These are sample businesses with made-up data. Nothing real is connected. In your own install you add your own.
      </p>
      <fieldset disabled={busy} className="mt-4">
        <legend className="sr-only">Sample businesses</legend>
        <div className="divide-y divide-line overflow-hidden rounded-[10px] border border-line">
          {samples.map((one) => (
            <label
              key={one.id}
              className={`flex items-start gap-3 px-3.5 py-3 transition-colors has-focus-visible:outline-2 has-focus-visible:-outline-offset-2 has-focus-visible:outline-brand ${one.added ? "" : "cursor-pointer hover:bg-tile-hover"}`}
            >
              <Pic icon={Building2} done={one.added} />
              <span className="min-w-0 flex-1">
                <span className="block text-[14px] font-medium text-ink">{one.name}</span>
                <span className="block text-[13px] text-muted">{one.kind}</span>
                <span className="mt-1 block text-[12.5px] leading-snug text-body">Its team: {one.team.join(", ")}</span>
              </span>
              {one.added ? (
                <span className="flex shrink-0 items-center gap-1.5 text-[13px] text-ok">
                  <Tick still className="size-3.5 text-ok" />
                  Added
                </span>
              ) : (
                <input
                  type="radio"
                  name="sample-business"
                  className="mt-0.5 size-[17px] shrink-0 cursor-pointer accent-brand outline-none"
                  checked={picked === one.id}
                  onChange={() => {
                    setPicked(one.id);
                  }}
                />
              )}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="mt-3 min-h-9" role="status">
        {busy && (
          <>
            <p className="mb-2 text-[13px] text-body">Connecting {chosen?.name} as a sample…</p>
            <Filling />
          </>
        )}
        {problem !== null && <p className="text-[13px] text-alert">{problem}</p>}
      </div>
      <div className="mt-2 flex flex-wrap justify-end gap-2">
        <button type="button" disabled={busy} className={`${BUTTON} min-h-10`} onClick={onClose}>
          Cancel
        </button>
        <button
          type="button"
          disabled={busy || chosen === undefined}
          className={`${BUTTON_PRIMARY} min-h-10`}
          onClick={() => {
            if (chosen !== undefined) void add(chosen.id);
          }}
        >
          {busy ? "Adding…" : chosen === undefined ? "Choose one" : `Add ${chosen.name}`}
        </button>
      </div>
    </Modal>
  );
}

const Filling = () => (
  <div className="add-fills">
    <Thin done={1} going />
  </div>
);
