// The Plugins tab's "Add custom plugin" (ADR-041 slice 4a). The Chairman picks a
// plugin zip (Claude, Codex or Cursor layout); it is read in memory on the
// laptop and kept for review only: nothing in it runs, and nothing in it can
// be used yet. Each card says what the plugin would bring; Review shows every
// file with its text, its skills, its MCP servers, and any hooks or scripts
// (which never run). Every text is the plugin's own words: plain text, never
// markup, marked as not checked. Remove takes it off the list at once.
import { FileArchive, FileWarning, Search, Trash2, TriangleAlert, Upload } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type CustomPluginsPage, type FileKind, type PluginReview, type PluginSummary } from "../api";
import { ago } from "../format";

const REFUSED: Record<string, string> = {
  "plugin.reserved_name": "That plugin's name belongs to something Agent Zaaheen already has, so it was not kept.",
  "plugin.name_taken":
    "A plugin with that name is already uploaded (or the list of 20 is full). Remove it first to upload a new version.",
  "plugin.not_base64": "The file could not be sent. Try again.",
  "plugin.too_big": "That file is too big.",
  "plugin.unknown_plugin": "That plugin is no longer on the list.",
  "plugin.not_available": "Uploading plugins needs the laptop database: start the dashboard with --switches.",
  "plugin.store_unavailable": "The laptop database did not answer. Try again in a moment.",
};

const KIND: Record<FileKind, string> = {
  manifest: "Manifest",
  skill: "Skill",
  command: "Command (not used)",
  agent: "Agent (not used)",
  hook: "Hook · never runs",
  mcp: "MCP list",
  script: "Script · never runs",
  text: "Text",
  binary: "Not text",
};

export function pluginProblem(failure: unknown): string {
  if (failure instanceof ApiError && failure.code !== null) {
    if (failure.code === "plugin.refused") {
      return failure.why === null ? "That zip was refused." : `That zip was refused: ${failure.why}.`;
    }
    const known = REFUSED[failure.code];
    if (known !== undefined) return known;
  }
  return "That didn't work. Try again in a moment.";
}

function plural(count: number, one: string): string {
  return `${count} ${one}${count === 1 ? "" : "s"}`;
}

function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

// The zip's bytes as base64, in pieces (one call per byte would overflow on a 5 MB file).
export function toBase64(bytes: Uint8Array): string {
  let binary = "";
  for (let at = 0; at < bytes.length; at += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  }
  return btoa(binary);
}

const button =
  "inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-1.5 text-sm font-medium text-ink hover:bg-raised focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:cursor-not-allowed disabled:opacity-50";

function Brings({ plugin }: { plugin: PluginSummary }) {
  const parts = [plural(plugin.files, "file"), plural(plugin.skills, "skill")];
  if (plugin.mcp_web > 0) parts.push(plural(plugin.mcp_web, "web MCP server"));
  if (plugin.mcp_command > 0) parts.push(`${plural(plugin.mcp_command, "command MCP server")} (waits)`);
  if (plugin.hooks) parts.push("hooks (never run)");
  if (plugin.scripts > 0) parts.push(`${plural(plugin.scripts, "script")} (never run)`);
  return <p className="text-sm text-muted">{parts.join(" · ")}</p>;
}

