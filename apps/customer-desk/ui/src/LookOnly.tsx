// Pages of Customize that show a customer's own set-up. Nothing on them can change here, so they say it first and show
// no button that would only be refused.
import { Eye } from "lucide-react";
import type { ReactNode } from "react";

import { NOTE_PLAIN } from "../../../dashboard/src/components/ui/controlStyles";

export function LookNote() {
  return (
    <p className={`flex items-center gap-2 ${NOTE_PLAIN}`}>
      <Eye className="size-4 shrink-0 text-muted" aria-hidden="true" />
      To look at. Changes here work in your own install.
    </p>
  );
}

// Its forms and buttons are away (demo.css); what unfolds stays.
export function LookOnly({ children }: { children: ReactNode }) {
  return (
    <div className="look-only flex flex-col gap-3">
      <LookNote />
      {children}
    </div>
  );
}
