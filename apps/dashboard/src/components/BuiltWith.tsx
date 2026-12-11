import { Check, Minus, Plug, TriangleAlert, type LucideIcon } from "lucide-react";
import { useEffect, useState } from "react";

import { api, type Profile, type ProviderCategory, type RegistryPage, type Use } from "../api";
import { ago } from "../format";
import { LiveBadge } from "./ui/LiveBadge";
import { Panel } from "./ui/Panel";

type Load = { state: "loading" } | { state: "ready"; data: Profile } | { state: "failed" };

// GitHub's own language colours (linguist), so the bar reads like GitHub's. Others are grey.
const LANGUAGE_COLOUR: Record<string, string> = {
  TypeScript: "#3178c6",
  JavaScript: "#f1e05a",
  Python: "#3572a5",
  Rust: "#dea584",
  Go: "#00add8",
  Swift: "#f05138",
  Kotlin: "#a97bff",
  Java: "#b07219",
  Dart: "#00b4ab",
  Ruby: "#701516",
  PHP: "#4f5d95",
  "C#": "#178600",
  C: "#555555",
  "C++": "#f34b7d",
  "Objective-C": "#438eff",
  HTML: "#e34c26",
  CSS: "#663399",
  SCSS: "#c6538c",
  Astro: "#ff5a03",
  Vue: "#41b883",
  Svelte: "#ff3e00",
  MDX: "#fcb32c",
  Shell: "#89e051",
  PowerShell: "#012456",
  Dockerfile: "#384d54",
  PLpgSQL: "#336790",
  Bicep: "#519aba",
  HCL: "#844fba",
  Handlebars: "#f7931e",
  "Jupyter Notebook": "#da5b0b",
};
const OTHER_COLOUR = "#9ca3af";
const MAX_SHOWN = 8; // languages named in the legend; the rest are "Other"

const CATEGORY: Record<ProviderCategory, string> = {
  code: "Code and builds",
  hosting: "Hosting and servers",
  stores: "App stores",
  payments: "Payments",
  data: "Databases and storage",
  monitoring: "Errors and analytics",
  messages: "Email, texts and push",
  ai: "AI models",
  sign_in: "Sign-in",
};
const REASON: Record<string, string> = {
  "source.auth": "GitHub refused the token. It may have expired.",
  "source.refused": "GitHub refused the request. The token may not cover this repository.",
  "source.rate_limited": "GitHub asked us to slow down. Try again in a few minutes.",
  "source.unavailable": "GitHub did not answer. Try again in a moment.",
  "source.bad_response": "GitHub sent something we could not read.",
  "workspaces.store_unavailable": "The database did not answer. Is it running?",
};

export function percent(basisPoints: number): string {
  return basisPoints > 0 && basisPoints < 10 ? "<0.1%" : `${(Math.round(basisPoints / 10) / 10).toFixed(1)}%`;
}

// The largest languages, then everything smaller as one "Other" slice (as GitHub's bar does).
export function slices(languages: Profile["languages"]): { name: string; share_bp: number; colour: string }[] {
  const named = languages.slice(0, MAX_SHOWN).map((l) => ({
    name: l.name,
    share_bp: l.share_bp,
    colour: LANGUAGE_COLOUR[l.name] ?? OTHER_COLOUR,
  }));
  const rest = languages.slice(MAX_SHOWN).reduce((sum, l) => sum + l.share_bp, 0);
  return rest > 0 ? [...named, { name: "Other", share_bp: rest, colour: OTHER_COLOUR }] : named;
}

interface Props {
  slug: string;
  // The Customize page's connectors: which providers Agent Zaaheen itself reads for this workspace.
  registry: RegistryPage | null | "failed";
  // Opens Customize -> Connectors, to connect a provider that is not connected yet.
  onConnect?: (() => void) | undefined;
}

// How Agent Zaaheen stands with one provider for this project: connected, connected but stuck, or not at all.
export type Watch = Use | "not_connected" | "no_connector";

// Each provider's standing for this project, from the Customize page's connectors (``null`` while unknown).
export function watchOf(registry: RegistryPage | null | "failed", slug: string, id: string): Watch | null {
  if (registry === null || registry === "failed") return null;
  const connector = registry.connectors.find((c) => c.id === id);
  if (connector === undefined) return "no_connector";
  return connector.uses.find((u) => u.project_id === slug)?.status ?? "not_connected";
}

