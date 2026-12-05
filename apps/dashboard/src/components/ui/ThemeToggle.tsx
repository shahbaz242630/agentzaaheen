import { Moon, Sun } from "lucide-react";
import { useState } from "react";

import { applyTheme, currentTheme, type Theme } from "../../theme";

const CHOICES: readonly { theme: Theme; label: string; icon: typeof Sun }[] = [
  { theme: "light", label: "Light", icon: Sun },
  { theme: "dark", label: "Dark", icon: Moon },
];

interface Props {
  // Hide the words (kept for screen readers) where space is tight, as on a phone.
  compact?: boolean;
}

// Two pressed/unpressed buttons. The choice is kept in this browser and wins over the computer's setting.
export function ThemeToggle({ compact = false }: Props) {
  const [theme, setTheme] = useState<Theme>(currentTheme);
  return (
    <div role="group" aria-label="Colour theme" className="inline-flex rounded-full border border-line-strong bg-panel p-0.5">
      {CHOICES.map(({ theme: choice, label, icon: Icon }) => (
        <button
          key={choice}
          type="button"
          aria-pressed={theme === choice}
          onClick={() => {
            applyTheme(choice, true);
            setTheme(choice);
          }}
          className={[
            "inline-flex items-center gap-[5px] rounded-full py-[3px] pr-2.5 pl-2 font-sans text-xs font-medium",
            "focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-brand",
            theme === choice ? "bg-raised text-ink ring-1 ring-line-strong ring-inset" : "text-muted hover:text-ink",
          ].join(" ")}
        >
          <Icon className="size-[13px]" strokeWidth={1.8} aria-hidden="true" />
          <span className={compact ? "sr-only" : undefined}>{label}</span>
        </button>
      ))}
    </div>
  );
}