function Review({ review }: { review: PluginReview }) {
  return (
    <div className="mt-3 flex flex-col gap-4 border-t border-line pt-3 text-sm">
      <p className="text-xs text-faint">
        Everything below is in the plugin's own words. Not checked. Nothing in it runs or can be used yet.
      </p>
      {(review.hooks || review.scripts > 0) && (
        <p className="flex items-start gap-2 rounded-lg bg-warn-soft px-3 py-2 text-ink">
          <FileWarning className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          This plugin brings {review.hooks ? "hooks" : ""}
          {review.hooks && review.scripts > 0 ? " and " : ""}
          {review.scripts > 0 ? plural(review.scripts, "script") : ""}: code meant to run on this machine. It never
          runs in Agent Zaaheen.
        </p>
      )}
      <section>
        <h4 className="font-medium text-ink">Skills ({review.skills.length})</h4>
        {review.skills.length === 0 ? (
          <p className="text-muted">None.</p>
        ) : (
          <ul className="mt-1 flex flex-col gap-1">
            {review.skills.map((skill) => (
              <li key={skill.folder}>
                <span className="font-mono text-xs text-ink">{skill.id ?? skill.folder}</span>
                {skill.problem !== null ? (
                  <span className="text-alert"> · can't be used: {skill.problem}</span>
                ) : (
                  <span className="text-muted">
                    {" "}
                    · {skill.description}
                    {skill.invocation === "manual" ? " (only when asked by name)" : ""}
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h4 className="font-medium text-ink">MCP servers ({review.mcp_servers.length})</h4>
        {review.mcp_servers.length === 0 ? (
          <p className="text-muted">None.</p>
        ) : (
          <ul className="mt-1 flex flex-col gap-1">
            {review.mcp_servers.map((server) => (
              <li key={server.name}>
                <span className="font-mono text-xs text-ink">{server.name}</span>
                <span className="text-muted">
                  {server.kind === "web"
                    ? ` · web address ${server.url ?? ""}`
                    : server.kind === "command"
                      ? ` · a program on this machine (${server.command ?? ""}): waits until it can run locked away`
                      : " · not a kind Agent Zaaheen knows"}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h4 className="font-medium text-ink">Files ({review.files.length})</h4>
        <ul className="mt-1 flex flex-col gap-1">
          {review.files.map((file) => (
            <li key={file.path}>
              <details>
                <summary className="cursor-pointer">
                  <span className="font-mono text-xs text-ink">{file.path}</span>
                  <span className="text-muted">
                    {" "}
                    · {KIND[file.kind]} · {size(file.size)}
                  </span>
                </summary>
                {file.text !== null ? (
                  <pre className="mt-1 max-h-80 overflow-auto rounded-lg bg-raised p-2 font-mono text-xs whitespace-pre-wrap text-ink">
                    {file.text}
                  </pre>
                ) : (
                  <p className="mt-1 text-xs text-faint">Not shown: not text, or too long to show.</p>
                )}
              </details>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

function PluginCard({
  plugin,
  busy,
  onRemove,
}: {
  plugin: PluginSummary;
  busy: boolean;
  onRemove: (name: string) => void;
}) {
  const [review, setReview] = useState<PluginReview | null>(null);
  const [open, setOpen] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  function toggle() {
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    if (review !== null) return;
    api.pluginReview(plugin.name).then(setReview, (failure: unknown) => {
      setProblem(pluginProblem(failure));
    });
  }

  return (
    <article className="rounded-xl border border-line bg-panel p-4" aria-label={plugin.name}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="flex items-center gap-2 font-medium text-ink">
            <FileArchive className="size-4 text-faint" aria-hidden="true" />
            <span className="font-mono">{plugin.name}</span>
            {plugin.version !== null && <span className="text-sm text-faint">v{plugin.version}</span>}
          </h3>
          {plugin.description !== "" && <p className="mt-1 text-sm text-muted">{plugin.description}</p>}
        </div>
        <span className="inline-flex shrink-0 items-center rounded-md bg-warn-soft px-2 py-0.5 text-xs font-medium text-ink">
          Kept for review · nothing in it runs
        </span>
      </div>
      <div className="mt-2">
        <Brings plugin={plugin} />
        <p className="text-xs text-faint">
          Uploaded {ago(plugin.added_at)} · {size(plugin.size)} · {plugin.layout} layout
        </p>
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className={button} onClick={toggle} aria-expanded={open}>
          <Search className="size-4" aria-hidden="true" />
          {open ? "Hide review" : "Review"}
        </button>
        <button
          type="button"
          className={button}
          disabled={busy}
          onClick={() => {
            onRemove(plugin.name);
          }}
        >
          <Trash2 className="size-4" aria-hidden="true" />
          Remove
        </button>
      </div>
      {open && problem !== null && <p className="mt-2 text-sm text-alert">{problem}</p>}
      {open && review === null && problem === null && <p className="mt-2 text-sm text-muted">Loading…</p>}
      {open && review !== null && <Review review={review} />}
    </article>
  );
}

export function CustomPluginsPanel() {
  const [page, setPage] = useState<CustomPluginsPage | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api.customPlugins().then(
      (found) => {
        if (live) setPage(found);
      },
      () => {
        if (live) setLoadFailed(true);
      },
    );
    return () => {
      live = false;
    };
  }, []);

  function change(call: Promise<CustomPluginsPage>) {
    setBusy(true);
    setError(null);
    call.then(
      (next) => {
        setPage(next);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(pluginProblem(failure));
        setBusy(false);
      },
    );
  }

  async function upload(file: File, limit: number) {
    if (file.size > limit) {
      setError(`That file is over ${size(limit)}; plugins can be ${size(limit)} at most.`);
      return;
    }
    setBusy(true);
    setError(null);
    let encoded: string;
    try {
      encoded = toBase64(new Uint8Array(await file.arrayBuffer()));
    } catch {
      setError("The file could not be read.");
      setBusy(false);
      return;
    }
    change(api.uploadPlugin(encoded));
  }

  if (loadFailed) {
    return <p className="text-muted">Uploaded plugins could not be loaded. Reload the page to try again.</p>;
  }
  if (page === null) return null;
  if (!page.available) return null;

  return (
    <section aria-label="Custom plugins" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-medium text-ink">Your uploaded plugins</h2>
          <p className="text-sm text-muted">
            Upload a plugin as a .zip to look at everything in it. It is kept for review only: nothing in it runs, and
            nothing in it can be used yet.
          </p>
        </div>
        <label className={`${button} cursor-pointer ${busy ? "pointer-events-none opacity-50" : ""}`}>
          <Upload className="size-4" aria-hidden="true" />
          Add custom plugin
          <input
            type="file"
            accept=".zip,application/zip"
            className="sr-only"
            disabled={busy}
            aria-label="Plugin zip"
            onChange={(event) => {
              const file = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (file !== undefined) void upload(file, page.max_bytes);
            }}
          />
        </label>
      </div>
      {error !== null && (
        <p role="alert" className="flex items-start gap-2 text-sm text-alert">
          <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          {error}
        </p>
      )}
      {busy && <p className="text-sm text-muted">Working…</p>}
      {page.plugins.length === 0 ? (
        <p className="text-sm text-muted">None uploaded yet.</p>
      ) : (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(20rem,1fr))] items-start gap-4">
          {page.plugins.map((plugin) => (
            <PluginCard
              key={plugin.name}
              plugin={plugin}
              busy={busy}
              onRemove={(name) => {
                change(api.removePlugin(name));
              }}
            />
          ))}
        </div>
      )}
    </section>
  );
}
