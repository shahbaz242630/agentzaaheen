// In the real app a risky step is signed with a passkey (Windows Hello, a fingerprint, a phone). Judges share one
// login and have no passkey, so here a dialog asks instead. The rest is the real path: the server first makes
// options for exactly one action, and accepts only an answer to those options, once.
import { useEffect, useState } from "react";

import { BUTTON, BUTTON_PRIMARY } from "../../../dashboard/src/components/ui/controlStyles";
import { Modal } from "./Modal";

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

  useEffect(() => {
    show = (next) => {
      setAsked((before) => {
        before?.answer(false); // one question at a time: an older one that is still open gets a no
        return next;
      });
    };
    return () => {
      show = null;
    };
  }, []);

  if (asked === null) return null;
  const answer = (yes: boolean) => {
    asked.answer(yes);
    setAsked(null);
  };
  return (
    <Modal
      key={asked.challenge}
      title="Your yes, please"
      onClose={() => {
        answer(false);
      }}
    >
      <p className="mt-2 text-[13.5px] wrap-anywhere whitespace-pre-line text-ink">
        {asked.says ?? "This step needs the owner's yes."}
      </p>
      <p className="mt-2 text-[12.5px] text-muted">
        In your own install you sign this with a passkey, such as Windows Hello, a fingerprint or your phone. Here a
        click is enough.
      </p>
      <div className="mt-5 flex flex-wrap justify-end gap-2">
        <button
          type="button"
          className={`${BUTTON} min-h-10`}
          onClick={() => {
            answer(false);
          }}
        >
          Not now
        </button>
        <button
          type="button"
          className={`${BUTTON_PRIMARY} min-h-10`}
          onClick={() => {
            answer(true);
          }}
        >
          Yes, do it
        </button>
      </div>
    </Modal>
  );
}
