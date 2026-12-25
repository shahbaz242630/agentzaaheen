// A key's own page, without the box that takes one. All key pages of Customize open their box with ReplaceOpens.
export * from "../../../dashboard/src/components/ui/KeyDetail";
import type { ReactNode } from "react";

import { keyStatus as realStatus } from "../../../dashboard/src/components/ui/KeyDetail";
import { NoKeyNote } from "./NoKeys";

export const keyStatus: typeof realStatus = (saved, changed, unsaved) => {
  const real = realStatus(saved, changed, unsaved);
  return saved ? { ...real, status: "Saved (made up)" } : real;
};

export function SavedLine() {
  return <p>Shown as saved, so you can look around. This demo holds no such key.</p>;
}

export function ReplaceOpens(props: { children: (done: () => void) => ReactNode } & Record<string, unknown>) {
  void props; // the real one opens the box these children draw
  return <NoKeyNote />;
}
