import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { CHIP_BASE, CHIP_ICON_TONE, CHIP_TONE, type ChipTone } from "./controlStyles";

interface Props {
  tone: ChipTone;
  icon: LucideIcon;
  children: ReactNode;
  className?: string;
}

// A2's rounded state tag ("wchip"): an icon and words on a soft tint, so the state never rests on colour.
export function StateTag({ tone, icon: Icon, children, className = "" }: Props) {
  return (
    <span className={`${CHIP_BASE} ${CHIP_TONE[tone]} ${className}`}>
      <Icon className={`size-3 shrink-0 ${CHIP_ICON_TONE[tone]}`} strokeWidth={1.8} aria-hidden="true" />
      {children}
    </span>
  );
}
