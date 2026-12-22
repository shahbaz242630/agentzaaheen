// The Plugins tab's "Add custom plugin" (ADR-041 slices 4a and 4b). The Chairman
// picks a plugin zip (Claude, Codex or Cursor layout); it is read in memory on
// the laptop and kept for review: nothing in it runs. Each card says what the
// plugin would bring; Review shows every file with its text, its skills, its MCP
// servers, and any hooks or scripts (which never run). Every text is the
// plugin's own words: plain text, never markup, marked as not checked.
// Slice 4b: in the review he ticks the skills he read and approves them with
// Windows Hello; only those skills are then used, by the chat. Switch off takes
// them away at once. A web MCP server inside can be added to the MCP tab as a
// request (tested and approved there like any other). Remove takes it off the
// list at once. Each plugin is a card; its own page holds what it brings, its buttons and its review.
import {
  FileArchive,
  FileWarning,
  ScanFace,
  Plug,
  Power,
  Search,
  Trash2,
  TriangleAlert,
  Upload,
} from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type CustomPluginsPage, type FileKind, type PluginReview, type PluginSummary } from "../api";
import { ago } from "../format";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { mcpProblem } from "./McpPanel";
import { BUTTON, BUTTON_GHOST, NOTE_WARN } from "./ui/controlStyles";
import { DetailBox } from "./ui/KeyDetail";
import { type CardTone, CardGrid, DetailPage, SlickCard, TechDetails } from "./ui/SlickCard";

const MCP_NAME = /^[a-z][a-z0-9_-]{0,31}$/;

