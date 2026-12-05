// Shared looks for the sidebar (design A2). The current page is marked with aria-current="page".
export const NAV_ITEM = [
  "flex w-full items-center gap-2.5 rounded-md px-2.5 py-[7px] text-left text-[13.5px] text-body transition-colors",
  "hover:bg-raised hover:text-ink",
  "aria-[current=page]:bg-raised aria-[current=page]:text-ink aria-[current=page]:ring-1 aria-[current=page]:ring-line-strong aria-[current=page]:ring-inset",
  "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand",
].join(" ");

export const NAV_LABEL = "px-2.5 pt-3.5 pb-1.5 text-[11.5px] font-medium text-muted";
