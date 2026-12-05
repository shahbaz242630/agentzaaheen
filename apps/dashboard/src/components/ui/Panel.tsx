import { useId, type ReactNode } from "react";

import { SAMPLE_HATCH } from "./SampleBadge";

interface Props {
  // Shown in the panel's header row and used as the section's name.
  title?: ReactNode;
  // Small muted note at the right of the header row.
  meta?: ReactNode;
  // Anything else for the header row (a badge, a button), placed before the meta.
  actions?: ReactNode;
  headingLevel?: 2 | 3;
  // Made-up numbers inside: the panel wears the sample hatch.
  sample?: boolean;
  // Padding for the body; pass "" for content that sets its own (lists, tables).
  bodyClassName?: string;
  className?: string;
  children?: ReactNode;
}

// The card frame of design A2: a white panel, a hairline border, an optional header row.
export function Panel({
  title,
  meta,
  actions,
  headingLevel = 2,
  sample = false,
  bodyClassName = "p-4",
  className = "",
  children,
}: Props) {
  const headingId = useId();
  const Heading = headingLevel === 2 ? "h2" : "h3";
  const ground = sample ? SAMPLE_HATCH : "bg-panel";
  return (
    <section
      aria-labelledby={title === undefined ? undefined : headingId}
      className={`rounded-lg border border-line shadow-panel ${ground} ${className}`}
    >
      {title !== undefined && (
        <div className="flex items-center gap-2.5 border-b border-line px-4 py-3">
          <Heading id={headingId} className="text-[15px] font-semibold tracking-[-0.015em] text-ink">
            {title}
          </Heading>
          {actions}
          {meta !== undefined && <span className="ml-auto text-xs text-muted">{meta}</span>}
        </div>
      )}
      <div className={bodyClassName}>{children}</div>
    </section>
  );
}
