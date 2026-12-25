// The whole platform with an honest tag on every part. The words come from the server (desk/abilities.py).
import { ArrowRight, CircleCheck, CircleDashed, type LucideIcon, X } from "lucide-react";
import { useEffect, useState } from "react";
import { z } from "zod";

import { type ChipTone, FOCUS_RING } from "../../../dashboard/src/components/ui/controlStyles";
import { StateTag } from "../../../dashboard/src/components/ui/StateTag";
import { Modal } from "./Modal";

const Label = z.enum(["works_now", "being_built", "planned"]);
const Platform = z.object({
  labels: z.array(z.object({ id: Label, name: z.string() })),
  abilities: z.array(z.object({ id: z.string(), name: z.string(), label: Label, what: z.string() })),
});
type Platform = z.infer<typeof Platform>;

const LOOK: Record<z.infer<typeof Label>, { icon: LucideIcon; tone: ChipTone; says: string }> = {
  works_now: { icon: CircleCheck, tone: "ok", says: "You can press these here, now." },
  being_built: { icon: CircleDashed, tone: "warn", says: "On our platform, but not connected in this demo." },
  planned: { icon: ArrowRight, tone: "plain", says: "Not built yet." },
};

export function WhatWorks({ onClose }: { onClose: () => void }) {
  const [platform, setPlatform] = useState<Platform | "failed" | null>(null);
  useEffect(() => {
    let live = true;
    void fetch("/api/platform")
      .then(async (answer) => Platform.parse(await answer.json()))
      .then(
        (found) => {
          if (live) setPlatform(found);
        },
        () => {
          if (live) setPlatform("failed");
        },
      );
    return () => {
      live = false;
    };
  }, []);

  return (
    <Modal title="What works today" shape="sheet" onClose={onClose}>
      <button
        type="button"
        aria-label="Close"
        onClick={onClose}
        className={`fixed top-3 right-4 grid size-10 place-items-center rounded-md bg-panel text-muted hover:bg-raised hover:text-ink ${FOCUS_RING}`}
      >
        <X className="size-5" aria-hidden="true" />
      </button>
      <p className="mt-1.5 max-w-[60ch] text-[13.5px] text-body">
        One Board leads many agents. They learn from your corrections, and nothing is sent or changed without your yes.
      </p>
      {platform === null && <p className="mt-6 text-[13px] text-muted">Loading…</p>}
      {platform === "failed" && (
        <p role="alert" className="mt-6 text-[13px] text-alert">
          The list could not be loaded. Please close this and try again.
        </p>
      )}
      {platform !== null &&
        platform !== "failed" &&
        platform.labels.map((label) => {
          const look = LOOK[label.id];
          return (
            <section key={label.id} aria-labelledby={`works-${label.id}`} className="mt-7">
              <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
                <h3 id={`works-${label.id}`} className="font-medium">
                  <StateTag tone={look.tone} icon={look.icon}>
                    {label.name}
                  </StateTag>
                </h3>
                <p className="text-[12.5px] text-muted">{look.says}</p>
              </div>
              <ul className="mt-2.5 divide-y divide-line border-y border-line">
                {platform.abilities
                  .filter((one) => one.label === label.id)
                  .map((one) => (
                    <li key={one.id} className="grid gap-x-4 gap-y-0.5 py-2.5 sm:grid-cols-[10.5rem_1fr]">
                      <span className="text-[13.5px] font-medium text-ink">{one.name}</span>
                      <span className="text-[13px] text-body">{one.what}</span>
                    </li>
                  ))}
              </ul>
            </section>
          );
        })}
    </Modal>
  );
}
