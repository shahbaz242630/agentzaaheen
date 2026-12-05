import { CircleCheck, CircleMinus, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { StateTag } from "./StateTag";

// A key panel's title: a small icon and the words (the icon is only decoration).
export function KeyTitle({ icon: Icon, children }: { icon: LucideIcon; children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-2">
      <Icon className="size-4 text-muted" strokeWidth={1.8} aria-hidden="true" />
      {children}
    </span>
  );
}

// Whether a key (or the passkey) is in place, as a tag with an icon and a word.
export function KeySaved({ saved, yes = "Saved", no = "Not saved" }: { saved: boolean; yes?: string; no?: string }) {
  return saved ? (
    <StateTag tone="ok" icon={CircleCheck}>
      {yes}
    </StateTag>
  ) : (
    <StateTag tone="plain" icon={CircleMinus}>
      {no}
    </StateTag>
  );
}
