import { Box, ChevronDown } from "lucide-react";
import { useId, useState } from "react";

import type { ProjectSummary } from "../api";
import { HEALTH, HEALTH_STATUS } from "./health";
import { NAV_ITEM, NAV_LABEL } from "./navStyles";
import { StatusChip } from "./ui/StatusChip";

interface Props {
  projects: readonly ProjectSummary[];
  selected: string | null;
  onSelect: (id: string) => void;
}

const OPEN_KEY = "agentzaaheen.sidebar.projects";

// Whether the list was left open (open unless the owner closed it on this browser).
function wasOpen(): boolean {
  try {
    return window.localStorage.getItem(OPEN_KEY) !== "closed";
  } catch {
    return true;
  }
}

// The sidebar's Projects: each one's name, its health as an icon and words (never colour alone),
// and how many things it has escalated to the Chairman. The heading opens and closes the list.
export function ProjectList({ projects, selected, onSelect }: Props) {
  const labelId = useId();
  const listId = useId();
  const [open, setOpen] = useState(wasOpen);
  function toggle() {
    const next = !open;
    setOpen(next);
    try {
      window.localStorage.setItem(OPEN_KEY, next ? "open" : "closed");
    } catch {
      // Private browsing may refuse storage: the list still opens and closes.
    }
  }
  return (
    <nav aria-labelledby={labelId} className="flex flex-col">
      <h2 className={NAV_LABEL}>
        <button
          id={labelId}
          type="button"
          aria-expanded={open}
          aria-controls={listId}
          onClick={toggle}
          className="-mx-1 flex items-center gap-1 rounded px-1 hover:text-ink focus-visible:outline-2 focus-visible:outline-brand"
        >
          Projects
          <ChevronDown className={`size-3 transition-transform ${open ? "" : "-rotate-90"}`} aria-hidden="true" />
        </button>
      </h2>
      <ul id={listId} hidden={!open} className="flex flex-col gap-0.5">
        {projects.map((project) => {
          const health = HEALTH[project.health];
          const active = project.id === selected;
          return (
            <li key={project.id}>
              <button
                type="button"
                onClick={() => {
                  onSelect(project.id);
                }}
                aria-current={active ? "page" : undefined}
                className={`${NAV_ITEM} group items-start`}
              >
                <Box className="mt-0.5 size-4 shrink-0 group-aria-[current=page]:text-brand" strokeWidth={1.6} aria-hidden="true" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate">{project.name}</span>
                  <StatusChip status={HEALTH_STATUS[project.health]} label={health.label} className="text-xs" />
                </span>
                {project.escalations > 0 && (
                  <span
                    className="mt-0.5 rounded-full bg-alert-soft px-2 py-0.5 font-mono text-[11px] font-semibold text-alert tabular"
                    title={`${String(project.escalations)} escalated to you`}
                  >
                    {project.escalations}
                    <span className="sr-only"> escalated to you</span>
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
