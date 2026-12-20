import { ChevronDown, type LucideIcon } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { BUTTON } from "./controlStyles";

// One "Manage" button in place of a row of equal buttons (Chairman, 20 Dec): it opens a short menu of what can
// be done to the item. A danger item (Remove) is red and last, and should ask before it acts.

export interface ManageItem {
  // The words shown.
  label: string;
  // The full name read out ("New key for Acme on Shop"), when the label alone is not enough.
  name?: string;
  icon: LucideIcon;
  onSelect: () => void;
  danger?: boolean;
  disabled?: boolean;
}

interface Props {
  // The button's full name: "Manage Acme on Shop".
  name: string;
  items: ManageItem[];
  disabled?: boolean;
  // The button's id, so focus can come back to it after a confirm closes.
  id?: string;
}

const ITEM =
  "flex w-full items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-[13px] hover:bg-raised focus-visible:bg-raised focus-visible:outline-2 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-50";

export function ManageMenu({ name, items, disabled = false, id }: Props) {
  const own = useId();
  const buttonId = id ?? `${own}-button`;
  const menuId = `${own}-menu`;
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLUListElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (open) menu.current?.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus();
  }, [open]);

  function close(refocus: boolean) {
    setOpen(false);
    if (refocus) button.current?.focus();
  }

  function move(by: number) {
    const buttons = Array.from(menu.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? []);
    const at = buttons.findIndex((one) => one === document.activeElement);
    buttons[(at + by + buttons.length) % buttons.length]?.focus();
  }

  if (items.length === 0) return null;
  return (
    <div
      className="relative"
      onBlur={(event) => {
        if (open && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}
    >
      <button
        ref={button}
        id={buttonId}
        type="button"
        aria-label={name}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        disabled={disabled}
        onClick={() => {
          setOpen(!open);
        }}
        className={BUTTON}
      >
        Manage
        <ChevronDown className="size-3.5" aria-hidden="true" />
      </button>
      {open && (
        <ul
          ref={menu}
          id={menuId}
          role="menu"
          aria-label={name}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.stopPropagation();
              close(true);
            } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              move(event.key === "ArrowDown" ? 1 : -1);
            }
          }}
          className="absolute right-0 z-20 mt-1 flex min-w-[13rem] flex-col gap-0.5 rounded-lg border border-line-strong bg-panel p-1 shadow-panel"
        >
          {items.map((item) => {
            const Icon = item.icon;
            return (
              <li key={item.label} role="none" className={item.danger === true ? "mt-0.5 border-t border-line pt-0.5" : ""}>
                <button
                  type="button"
                  role="menuitem"
                  aria-label={item.name}
                  disabled={item.disabled}
                  onClick={() => {
                    close(false);
                    item.onSelect();
                  }}
                  className={`${ITEM} ${item.danger === true ? "text-alert" : "text-ink"}`}
                >
                  <Icon className="size-3.5 shrink-0" aria-hidden="true" />
                  {item.label}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
