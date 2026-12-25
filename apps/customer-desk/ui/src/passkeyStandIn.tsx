// In the real app a risky step is signed with a passkey (Windows Hello, a fingerprint, a phone). Judges share one
// login and have no passkey, so here a dialog asks instead. The rest is the real path: the server first makes
// options for exactly one action, and accepts only an answer to those options, once.
import { useEffect, useRef, useState } from "react";

import { BUTTON_PRIMARY } from "../../../dashboard/src/components/ui/controlStyles";

interface DemoOptions {
  challenge: string;
  says?: string;
}
interface Asked extends DemoOptions {
  answer: (yes: boolean) => void;
}

let show: ((asked: Asked) => void) | null = null;

class DemoCredential {
  constructor(private readonly challenge: string) {}
  static parseRequestOptionsFromJSON(options: unknown): unknown {
    return options;
  }
  static parseCreationOptionsFromJSON(options: unknown): unknown {
    return options;
  }
  toJSON(): unknown {
    return { demo: true, challenge: this.challenge };
  }
}

function ask(request?: { publicKey?: unknown }): Promise<unknown> {
  const options = request?.publicKey as DemoOptions | undefined;
  return new Promise((resolve, reject) => {
    if (options === undefined || show === null) {
      reject(new DOMException("closed", "NotAllowedError"));
      return;
    }
    show({
      ...options,
      answer: (yes) => {
        if (yes) resolve(new DemoCredential(options.challenge));
        else reject(new DOMException("closed", "NotAllowedError"));
      },
    });
  });
}

export function installStandIn(): void {
  Object.defineProperty(window, "PublicKeyCredential", { value: DemoCredential, configurable: true });
  Object.defineProperty(navigator, "credentials", { value: { get: ask, create: ask }, configurable: true });
}

export function ConfirmHost() {
  const [asked, setAsked] = useState<Asked | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    show = setAsked;
    return () => {
      show = null;
    };
  }, []);
  useEffect(() => {
    if (asked !== null) dialog.current?.showModal();
  }, [asked]);

  function answer(yes: boolean) {
    dialog.current?.close();
    asked?.answer(yes);
    setAsked(null);
  }

  if (asked === null) return null;
  return (
    <dialog
      ref={dialog}
      aria-labelledby="demo-confirm-title"
      onCancel={(event) => {
        event.preventDefault();
        answer(false);
      }}
      className="m-auto w-[min(26rem,calc(100vw-2rem))] rounded-lg border border-line bg-panel p-5 text-ink shadow-panel backdrop:bg-black/40"
    >
      <h2 id="demo-confirm-title" className="text-[17px] font-semibold">
        Your yes, please
      </h2>
      <p className="mt-2 text-[13.5px] text-body">{asked.says ?? "This step needs the owner's yes."}</p>
      <p className="mt-2 text-[12.5px] text-muted">
        In a customer&apos;s own install this is signed with a passkey: a fingerprint, a face or a PIN.
      </p>
      <div className="mt-4 flex justify-end gap-2">
        <button
          type="button"
          className="min-h-10 rounded-md px-3.5 text-[13.5px] text-body hover:text-ink"
          onClick={() => {
            answer(false);
          }}
        >
          Not now
        </button>
        <button
          type="button"
          className={`${BUTTON_PRIMARY} px-4 py-2`}
          onClick={() => {
            answer(true);
          }}
        >
          Yes, do it
        </button>
      </div>
    </dialog>
  );
}
