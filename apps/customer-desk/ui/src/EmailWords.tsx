// An email's own words, opened where the Email tab lists it: before a reply to it is written, one wants to read it.
import { ChevronRight } from "lucide-react";
import { useEffect, useState } from "react";
import { z } from "zod";

import { LINK_BUTTON } from "../../../dashboard/src/components/ui/controlStyles";

const Desk = z.object({ emails: z.array(z.object({ id: z.string(), body: z.string() })) });

async function wordsOf(id: string): Promise<string | null> {
  const answer = await fetch("/api/desk", { headers: { Accept: "application/json" } });
  if (!answer.ok) throw new Error(String(answer.status));
  return Desk.parse(await answer.json()).emails.find((one) => one.id === id)?.body ?? null;
}

// ``open``: a reply to it is being written, so its words stand there by themselves.
export function EmailWords({ slug, id, open: writing = false }: { slug: string; id: string; open?: boolean }) {
  const [chosen, setChosen] = useState<boolean | null>(null);
  const [words, setWords] = useState<string | "failed" | null>(null);
  const open = chosen ?? writing;
  const wanted = open && words === null;
  useEffect(() => {
    if (!wanted) return;
    let live = true;
    wordsOf(id).then(
      (found) => {
        if (live) setWords(found ?? "failed");
      },
      () => {
        if (live) setWords("failed");
      },
    );
    return () => {
      live = false;
    };
  }, [wanted, id]);
  if (slug !== "desert-rose") return null; // a sample business keeps only the list of its emails
  return (
    <div className="mt-1">
      <button
        type="button"
        aria-expanded={open}
        className={`inline-flex min-h-7 items-center gap-1 text-[13px] ${LINK_BUTTON}`}
        onClick={() => {
          if (words === "failed") setWords(null);
          setChosen(!open);
        }}
      >
        <ChevronRight className={`size-3.5 transition-transform ${open ? "rotate-90" : ""}`} aria-hidden="true" />
        {open ? "Close the email" : "Read the email"}
      </button>
      {open && (
        <p className="mt-1 max-h-72 overflow-y-auto rounded-md border border-line bg-well px-3 py-2.5 text-[13px] wrap-anywhere whitespace-pre-wrap text-ink">
          {words === null ? "Opening it…" : words === "failed" ? "This email could not be opened. Please try again." : words}
        </p>
      )}
    </div>
  );
}
