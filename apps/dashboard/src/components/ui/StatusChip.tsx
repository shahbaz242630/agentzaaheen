import { CircleCheck, CircleHelp, SquareX, TriangleAlert, type LucideIcon } from "lucide-react";

export type Status = "up" | "degraded" | "down" | "unknown";

// Each status has its own shape and word, so it never rests on colour alone.
export const STATUS_LOOK: Record<Status, { icon: LucideIcon; word: string; text: string }> = {
  up: { icon: CircleCheck, word: "Up", text: "text-ok" },
  degraded: { icon: TriangleAlert, word: "Degraded", text: "text-warn" },
  down: { icon: SquareX, word: "Down", text: "text-alert" },
  unknown: { icon: CircleHelp, word: "Unknown", text: "text-muted" },
};

interface Props {
  status: Status;
  // Another word for the same state where the screen has its own (e.g. "All good").
  label?: string;
  // "word": icon and word shown. "icon": icon shown, word kept for screen readers and as a tooltip.
  show?: "word" | "icon";
  className?: string;
}

export function StatusChip({ status, label, show = "word", className = "" }: Props) {
  const look = STATUS_LOOK[status];
  const Icon = look.icon;
  const word = label ?? look.word;
  return (
    <span
      className={`inline-flex items-center gap-1.5 text-[12.5px] font-medium ${look.text} ${className}`}
      title={show === "icon" ? word : undefined}
    >
      <Icon className="size-3.5 shrink-0" strokeWidth={1.8} aria-hidden="true" />
      {show === "word" ? word : <span className="sr-only">{word}</span>}
    </span>
  );
}
