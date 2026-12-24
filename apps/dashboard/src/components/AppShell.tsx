import { ChevronRight, ChevronUp, House, LogOut, ScanFace, ScrollText, SlidersHorizontal, UserRound, type LucideIcon } from "lucide-react";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import type { ProjectSummary } from "../api";
import { useSettings } from "../settings";
import { NAV_ITEM, NAV_LABEL } from "./navStyles";
import { ProjectList } from "./ProjectList";
import { BrandMark } from "./ui/BrandMark";
import { LiveBadge } from "./ui/LiveBadge";
import { SampleBadge } from "./ui/SampleBadge";
import { ThemeToggle } from "./ui/ThemeToggle";
import { useNarrow } from "./ui/useNarrow";
import { ZoneClock } from "./ui/ZoneClock";

// Where the owner is: the Board (home), a project, the Logs page or the Customize page.
export type Place = { kind: "board" } | { kind: "project"; slug: string } | { kind: "logs" } | { kind: "customize" };

// What the top bar's badge may say: "live" only when real, connected data is on show.
export type Feed = "live" | "sample" | null;

// Which badge the projects list honestly supports. Each project says ``live`` only while one of its cards is
// real and fresh right now, so LIVE shows exactly when real, connected data is on show. A project with no
// cards yet ("No data yet"), with only "Not connected" cards, or whose real cards have all gone stale is
// not live. Otherwise SAMPLE when every project is sample, and no badge rather than a wrong one.
export function feedOf(projects: readonly ProjectSummary[] | null): Feed {
  if (projects === null || projects.length === 0) return null;
  if (projects.some((p) => p.live)) return "live";
  return projects.every((p) => p.sample) ? "sample" : null;
}

interface Props {
  place: Place;
  onGo: (place: Place) => void;
  // The projects once read; ``null`` until then, with ``projectsNote`` saying why (loading, failed, none).
  projects: readonly ProjectSummary[] | null;
  projectsNote: ReactNode;
  crumbs: readonly string[];
  feed: Feed;
  onSignOut: (() => void) | null;
  // The bell in the top bar: agents' finished tasks (none in tests that leave it out).
  bell?: ReactNode;
  // The chat beside the page.
  aside: ReactNode;
  children: ReactNode;
}

const FOCUS = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand";
const GHOST_BUTTON = `inline-flex items-center gap-1.5 rounded-md border border-line-strong px-2.5 py-[5px] text-[12.5px] text-body hover:border-muted hover:text-ink ${FOCUS}`;

const LIVE_TITLE = "Reading live data from the dashboard server";
const SAMPLE_TITLE = "Every project here shows sample data, not real figures";

