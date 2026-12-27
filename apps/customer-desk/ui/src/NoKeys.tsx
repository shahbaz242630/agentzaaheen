// Every visitor uses the same login, so no screen here may ask for a key, a token or a password. These parts take
// the place of the ones that would.
import { LockKeyhole, PlugZap } from "lucide-react";
import { type ReactNode, useEffect, useRef } from "react";

import type { ModelChoice } from "../../../dashboard/src/api";
import { BUTTON, NOTE_PLAIN } from "../../../dashboard/src/components/ui/controlStyles";
import { KeyTitle } from "../../../dashboard/src/components/ui/KeySaved";
import { Panel } from "../../../dashboard/src/components/ui/Panel";

export function NoKeyNote({ children }: { children?: ReactNode }) {
  return (
    <p className={`flex items-start gap-2 ${NOTE_PLAIN}`}>
      <LockKeyhole className="mt-0.5 size-4 shrink-0 text-muted" aria-hidden="true" />
      <span>
        {children ?? "Not available in this demo: it never asks for a key. In your own install you paste it here once and it is sealed."}
      </span>
    </p>
  );
}

const STEPS = [
  "Make a key at the service that can only read. The app shows each step, or you sign in to your mailbox.",
  "Paste it once. The app tests it first: it must be able to read, and a change must be refused.",
  "Say yes with your passkey. The key is sealed, and no page ever shows it again.",
];

// In place of the dashboard's Connect wizard. It opens at the top of the page, so it brings itself into sight.
export function ConnectWizard({ onClose }: { onClose: () => void } & Record<string, unknown>) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.scrollIntoView({ block: "center" });
    box.current?.focus({ preventScroll: true });
  }, []);
  return (
    <div ref={box} tabIndex={-1} className="outline-none">
      <Panel title={<KeyTitle icon={PlugZap}>How connecting works</KeyTitle>} bodyClassName="flex flex-col gap-3 p-4">
        <NoKeyNote>
          This demo connects nothing real: everybody here shares one login, so it never asks for a key or a password.
        </NoKeyNote>
        <p className="text-[13px] text-ink">In your own install it takes three steps:</p>
        <ol className="flex max-w-[70ch] list-decimal flex-col gap-1.5 pl-5 text-[13px] text-body">
          {STEPS.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
        <div>
          <button type="button" className={BUTTON} onClick={onClose}>
            Close
          </button>
        </div>
      </Panel>
    </div>
  );
}

export function leaveFor(): void {
  // The real one goes to a provider's sign-in page. This demo never leaves its own address.
}

// In place of the chat's own key form.
export function ChatCloudSetup({ localLabel, onLocal }: { model: ModelChoice; localLabel: string; onLocal: () => void } & Record<string, unknown>) {
  return (
    <div className="flex flex-col items-start gap-2.5">
      <NoKeyNote />
      <button type="button" className={BUTTON} onClick={onLocal}>
        Keep using {localLabel}
      </button>
    </div>
  );
}
