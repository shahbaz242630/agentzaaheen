// A native dialog over the page: it holds the focus, Escape closes it, and the focus goes back where it was.
import { type ReactNode, useEffect, useId, useRef } from "react";

// What had the focus last, outside any dialog of ours. Kept here because a button that is switched off loses it.
let lastFocused: HTMLElement | null = null;
document.addEventListener("focusin", ({ target }) => {
  if (target instanceof HTMLElement && target.closest("dialog") === null) lastFocused = target;
});

interface Props {
  title: string;
  onClose: () => void;
  // "ask": a small box in the middle. "sheet": a tall one at the right edge, the whole screen on a phone.
  shape?: "ask" | "sheet";
  wide?: boolean; // an "ask" with a list in it
  children: ReactNode;
}

const SHAPE = {
  ask: "m-auto w-[min(27rem,calc(100vw-2rem))] max-h-[calc(100dvh-2rem)] overflow-y-auto rounded-lg border",
  sheet: "my-0 mr-0 ml-auto h-dvh max-h-none w-full max-w-none overflow-y-auto border-l sm:w-[34rem]",
} as const;

export function Modal({ title, onClose, shape = "ask", wide = false, children }: Props) {
  const heading = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const box = dialog.current;
    const opener = lastFocused;
    if (box?.open === false) box.showModal();
    return () => {
      box?.close();
      // A moment later: the button that asked may be switched off until its answer is known.
      setTimeout(() => {
        if (document.activeElement === document.body && opener?.isConnected === true) opener.focus();
      }, 60);
    };
  }, []);
  return (
    <dialog
      ref={dialog}
      aria-labelledby={heading}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onMouseDown={(event) => {
        // Beside a sheet, that is on the page behind it. An "ask" waits for an answer.
        if (shape === "sheet" && event.target === event.currentTarget && event.clientX < event.currentTarget.getBoundingClientRect().left) onClose();
      }}
      className={`${SHAPE[shape]} ${wide ? "w-[min(34rem,calc(100vw-2rem))]!" : ""} border-line bg-panel p-5 text-ink shadow-float backdrop:bg-black/45`}
    >
      <h2 id={heading} className="pr-10 text-[17px] font-semibold tracking-[-0.015em]">
        {title}
      </h2>
      {children}
    </dialog>
  );
}