// The app's frame (design A2): sidebar and top bar on a wide screen, a header with pill links on a phone.
// The product's name, the owner's name and the clock's zone come from the settings (white label A3).
export function AppShell({ place, onGo, projects, projectsNote, crumbs, feed, onSignOut, bell, aside, children }: Props) {
  const narrow = useNarrow();
  const settings = useSettings();
  const badge =
    feed === "live" ? <LiveBadge title={LIVE_TITLE} /> : feed === "sample" ? <SampleBadge title={SAMPLE_TITLE} /> : null;
  const selected = place.kind === "project" ? place.slug : null;

  const page = (
    <div className="grid grid-cols-1 lg:min-h-0 lg:flex-1 lg:grid-cols-[minmax(0,1fr)_24rem] lg:overflow-hidden">
      <main className="min-w-0 px-4 pt-5 pb-16 min-[860px]:px-7 min-[860px]:pt-[26px] lg:overflow-y-auto">
        <div className="w-full max-w-[1360px]">{children}</div>
      </main>
      <aside className="min-h-[28rem] border-t border-line bg-panel lg:min-h-0 lg:border-t-0 lg:border-l">{aside}</aside>
    </div>
  );

  if (narrow) {
    return (
      <div className="flex min-h-full flex-col">
        <MobileHeader
          place={place}
          onGo={onGo}
          projects={projects}
          projectsNote={projectsNote}
          badge={badge}
          bell={bell}
          onSignOut={onSignOut}
        />
        {page}
      </div>
    );
  }

  return (
    <div className="grid h-full grid-cols-[244px_minmax(0,1fr)]">
      <aside aria-label="Main navigation" className="flex min-h-0 flex-col overflow-y-auto border-r border-line bg-rail px-3 pt-[18px] pb-3.5">
        <div className="flex items-center gap-2.5 px-2.5 pt-0.5 pb-[18px]">
          <BrandMark className="size-8" />
          <div className="min-w-0">
            <span className="block text-[15px] font-semibold tracking-[-0.01em] text-ink">{settings.product_name}</span>
            <span className="-mt-0.5 block text-[11.5px] text-muted">Operations, 24/7</span>
          </div>
        </div>
        <nav aria-label="Sections" className="flex flex-col">
          <NavButton
            current={place.kind === "board"}
            icon={House}
            label="Home"
            onClick={() => {
              onGo({ kind: "board" });
            }}
          />
          <NavButton
            current={place.kind === "customize"}
            icon={SlidersHorizontal}
            label="Customize"
            onClick={() => {
              onGo({ kind: "customize" });
            }}
          />
        </nav>
        {projects === null ? (
          <div>
            <h2 className={NAV_LABEL}>Projects</h2>
            <div className="px-2.5 text-[13px]">{projectsNote}</div>
          </div>
        ) : (
          <ProjectList
            projects={projects}
            selected={selected}
            onSelect={(slug) => {
              onGo({ kind: "project", slug });
            }}
          />
        )}
        <AccountMenu
          name={settings.owner_display_name}
          logsCurrent={place.kind === "logs"}
          onLogs={() => {
            onGo({ kind: "logs" });
          }}
          onSignOut={onSignOut}
        />
      </aside>

      <div className="flex min-h-0 min-w-0 flex-col overflow-y-auto">
        <header className="sticky top-0 z-10 flex h-[52px] shrink-0 items-center gap-4 border-b border-line bg-topbar px-7 backdrop-blur-sm backdrop-saturate-[1.2]">
          <Breadcrumbs crumbs={crumbs} />
          <div className="flex-1" />
          {bell}
          <ZoneClock zone={settings.time_zone} />
          {badge}
          <ThemeToggle />
        </header>
        {page}
      </div>
    </div>
  );
}

function NavButton({ current, icon: Icon, label, onClick }: { current: boolean; icon: LucideIcon; label: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} aria-current={current ? "page" : undefined} className={`${NAV_ITEM} group`}>
      <Icon className="size-4 shrink-0 group-aria-[current=page]:text-brand" strokeWidth={1.6} aria-hidden="true" />
      {label}
    </button>
  );
}

