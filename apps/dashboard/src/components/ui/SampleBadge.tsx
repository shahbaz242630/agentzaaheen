// The background class for a card or tile showing made-up numbers (defined in index.css).
export const SAMPLE_HATCH = "sample-hatch";

interface Props {
  title?: string;
}

// Marks numbers that are made up to show a layout, so they never pass for real data.
export function SampleBadge({ title = "Made-up numbers to show the layout, not real data" }: Props) {
  return (
    <span
      title={title}
      className="inline-flex items-center gap-[5px] rounded border border-dashed border-sample-line px-[7px] py-px font-mono text-[11px] whitespace-nowrap text-sample"
    >
      SAMPLE DATA
      <span className="sr-only">: {title}</span>
    </span>
  );
}
