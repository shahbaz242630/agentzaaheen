// One connection's facts, without the form that takes a second app's secret for sending.
export * from "../../../dashboard/src/components/ConnectionDetail";
import type { ConnectService } from "../../../dashboard/src/api";
import { senderWords } from "../../../dashboard/src/components/connectHelpers";

export function SenderLine({ service }: { service: ConnectService } & Record<string, unknown>) {
  const sender = service.mailbox?.sender ?? null;
  return sender === null ? null : <p className="text-xs text-muted">{senderWords(sender, null)}</p>;
}
