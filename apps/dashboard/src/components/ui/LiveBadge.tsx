interface Props {
  // "pill": the top bar's LIVE, with a slow ring on its dot. "tag": a card's small "live" mark.
  variant?: "pill" | "tag";
  // What "live" means here, read out and shown as a tooltip.
  title?: string;
}

// Says the figures beside it come from a real, connected source. Only show it when that is true.
export function LiveBadge({ variant = "pill", title = "Live data from a connected source" }: Props) {
  if (variant === "tag") {
    return (
      <span
        title={title}
        className="inline-flex items-center gap-[5px] rounded border border-ok-line px-[7px] py-px font-mono text-[11px] whitespace-nowrap text-ok"
      >
        <span className="size-[5px] rounded-full bg-current" aria-hidden="true" />
        live
        <span className="sr-only">: {title}</span>
      </span>
    );
  }
  return (
    <span
      title={title}
      className="inline-flex items-center gap-1.5 rounded-full border border-ok-line py-0.5 pr-2 pl-[7px] font-mono text-[11.5px] tracking-[0.02em] whitespace-nowrap text-ok"
    >
      <span className="live-pip relative size-1.5 rounded-full bg-current" aria-hidden="true" />
      LIVE
      <span className="sr-only">: {title}</span>
    </span>
  );
}