const REFUSED: Record<string, string> = {
  "plugin.reserved_name": "That plugin's name belongs to something Agent Zaaheen already has, so it was not kept.",
  "plugin.name_taken":
    "A plugin with that name is already uploaded (or the list of 20 is full). Remove it first to upload a new version.",
  "plugin.not_base64": "The file could not be sent. Try again.",
  "plugin.too_big": "That file is too big.",
  "plugin.unknown_plugin": "That plugin is no longer on the list.",
  "plugin.not_available": "Uploading plugins needs the database: start the dashboard with --switches.",
  "plugin.store_unavailable": "The database did not answer. Try again in a moment.",
  "plugin.passkey_failed": "Windows Hello did not confirm it, so nothing changed.",
  "plugin.changed": "This plugin changed since the page showed it. Reload and review it again.",
  "plugin.no_skills": "Tick at least one skill to approve.",
  "plugin.unknown_skill": "A ticked skill can't be used (it has a problem, or was too long to show). Untick it.",
  "plugin.already_approved": "It is already approved.",
  "plugin.not_on": "It is not switched on.",
  "passkey.not_enrolled": "Set up your passkey first (Customize, Keys).",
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
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  if (failure instanceof ApiError && failure.code !== null) {
    if (failure.code === "plugin.refused") {
      return failure.why === null ? "That zip was refused." : `That zip was refused: ${failure.why}.`;
    }
    const known = REFUSED[failure.code];
    if (known !== undefined) return known;
  }
  return notDone(failure instanceof ApiError ? failure.code : null, "That didn't work. Try again in a moment.");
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

const button = BUTTON;

function Brings({ plugin }: { plugin: PluginSummary }) {
  const parts = [plural(plugin.files, "file"), plural(plugin.skills, "skill")];
  if (plugin.mcp_web > 0) parts.push(plural(plugin.mcp_web, "web MCP server"));
  if (plugin.mcp_command > 0) parts.push(`${plural(plugin.mcp_command, "command MCP server")} (waits)`);
  if (plugin.hooks) parts.push("hooks (never run)");
  if (plugin.scripts > 0) parts.push(`${plural(plugin.scripts, "script")} (never run)`);
  return <p className="text-[13px] text-body">{parts.join(" · ")}</p>;
}

type ReviewProps = {
  review: PluginReview;
  plugin: PluginSummary;
  busy: boolean;
  onApprove: (skills: string[]) => void;
};

function Review({ review, plugin, busy, onApprove }: ReviewProps) {
  const usable = review.skills.filter((skill) => skill.problem === null && skill.id !== null);
  const [ticked, setTicked] = useState<string[]>([]);
  const [mcpSaid, setMcpSaid] = useState<Record<string, string>>({});
  const waiting = plugin.status === "requested";

  function addMcp(name: string, url: string) {
    api.addMcp(name, url).then(
      () => {
        setMcpSaid((said) => ({ ...said, [name]: "Added to the MCP tab as a request. Test and approve it there." }));
      },
      (failure: unknown) => {
        setMcpSaid((said) => ({ ...said, [name]: mcpProblem(failure) }));
      },
    );
  }

  return (
    <div className="flex flex-col gap-4 p-4 text-[13px]">
      <p className="flex items-start gap-1.5 text-xs text-untrusted">
        <TriangleAlert className="mt-px size-3.5 shrink-0 text-warn" aria-hidden="true" />
        {plugin.approved_skills.length > 0
          ? "Everything below is in the plugin's own words. Nothing in it runs; only the skills marked approved are used, by the chat."
          : "Everything below is in the plugin's own words. Not checked. Nothing in it runs or can be used yet."}
      </p>
      {(review.hooks || review.scripts > 0) && (
        <p className={`flex items-start gap-2 ${NOTE_WARN} px-3 py-2`}>
          <FileWarning className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
          This plugin brings {review.hooks ? "hooks" : ""}
          {review.hooks && review.scripts > 0 ? " and " : ""}
          {review.scripts > 0 ? plural(review.scripts, "script") : ""}: code meant to run on this machine. It never
          runs in Agent Zaaheen.
        </p>
      )}
      <section>
        <h4 className="mb-1.5 text-[11px] font-semibold tracking-[0.06em] text-muted uppercase">Skills ({review.skills.length})</h4>
        {waiting && usable.length > 0 && (
          <p className="text-muted">
            Tick the skills you have read and want the chat to use, then approve them with Windows Hello.
          </p>
        )}
        {review.skills.length === 0 ? (
          <p className="text-muted">None.</p>
        ) : (
          <ul className="mt-1 flex flex-col gap-1">
            {review.skills.map((skill) => (
              <li key={skill.folder}>
                {waiting && skill.problem === null && skill.id !== null && (
                  <input
                    type="checkbox"
                    className="mr-2 align-middle accent-brand"
                    aria-label={`Approve ${skill.id}`}
                    checked={ticked.includes(skill.id)}
                    onChange={(event) => {
                      const id = skill.id ?? "";
                      const on = event.currentTarget.checked;
                      setTicked((now) => (on ? [...now, id] : now.filter((t) => t !== id)));
                    }}
                  />
                )}
                <span className="font-mono text-xs text-ink">{skill.id ?? skill.folder}</span>
                {skill.problem !== null ? (
                  <span className="text-alert"> · can't be used: {skill.problem}</span>
                ) : (
                  <span className="text-muted">
                    {" "}
                    · {skill.description}
                    {skill.invocation === "manual" ? " (only when asked by name: the chat won't pick it)" : ""}
                    {skill.id !== null && plugin.approved_skills.includes(skill.id) ? " · approved" : ""}
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}
        {waiting && usable.length > 0 && (
          <button
            type="button"
            className={`${button} mt-2`}
            disabled={busy || ticked.length === 0}
            onClick={() => {
              onApprove(ticked);
            }}
          >
            <ScanFace className="size-4" aria-hidden="true" />
            Approve {ticked.length === 1 ? "1 skill" : `${ticked.length} skills`} with Windows Hello
          </button>
        )}
      </section>
      <section>
        <h4 className="mb-1.5 text-[11px] font-semibold tracking-[0.06em] text-muted uppercase">MCP servers ({review.mcp_servers.length})</h4>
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
                {server.kind === "web" && server.url !== null && (
                  <span className="ml-2 inline-flex items-center gap-2">
                    {MCP_NAME.test(server.name) ? (
                      <button
                        type="button"
                        className={button}
                        onClick={() => {
                          addMcp(server.name, server.url ?? "");
                        }}
                      >
                        <Plug className="size-4" aria-hidden="true" />
                        Add to the MCP tab
                      </button>
                    ) : (
                      <span className="text-xs text-muted">Its name can't be used for a custom MCP server.</span>
                    )}
                    {mcpSaid[server.name] !== undefined && (
                      <span className="text-xs text-muted">{mcpSaid[server.name]}</span>
                    )}
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h4 className="mb-1.5 text-[11px] font-semibold tracking-[0.06em] text-muted uppercase">Files ({review.files.length})</h4>
        <ul className="mt-1 flex flex-col gap-1">
          {review.files.map((file) => (
            <li key={file.path}>
              <details>
                <summary className="cursor-pointer rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand">
                  <span className="font-mono text-xs text-ink">{file.path}</span>
                  <span className="text-muted">
                    {" "}
                    · {KIND[file.kind]} · {size(file.size)}
                  </span>
                </summary>
                {file.text !== null ? (
                  <pre className="mt-1.5 max-h-80 overflow-auto rounded-md border border-line bg-well p-2.5 font-mono text-xs whitespace-pre-wrap text-ink">
                    {file.text}
                  </pre>
                ) : (
                  <p className="mt-1 text-xs text-muted">Not shown: not text, or too long to show.</p>
                )}
              </details>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

type PageProps = {
  plugin: PluginSummary;
  busy: boolean;
  onBack: () => void;
  onRemove: (name: string) => void;
  onApprove: (plugin: PluginSummary, skills: string[]) => void;
  onSwitchOff: (name: string) => void;
};

// The plugin's status in words on its card and page, never colour alone.
function statusOf(plugin: PluginSummary): { status: string; tone: CardTone } {
  return plugin.status === "approved"
    ? { status: `Approved · ${plural(plugin.approved_skills.length, "skill")} used by the chat`, tone: "ok" }
    : { status: "Kept for review · nothing in it runs", tone: "warn" };
}

// One uploaded plugin's own page, in place of the cards: what it brings, its buttons, and its review.
function PluginPage({ plugin, busy, onBack, onRemove, onApprove, onSwitchOff }: PageProps) {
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
    <DetailPage
      back="All uploaded plugins"
      onBack={onBack}
      icon={<FileArchive className="size-5" strokeWidth={1.8} />}
      title={plugin.name}
      subtitle={statusOf(plugin).status}
    >
      <DetailBox title="What it brings">
        {plugin.description !== "" && <p>{plugin.description}</p>}
        <Brings plugin={plugin} />
        {plugin.status === "approved" && (
          <p>
            The chat may use: <span className="font-mono text-xs text-ink">{plugin.approved_skills.join(", ")}</span>
          </p>
        )}
        <p className="text-xs text-muted">Uploaded {ago(plugin.added_at)}</p>
      </DetailBox>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={button} onClick={toggle} aria-expanded={open}>
          <Search className="size-4" aria-hidden="true" />
          {open ? "Hide review" : "Review"}
        </button>
        {plugin.status === "approved" && (
          <button
            type="button"
            className={button}
            disabled={busy}
            onClick={() => {
              onSwitchOff(plugin.name);
            }}
          >
            <Power className="size-4" aria-hidden="true" />
            Switch off
          </button>
        )}
        <button
          type="button"
          className={BUTTON_GHOST}
          disabled={busy}
          onClick={() => {
            onRemove(plugin.name);
          }}
        >
          <Trash2 className="size-3.5" aria-hidden="true" />
          Remove
        </button>
      </div>
      <TechDetails>
        {plugin.version !== null && <p>Version: {plugin.version}</p>}
        <p>Size: {size(plugin.size)}</p>
        <p>Layout: {plugin.layout}</p>
      </TechDetails>
      <div className="rounded-lg border border-line bg-panel shadow-panel empty:hidden">
      {open && problem !== null && <p className="px-4 py-3 text-[13px] text-alert">{problem}</p>}
      {open && review === null && problem === null && <p className="px-4 py-3 text-[13px] text-muted">Loading…</p>}
      {open && review !== null && (
        <Review
          review={review}
          plugin={plugin}
          busy={busy}
          onApprove={(skills) => {
            onApprove(plugin, skills);
          }}
        />
      )}
      </div>
    </DetailPage>
  );
}

export function CustomPluginsPanel() {
  const [page, setPage] = useState<CustomPluginsPage | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [openName, setOpenName] = useState<string | null>(null);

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
    return <p className="text-[13px] text-muted">Uploaded plugins could not be loaded. Reload the page to try again.</p>;
  }
  if (page === null) return null;
  if (!page.available) return null;

  const opened = page.plugins.find((plugin) => plugin.name === openName);
  if (opened !== undefined) {
    return (
      <div className="flex flex-col gap-3">
        <PluginPage
          plugin={opened}
          busy={busy}
          onBack={() => {
            setOpenName(null);
          }}
          onRemove={(name) => {
            setOpenName(null);
            change(api.removePlugin(name));
          }}
          onApprove={(chosen, skills) => {
            change(
              withPasskeyIfNeeded(
                () => api.approvePlugin(chosen.name, chosen.fingerprint, skills),
                () => api.approvePluginOptions(chosen.name, chosen.fingerprint, skills),
                (credential) => api.approvePlugin(chosen.name, chosen.fingerprint, skills, credential),
              ),
            );
          }}
          onSwitchOff={(name) => {
            change(api.switchOffPlugin(name));
          }}
        />
        {error !== null && (
          <p role="alert" className="flex items-start gap-2 text-[13px] text-alert">
            <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
            {error}
          </p>
        )}
        {busy && <p className="text-[13px] text-muted">Working…</p>}
      </div>
    );
  }

  return (
    <section aria-label="Custom plugins" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-[15px] font-semibold tracking-[-0.015em] text-ink">Your uploaded plugins</h2>
          <p className="text-[13px] text-muted">
            Upload a plugin as a .zip to look at everything in it. Nothing in it runs; only the skills you approve
            after reading them are used, by the chat.
          </p>
        </div>
        <label
          className={`${button} cursor-pointer has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-brand ${busy ? "pointer-events-none opacity-45" : ""}`}
        >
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
        <p role="alert" className="flex items-start gap-2 text-[13px] text-alert">
          <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          {error}
        </p>
      )}
      {busy && <p className="text-[13px] text-muted">Working…</p>}
      {page.plugins.length === 0 ? (
        <p className="rounded-lg border border-line bg-panel px-4 py-7 text-center text-[13px] text-muted shadow-panel">None uploaded yet.</p>
      ) : (
        <CardGrid label="Your uploaded plugins">
          {page.plugins.map((plugin) => {
            const look = statusOf(plugin);
            return (
              <SlickCard
                key={plugin.name}
                icon={<FileArchive className="size-4" strokeWidth={1.8} />}
                title={plugin.name}
                status={look.status}
                tone={look.tone}
                control={
                  plugin.status === "approved" ? (
                    <button
                      type="button"
                      className={button}
                      disabled={busy}
                      aria-label={`Switch off ${plugin.name}`}
                      onClick={() => {
                        change(api.switchOffPlugin(plugin.name));
                      }}
                    >
                      <Power className="size-4" aria-hidden="true" />
                      Switch off
                    </button>
                  ) : undefined
                }
                onOpen={() => {
                  setOpenName(plugin.name);
                }}
              />
            );
          })}
        </CardGrid>
      )}
    </section>
  );
}
