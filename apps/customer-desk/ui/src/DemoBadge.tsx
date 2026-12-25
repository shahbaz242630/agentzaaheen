// In place of the dashboard's LIVE badge: nothing in this demo ever claims to be live.
interface Props {
  variant?: "pill" | "tag";
  title?: string;
}

const SAYS = "Made-up data, to show how it looks";

export function LiveBadge({ variant = "pill" }: Props) {
  const shape = variant === "tag" ? "rounded px-[7px] py-px text-[11px]" : "rounded-full px-2 py-0.5 text-[11.5px]";
  return (
    <span
      title={SAYS}
      className={`inline-flex w-fit items-center border border-line-strong font-mono whitespace-nowrap text-muted ${shape}`}
    >
      DEMO<span className={variant === "pill" ? "max-[430px]:sr-only" : ""}>&nbsp;DATA</span>
      <span className="sr-only">: {SAYS}</span>
    </span>
  );
}