// What this project is built with (F17 slice 5b-1): its languages, and the outside providers
// code found in its repository, each with the files that show it. Checked again each time the page opens.
export function BuiltWith({ slug, registry, onConnect }: Props) {
  const [loaded, setLoaded] = useState<Load>({ state: "loading" });

  useEffect(() => {
    let live = true;
    api.profile(slug).then(
      (data) => {
        if (live) setLoaded({ state: "ready", data });
      },
      () => {
        if (live) setLoaded({ state: "failed" });
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  // The repository's name and the live mark show only once GitHub has really been read.
  const read = loaded.state === "ready" && loaded.data.state === "ready" ? loaded.data : null;
  return (
    <Panel
      title="Built with"
      actions={
        read?.repo != null && (
          <span className="text-xs text-muted">
            {read.repo}
            {read.branch !== null && ` (${read.branch})`}
          </span>
        )
      }
      meta={read !== null ? <LiveBadge variant="tag" title="Read live from GitHub" /> : undefined}
      bodyClassName=""
    >
      <Body loaded={loaded} slug={slug} registry={registry} onConnect={onConnect} />
    </Panel>
  );
}

function Note({ children, alert = false }: { children: string; alert?: boolean }) {
  return alert ? (
    <p role="alert" className="p-4 text-sm text-alert">
      {children}
    </p>
  ) : (
    <p className="p-4 text-sm text-muted">{children}</p>
  );
}

function Body({ loaded, slug, registry, onConnect }: { loaded: Load } & Props) {
  if (loaded.state === "loading") return <Note>Reading the repository…</Note>;
  if (loaded.state === "failed") return <Note alert>Could not load what this project is built with.</Note>;
  const profile = loaded.data;
  if (profile.state === "not_connected") {
    return (
      <Note>
        GitHub is not connected for this project, so the languages and providers can't be read. Connect it on the
        Customize page's Connectors tab.
      </Note>
    );
  }
  if (profile.state === "no_repo") return <Note>No code repository is connected yet.</Note>;
  if (profile.state === "failed") {
    return <Note alert>{(profile.reason && REASON[profile.reason]) ?? "GitHub could not be read just now."}</Note>;
  }
  const watch = (id: string) => watchOf(registry, slug, id);
  const from = [
    "From GitHub",
    ...(profile.branch !== null ? [`${profile.branch} branch`] : []),
    `read ${profile.checked_at ? ago(profile.checked_at) : "now"}`,
    ...(profile.changed_at ? [`last change ${ago(profile.changed_at)}`] : []),
  ];
  return (
    <>
      <div className="grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)]">
        <div className="p-4">
          <Languages languages={profile.languages} />
        </div>
        <div className="flex flex-col gap-4 border-t border-line p-4 md:border-t-0 md:border-l">
          <Providers providers={profile.providers} watch={watch} onConnect={onConnect} />
        </div>
      </div>
      <div className="flex flex-wrap justify-between gap-2 border-t border-line px-4 py-2 text-xs text-muted">
        <span>{from.join(" · ")}</span>
      </div>
    </>
  );
}

function Languages({ languages }: { languages: Profile["languages"] }) {
  const heading = <h3 className="mb-3 text-[12.5px] font-medium text-body">Languages</h3>;
  if (languages.length === 0) {
    return (
      <>
        {heading}
        <p className="text-sm text-muted">GitHub has not counted any languages yet.</p>
      </>
    );
  }
  const shown = slices(languages);
  return (
    <>
      {heading}
      <div
        role="img"
        aria-label={shown.map((s) => `${s.name} ${percent(s.share_bp)}`).join(", ")}
        className="flex h-2.5 gap-0.5 overflow-hidden rounded-[5px] bg-panel"
      >
        {shown.map((s) => (
          <span
            key={s.name}
            title={`${s.name} ${percent(s.share_bp)}`}
            className="block h-full min-w-[3px]"
            style={{ width: `${String(s.share_bp / 100)}%`, backgroundColor: s.colour }}
          />
        ))}
      </div>
      <ul className="mt-3.5 grid grid-cols-[repeat(auto-fill,minmax(9.5rem,1fr))] gap-x-5 gap-y-[7px] text-[13px]">
        {shown.map((s) => (
          <li key={s.name} className="flex min-w-0 items-center gap-2">
            <span className="size-2.5 shrink-0 rounded-full" style={{ backgroundColor: s.colour }} aria-hidden="true" />
            <span className="truncate text-ink">{s.name}</span>
            <span className="ml-auto font-mono text-[12.5px] text-body">{percent(s.share_bp)}</span>
          </li>
        ))}
      </ul>
    </>
  );
}

const WATCH_LOOK: Record<Watch, { icon: LucideIcon; word: string; look: string }> = {
  live: { icon: Check, word: "Connected", look: "bg-ok-soft text-ink shadow-[inset_0_0_0_1px_var(--color-ok-line)] [&>svg]:text-ok" },
  needs_key: { icon: TriangleAlert, word: "Needs a key", look: "bg-warn-soft text-ink shadow-[inset_0_0_0_1px_var(--color-line)] [&>svg]:text-warn" },
  failed: { icon: TriangleAlert, word: "Could not be read", look: "bg-alert-soft text-ink shadow-[inset_0_0_0_1px_var(--color-line)] [&>svg]:text-alert" },
  not_connected: { icon: Minus, word: "Not connected", look: "bg-raised text-body shadow-[inset_0_0_0_1px_var(--color-line)] [&>svg]:text-muted" },
  no_connector: { icon: Minus, word: "No connector yet", look: "bg-raised text-muted shadow-[inset_0_0_0_1px_var(--color-line)] [&>svg]:text-faint" },
};

// How Agent Zaaheen stands with this provider for the project: a shape and words, not colour alone.
export function WatchChip({ watch }: { watch: Watch }) {
  const { icon: Icon, word, look } = WATCH_LOOK[watch];
  return (
    <span className={`inline-flex items-center gap-[5px] rounded-full py-0.5 pr-2 pl-1.5 text-[11.5px] whitespace-nowrap ${look}`}>
      <Icon className="size-3" strokeWidth={2} aria-hidden="true" />
      {word}
    </span>
  );
}

function Providers({
  providers,
  watch,
  onConnect,
}: {
  providers: Profile["providers"];
  watch: (id: string) => Watch | null;
  onConnect: (() => void) | undefined;
}) {
  if (providers.length === 0) {
    return <p className="text-sm text-muted">No outside providers found in the code yet.</p>;
  }
  const groups = (Object.keys(CATEGORY) as ProviderCategory[])
    .map((category) => ({ category, items: providers.filter((p) => p.category === category) }))
    .filter((g) => g.items.length > 0);
  const watching = providers.filter((p) => watch(p.id) === "live").length;
  return (
    <div>
      <h3 className="mb-3 text-[13px] font-semibold text-ink">
        Agent Zaaheen watches {watching} of {providers.length} outside providers
      </h3>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(180px,1fr))] gap-x-6 gap-y-4">
        {groups.map(({ category, items }) => (
          <div key={category}>
            <h4 className="mb-2 text-[11px] font-semibold tracking-[0.06em] text-muted uppercase">
              {CATEGORY[category]}
            </h4>
            <ul className="flex flex-col gap-2">
              {items.map((p) => {
                const standing = watch(p.id);
                return (
                  <li key={p.id} className="flex flex-col gap-0.5">
                    <span className="flex flex-wrap items-center gap-2 text-[13.5px]">
                      <span className="font-medium text-ink">{p.name}</span>
                      {standing !== null && <WatchChip watch={standing} />}
                      {standing === "not_connected" && onConnect !== undefined && (
                        <button
                          type="button"
                          onClick={onConnect}
                          aria-label={`Connect ${p.name}`}
                          className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[12px] font-medium text-brand hover:underline focus-visible:outline-2 focus-visible:outline-brand"
                        >
                          <Plug className="size-3" aria-hidden="true" />
                          Connect
                        </button>
                      )}
                    </span>
                    <span className="text-xs [overflow-wrap:anywhere] text-faint">Found in {p.evidence.join(" · ")}</span>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </div>
    </div>
  );
}
