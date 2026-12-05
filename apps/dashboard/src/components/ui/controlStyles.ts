// Shared looks for buttons, fields, segmented groups and small tags (design A2), used by the Folders,
// Chat, Logs and Customize screens. Colours come from the theme tokens only, so both themes pass AA.

export const FOCUS_RING = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand";

const BUTTON_BASE = [
  "inline-flex items-center justify-center gap-2 rounded-md border px-3 py-[7px] text-[13px] font-medium transition-colors",
  "disabled:cursor-not-allowed disabled:opacity-45",
  FOCUS_RING,
].join(" ");

// A2 ".btn": raised ground, strong hairline.
export const BUTTON = `${BUTTON_BASE} border-line-strong bg-raised text-ink hover:border-muted`;
// A2 ".btn.primary": the accent.
export const BUTTON_PRIMARY = `${BUTTON_BASE} border-brand bg-brand text-on-brand hover:border-brand-hover hover:bg-brand-hover`;
// A2 ".btn.danger": a plain button whose words are in the alert colour.
export const BUTTON_DANGER = `${BUTTON_BASE} border-line-strong bg-raised text-alert hover:border-alert`;
// A2 ".btn-ghost": the small outlined button.
export const BUTTON_GHOST = [
  "inline-flex items-center gap-1.5 rounded-md border border-line-strong px-2.5 py-[5px] text-[12.5px] text-body transition-colors",
  "hover:border-muted hover:text-ink disabled:cursor-not-allowed disabled:opacity-45",
  FOCUS_RING,
].join(" ");
// A link-looking button (folder names, "Clear the trace").
export const LINK_BUTTON = `rounded-sm text-brand-ink underline underline-offset-3 hover:text-brand-hover ${FOCUS_RING}`;

// A2 text field: the well ground, an accent border and soft ring on focus.
export const FIELD = [
  "w-full rounded-md border border-line-strong bg-well px-[11px] py-[9px] text-[13.5px] text-ink caret-brand",
  "placeholder:text-placeholder focus:border-brand focus:ring-3 focus:ring-brand-soft focus:outline-none",
  "aria-invalid:border-alert",
].join(" ");
export const FIELD_MONO = `${FIELD} font-mono`;
// The same field as a box holding its own short label (or icon) and a bare input.
export const FIELD_BOX = [
  "flex min-w-0 items-center gap-2 rounded-md border border-line-strong bg-well px-[11px] py-[7px]",
  "focus-within:border-brand focus-within:ring-3 focus-within:ring-brand-soft",
].join(" ");
export const FIELD_BOX_LABEL = "shrink-0 text-[12.5px] text-muted";
export const FIELD_BOX_INPUT =
  "min-w-0 flex-1 bg-transparent font-mono text-[13px] text-ink caret-brand outline-none placeholder:text-placeholder";
// A2 ".lbl": the small muted label above a field.
export const LABEL = "mb-1.5 block text-xs text-muted";

// A2 ".seg": a segmented group of pressed/unpressed buttons.
export const SEG_GROUP = "inline-flex flex-wrap rounded-[7px] border border-line-strong bg-panel p-0.5";
export const SEG_BUTTON = [
  "rounded-[5px] px-[11px] py-[5px] text-[13px] text-muted transition-colors hover:text-ink",
  "aria-pressed:bg-raised aria-pressed:text-ink aria-pressed:ring-1 aria-pressed:ring-line-strong aria-pressed:ring-inset",
  "disabled:cursor-not-allowed disabled:opacity-45",
  "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand",
].join(" ");

// A2 ".tabs": underlined tabs on a hairline.
export const TAB_LIST = "flex gap-0.5 overflow-x-auto shadow-[inset_0_-1px_0_var(--color-line)]";
export const TAB = [
  "border-b-2 border-transparent px-3.5 py-2.5 text-[13.5px] whitespace-nowrap text-muted hover:text-ink",
  "aria-selected:border-brand aria-selected:text-ink",
  "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand",
].join(" ");

// A2 ".modes": a choice chip; pressed (or holding a checked radio) it takes the accent.
export const MODE_CHIP = [
  "inline-flex items-center gap-1.5 rounded-md border border-line-strong px-3 py-1.5 text-[13px] text-body transition-colors",
  "hover:text-ink aria-pressed:border-brand aria-pressed:bg-brand-soft aria-pressed:text-ink",
  "has-checked:border-brand has-checked:bg-brand-soft has-checked:text-ink",
  "has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-brand",
  "disabled:cursor-not-allowed disabled:opacity-45 has-disabled:cursor-not-allowed has-disabled:opacity-45",
  FOCUS_RING,
].join(" ");

// A2 ".badge": a small mono tag.
export const BADGE = "inline-flex items-center gap-[5px] rounded border border-line-strong px-[7px] py-px font-mono text-[11px] whitespace-nowrap text-body";

// A2 ".wchip": a rounded state tag. Always carries an icon and a word, never colour alone.
export const CHIP_BASE = "inline-flex shrink-0 items-center gap-[5px] rounded-full py-0.5 pr-2 pl-1.5 text-[11.5px] whitespace-nowrap";
export const CHIP_TONE = {
  ok: "bg-ok-soft text-ink ring-1 ring-ok-line ring-inset",
  warn: "bg-warn-soft text-ink ring-1 ring-warn-line ring-inset",
  alert: "bg-alert-soft text-ink ring-1 ring-alert-line ring-inset",
  plain: "bg-raised text-body ring-1 ring-line ring-inset",
} as const;
export const CHIP_ICON_TONE = { ok: "text-ok", warn: "text-warn", alert: "text-alert", plain: "text-muted" } as const;
export type ChipTone = keyof typeof CHIP_TONE;

// A notice box: something went wrong, or something needs a look.
export const NOTE_ALERT = "rounded-lg border border-alert-line bg-alert-soft px-4 py-3 text-[13px] text-ink";
export const NOTE_WARN = "rounded-lg border border-warn-line bg-warn-soft px-4 py-3 text-[13px] text-ink";
export const NOTE_PLAIN = "rounded-lg border border-line bg-raised px-4 py-3 text-[13px] text-ink";
