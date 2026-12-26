// One slim line over the real app: this is a demo and its data is made up. Buttons: the guide, what works, start again.
import { Flag, ListChecks, RotateCcw, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { BUTTON, BUTTON_GHOST, BUTTON_PRIMARY } from "../../../dashboard/src/components/ui/controlStyles";
import { restartGuide, showGuide, useGuide } from "./guideState";
import { Modal } from "./Modal";
import { forgetPlace } from "./setupPlace";
import { setSignedIn, useSettingUp, useSignedIn } from "./signedIn";
import { WhatWorks } from "./WhatWorks";

const SMALL = `${BUTTON_GHOST} min-h-8 whitespace-nowrap max-[859.98px]:min-h-9 max-[859.98px]:px-2 max-[859.98px]:[&_svg]:hidden`;

export function DemoBar() {
  const signedIn = useSignedIn();
  const settingUp = useSettingUp(); // the guide is about the dashboard, so it waits until that is open
  const guide = useGuide();
  const [scripted, setScripted] = useState(false);
  const [open, setOpen] = useState<"works" | "again" | null>(null);

  useEffect(() => {
    let live = true;
    void fetch("/api/demo")
      .then((answer) => answer.json())
      .then(
        (told: { scripted?: boolean }) => {
          if (live) setScripted(told.scripted === true);
        },
        () => undefined, // the page itself says when the demo cannot be reached
      );
    void fetch("/api/session")
      .then((answer) => answer.json())
      .then(
        (told: { signed_in?: boolean }) => {
          if (live && told.signed_in === true) setSignedIn(true);
        },
        () => undefined,
      );
    return () => {
      live = false;
    };
  }, []);

  const close = () => {
    setOpen(null);
  };
  return (
    <aside
      aria-label="About this demo"
      className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1.5 border-b border-line-strong bg-raised px-4 py-1.5 text-[12.5px] text-body"
    >
      <p className="min-w-0 flex-1 basis-56">
        <strong className="font-semibold text-ink">This is a demo with made-up data.</strong>{" "}
        {scripted && <span className="text-ink">Its answers are scripted, not a real AI.</span>}
      </p>
      {signedIn && (
        <div className="flex gap-2">
          {!settingUp && (
            <button
              type="button"
              className={SMALL}
              aria-pressed={guide.open}
              onClick={() => {
                showGuide(!guide.open);
              }}
            >
              <Flag className="size-3.5" aria-hidden="true" />
              Start here
            </button>
          )}
          <button
            type="button"
            className={SMALL}
            onClick={() => {
              setOpen("works");
            }}
          >
            <ListChecks className="size-3.5" aria-hidden="true" />
            What works today
          </button>
          <button
            type="button"
            className={SMALL}
            onClick={() => {
              setOpen("again");
            }}
          >
            <RotateCcw className="size-3.5" aria-hidden="true" />
            Start again
          </button>
        </div>
      )}
      {open === "works" && <WhatWorks onClose={close} />}
      {open === "again" && <StartAgain onClose={close} />}
    </aside>
  );
}

function StartAgain({ onClose }: { onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function reset() {
    setBusy(true);
    setProblem(null);
    try {
      const answer = await fetch("/api/desk/reset", { method: "POST", headers: { "X-AgentZaaheen-Request": "1" } });
      if (answer.ok || answer.status === 401) {
        restartGuide();
        forgetPlace();
        window.location.reload(); // 401: the demo ended meanwhile, and the page then asks to sign in
        return;
      }
      setProblem("The demo did not start again. Please try once more.");
    } catch {
      setProblem("The demo could not be reached. Please check your connection and try again.");
    }
    setBusy(false);
  }

  return (
    <Modal title="Start the demo again?" onClose={onClose}>
      <p className="mt-2 text-[13.5px] text-body">
        All you did here is cleared: replies, posts, lessons, files, chats and settings. You get the demo as it was when
        you first signed in.
      </p>
      {problem !== null && (
        <p role="alert" className="mt-3 flex items-start gap-1.5 text-[13px] text-alert">
          <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          {problem}
        </p>
      )}
      <div className="mt-5 flex flex-wrap justify-end gap-2">
        <button type="button" className={`${BUTTON} min-h-10`} onClick={onClose}>
          Keep going
        </button>
        <button type="button" disabled={busy} className={`${BUTTON_PRIMARY} min-h-10`} onClick={() => void reset()}>
          {busy ? "Starting again…" : "Start again"}
        </button>
      </div>
    </Modal>
  );
}
