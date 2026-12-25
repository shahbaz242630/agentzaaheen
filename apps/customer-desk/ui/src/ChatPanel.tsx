// The real chat box. The real page starts with the private model on the owner's own server; in this demo that one
// is not connected and Claude answers, so the box starts with Claude. The list itself stays as the server says it.
import { type ComponentProps, useMemo } from "react";

import { ChatPanel as RealChatPanel } from "../../../dashboard/src/components/ChatPanel";
import { useRound } from "./live";

export * from "../../../dashboard/src/components/ChatPanel";

export function ChatPanel({ models, ...rest }: ComponentProps<typeof RealChatPanel>) {
  useRound(); // the box is on every page, so the page follows running work wherever it is
  const shown = useMemo(() => {
    const first = models.find((m) => m.default && m.available) ?? models.find((m) => m.available);
    if (first === undefined || first.default) return models;
    return models.map((m) => (m === first ? { ...m, default: true, where: "local" as const } : { ...m, default: false }));
  }, [models]);
  return <RealChatPanel models={shown} {...rest} />;
}