// The owner's card at the foot of the sidebar: one button that opens a small card upwards with Logs and Sign out.
function AccountMenu({
  name,
  logsCurrent,
  onLogs,
  onSignOut,
}: {
  name: string;
  logsCurrent: boolean;
  onLogs: () => void;
  onSignOut: (() => void) | null;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const cardId = useId();

  // A click outside the card or Escape closes it; Escape puts the focus back on its button.
  useEffect(() => {
    if (!open) return;
    function onDown(event: MouseEvent) {
      if (box.current !== null && !box.current.contains(event.target as Node)) setOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
        trigger.current?.focus();
      }
    }
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const signedIn = onSignOut !== null;
  const Icon = signedIn ? ScanFace : UserRound;
  return (
    <div ref={box} className="relative mt-auto border-t border-line pt-3">
      {open && (
        <div id={cardId} className="absolute right-0 bottom-full left-0 mb-2 rounded-lg border border-line bg-panel p-1.5 shadow-lg">
          {signedIn && <p className="px-2.5 pt-1 pb-2 text-xs text-muted">Signed in with Windows Hello</p>}
          <NavButton
            current={logsCurrent}
            icon={ScrollText}
            label="Logs"
            onClick={() => {
              setOpen(false);
              onLogs();
            }}
          />
          {signedIn && (
            <button type="button" onClick={onSignOut} className={NAV_ITEM}>
              <LogOut className="size-4 shrink-0" strokeWidth={1.6} aria-hidden="true" />
              Sign out
            </button>
          )}
        </div>
      )}
      <button
        ref={trigger}
        type="button"
        aria-expanded={open}
        aria-controls={open ? cardId : undefined}
        onClick={() => {
          setOpen((was) => !was);
        }}
        className={NAV_ITEM}
      >
        <Icon className={`size-4 shrink-0 ${signedIn ? "text-ok" : ""}`} strokeWidth={1.6} aria-hidden="true" />
        <span className="min-w-0 flex-1 truncate font-medium text-ink">{name}</span>
        <ChevronUp className={`size-3.5 shrink-0 text-muted transition-transform ${open ? "" : "rotate-180"}`} aria-hidden="true" />
      </button>
    </div>
  );
}

function Breadcrumbs({ crumbs }: { crumbs: readonly string[] }) {
  return (
    <nav aria-label="Breadcrumb" className="min-w-0">
      <ol className="flex min-w-0 items-center gap-2 text-[13px] text-muted">
        {crumbs.map((crumb, at) => {
          const last = at === crumbs.length - 1;
          return (
            <li key={`${String(at)}-${crumb}`} className="flex min-w-0 items-center gap-2">
              {at > 0 && <ChevronRight className="size-3 shrink-0" aria-hidden="true" />}
              {last ? (
                <span aria-current="page" className="truncate font-medium text-ink">
                  {crumb}
                </span>
              ) : (
                <span className="truncate">{crumb}</span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

interface MobileProps {
  place: Place;
  onGo: (place: Place) => void;
  projects: readonly ProjectSummary[] | null;
  projectsNote: ReactNode;
  badge: ReactNode;
  bell?: ReactNode;
  onSignOut: (() => void) | null;
}

function MobileHeader({ place, onGo, projects, projectsNote, badge, bell, onSignOut }: MobileProps) {
  const settings = useSettings();
  const pills: { key: string; label: string; to: Place; current: boolean }[] = [
    { key: "board", label: "Home", to: { kind: "board" }, current: place.kind === "board" },
    { key: "customize", label: "Customize", to: { kind: "customize" }, current: place.kind === "customize" },
    ...(projects ?? []).map((p) => ({
      key: `project-${p.id}`,
      label: p.name,
      to: { kind: "project", slug: p.id } as const,
      current: place.kind === "project" && place.slug === p.id,
    })),
    { key: "logs", label: "Logs", to: { kind: "logs" }, current: place.kind === "logs" },
  ];
  return (
    <header className="sticky top-0 z-10 border-b border-line bg-rail">
      <div className="flex items-center gap-2.5 px-4 py-2.5">
        <BrandMark className="size-6" />
        <span className="font-semibold text-ink">{settings.product_name}</span>
        <span className="ml-auto">{badge}</span>
        {bell}
        <ThemeToggle compact />
      </div>
      <nav aria-label="Sections" className="flex gap-1 overflow-x-auto px-3 pb-2.5">
        {pills.map((pill) => (
          <button
            key={pill.key}
            type="button"
            aria-current={pill.current ? "page" : undefined}
            onClick={() => {
              onGo(pill.to);
            }}
            className={[
              "flex-none rounded-full border px-[11px] py-1.5 text-[13px] whitespace-nowrap",
              "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand",
              pill.current ? "border-brand bg-brand-soft text-ink" : "border-line text-body",
            ].join(" ")}
          >
            {pill.label}
          </button>
        ))}
      </nav>
      {projects === null && <div className="px-4 pb-2.5 text-[13px]">{projectsNote}</div>}
      {onSignOut !== null && (
        <div className="flex items-center justify-between gap-2 border-t border-line px-4 py-2 text-xs text-muted">
          <span>{settings.owner_display_name} · signed in with Windows Hello</span>
          <button type="button" onClick={onSignOut} className={GHOST_BUTTON}>
            Sign out
          </button>
        </div>
      )}
    </header>
  );
}
