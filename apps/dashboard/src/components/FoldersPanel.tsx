// A project's folders on this laptop (F18 slices 1b and 3a, ADR-040, ADR-SEC-012).
// Only the Folder Bridge reads them. File names and text come from the Chairman's own files: shown as
// plain text, never as markup. In Local only nothing about a folder leaves the laptop; in "Your model host
// (private)" (stored as our_server) the chat may send short passages to the private model host the folder
// was approved for, each listed under What left this laptop. When that host changes the folder pauses until
// it is approved again (ADR-046 slice 4).
import {
  CircleCheck,
  CircleMinus,
  Clock,
  FileText,
  Folder as FolderIcon,
  ScanFace,
  Search,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useId, useState } from "react";

import {
  ApiError,
  api,
  type Folder,
  type FolderCounts,
  type FolderListing,
  type FolderSearch,
  type FolderSetting,
  type FolderText,
  type Folders,
  type LeftLaptop,
} from "../api";
import { notDone } from "../outerSignIn";
import { PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import {
  BUTTON,
  BUTTON_DANGER,
  BUTTON_PRIMARY,
  FIELD,
  FIELD_MONO,
  LABEL,
  LINK_BUTTON,
  MODE_CHIP,
  NOTE_PLAIN,
} from "./ui/controlStyles";
import { Panel } from "./ui/Panel";

type Load<T> = { state: "loading" } | { state: "ready"; data: T } | { state: "failed" };

const REASON: Record<string, string> = {
  "folders.passkey_failed": "Windows Hello did not confirm it, so nothing changed.",
  "folders.already_picked": "That folder is already connected to this project.",
  "folders.no_such_folder": "That folder is not connected any more.",
  "folders.off": "This folder is set to Off: set it to Local only or Your model host (private) to look inside.",
  "folders.store_unavailable": "The database did not answer. Is it running?",
  "folders.not_here": "Folders can only be connected on your laptop's dashboard.",
  "bridge.mode_not_built": "Cloud comes in a later step. For now: Off, Local only or Your model host (private).",
  "bridge.folder_refused":
    "That folder cannot be connected: a whole drive, your home folder, Windows, Program Files and AppData are never allowed.",
  "bridge.not_found": "There is no folder or file there.",
  "bridge.not_a_folder": "That is not a folder.",
  "bridge.not_a_file": "Only a single file can be unblocked, never a folder.",
  "bridge.not_absolute": "Type the folder's full path, for example C:\\Projects\\MyApp.",
  "bridge.blocked_name": "Blocked: it looks like a key, password, database or backup.",
  "bridge.secret_in_file": "Refused: the file holds something that looks like a key or password.",
  "bridge.bad_query": "Search for one to ten plain words.",
};

export function reasonFor(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return failure.message;
  if (failure instanceof ApiError && failure.code !== null) {
    return REASON[failure.code] ?? notDone(failure.code, `Refused (${failure.code}).`);
  }
  return "That did not work. Is the dashboard still running?";
}

// The folder's counts, in plain words (never a file name).
export function statusWords(folder: Folder): string {
  const status: FolderCounts | null = folder.status;
  if (folder.setting === "off") return "Off: nothing is read.";
  if (status === null) return "Not read yet: it is read within 15 minutes.";
  if (status.state === "not_ready") return "Not ready: the folder could not be read (moved or renamed?).";
  const parts = [`${String(status.indexed)} files indexed`];
  const skipped: [number, string][] = [
    [status.blocked, "blocked"],
    [status.too_big, "too big"],
    [status.binary, "not text"],
    [status.online_only, "online only"],
    [status.unreadable, "unreadable"],
    [status.links_not_followed, "links not followed"],
  ];
  for (const [count, words] of skipped) if (count > 0) parts.push(`${String(count)} ${words}`);
  return `Ready: ${parts.join(", ")}${status.cut ? " (only the first 20,000 files)" : ""}.`;
}

// The icon and colour beside the counts: each state has its own shape, never colour alone.
function statusLook(folder: Folder): { icon: LucideIcon; tone: string } {
  if (folder.setting === "off") return { icon: CircleMinus, tone: "text-muted" };
  if (folder.status === null) return { icon: Clock, tone: "text-muted" };
  if (folder.status.state === "not_ready") return { icon: TriangleAlert, tone: "text-warn" };
  return { icon: CircleCheck, tone: "text-ok" };
}

export const SETTING_WORDS: Record<"off" | "local_only" | "our_server", string> = {
  off: "Off",
  local_only: "Local only",
  our_server: "Your model host (private)",
};

export const OUR_SERVER_MEANS =
  "Your model host (private): when you ask this project's chat a question, or one of its agents a task, up to 3 short passages of matching files may go with it to the model host the owner marked private (never a cloud model). They are checked for secrets first, and each one is listed under What left this laptop. An agent that reads them can no longer use outside tools in that task. If the private host changes, the folder pauses until you approve it again.";

export const PAUSED_MEANS =
  "Paused: this folder was approved for another model host than the one the chat uses now (or that host may not have customer data right now), so nothing is sent. Set it to Your model host (private) again to approve the host in use.";

type LeftRecord = LeftLaptop["records"][number];

// One line of the What left this laptop record, split into when, what and where to (never a file name).
export function leftParts(r: LeftRecord): { when: string; what: string; where: string } {
  const when = new Date(r.at).toLocaleString();
  const where = r.destination === "our_server" ? "Your model host (private)" : r.destination;
  if (r.kind === "passage" && r.scan === "blocked") {
    return {
      when,
      what: `a passage from folder ${r.folder_short_id} was stopped: it looked like it held a secret, so it never left.`,
      where: "Stayed on this laptop",
    };
  }
  if (r.kind === "passage") {
    const with_ = r.why === "agent.run" ? "for an agent's task" : "with a chat question";
    return {
      when,
      what: `a passage from folder ${r.folder_short_id} went to your private model host ${with_} (you allowed it with Your model host (private)).`,
      where,
    };
  }
  return {
    when,
    what: `${r.kind} of folder ${r.folder_short_id} to ${r.destination} (${r.why}), approved by ${r.approved_by}, scan ${r.scan}.`,
    where,
  };
}

// The same line as one sentence.
export function leftWords(r: LeftRecord): string {
  const { when, what } = leftParts(r);
  return `${when}: ${what}`;
}

function capitalised(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const signed = {
  pick: (slug: string, path: string, setting: FolderSetting) =>
    withPasskeyIfNeeded(
      () => api.pickFolder(slug, path, setting),
      () => api.pickFolderOptions(slug, path, setting),
      (credential) => api.pickFolder(slug, path, setting, credential),
    ),
  setting: (slug: string, id: string, setting: FolderSetting) =>
    withPasskeyIfNeeded(
      () => api.folderSetting(slug, id, setting),
      () => api.folderSettingOptions(slug, id, setting),
      (credential) => api.folderSetting(slug, id, setting, credential),
    ),
  unblock: (slug: string, id: string, name: string) =>
    withPasskeyIfNeeded(
      () => api.unblockFile(slug, id, name),
      () => api.unblockFileOptions(slug, id, name),
      (credential) => api.unblockFile(slug, id, name, credential),
    ),
};

export function FoldersPanel({ slug, name }: { slug: string; name: string }) {
  const [folders, setFolders] = useState<Load<Folders>>({ state: "loading" });
  const [said, setSaid] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let live = true;
    api.folders(slug).then(
      (data) => {
        if (live) setFolders({ state: "ready", data });
      },
      () => {
        if (live) setFolders({ state: "failed" });
      },
    );
    return () => {
      live = false;
    };
  }, [slug, version]);

  async function act(work: () => Promise<unknown>, done: string) {
    setSaid(null);
    try {
      await work();
      setSaid(done);
      setVersion((v) => v + 1);
    } catch (failure) {
      setSaid(reasonFor(failure));
    }
  }

  return (
    <section aria-label="Folders on this laptop" className="flex flex-col gap-3">
      <p className="max-w-[80ch] text-[13px] text-muted">
        Connect a folder to {name}. Only the Folder Bridge reads it: keys, passwords and databases are blocked, and
        nothing outside the folder is ever read. In Local only, nothing about it leaves this laptop. In Your model host
        (private), the chat may send short passages to the model host the owner marked private.
      </p>
      {folders.state === "loading" && <p className="text-[13px] text-muted">Loading…</p>}
      {folders.state === "failed" && (
        <p className="inline-flex items-center gap-1.5 text-[13px] text-alert">
          <TriangleAlert className="size-4 shrink-0" aria-hidden="true" />
          The folders could not be loaded.
        </p>
      )}
      {folders.state === "ready" && !folders.data.here && (
        <p className={NOTE_PLAIN}>Folders can only be connected on your laptop&apos;s dashboard, never on our server.</p>
      )}
      {folders.state === "ready" && folders.data.here && (
        <>
          {said !== null && (
            <p role="status" className={NOTE_PLAIN}>
              {said}
            </p>
          )}
          <Panel
            title={folders.data.folders.length === 1 ? "Connected folder" : "Connected folders"}
            meta={`${String(folders.data.folders.length)} connected`}
            bodyClassName=""
          >
            {folders.data.folders.length === 0 ? (
              <p className="p-4 text-[13px] text-muted">No folder connected yet.</p>
            ) : (
              <ul aria-label="Connected folders" className="divide-y divide-line">
                {folders.data.folders.map((folder) => (
                  <FolderItem key={folder.id} slug={slug} folder={folder} act={act} />
                ))}
              </ul>
            )}
          </Panel>
          <PickForm onPick={(path, setting) => act(() => signed.pick(slug, path, setting), "Folder connected.")} />
          <LeftLaptopPanel slug={slug} />
        </>
      )}
    </section>
  );
}

function PickForm({ onPick }: { onPick: (path: string, setting: FolderSetting) => Promise<void> }) {
  const [path, setPath] = useState("");
  const [setting, setSetting] = useState<FolderSetting>("local_only");
  const ids = useId();
  return (
    <Panel title="Connect a folder">
      <form
        className="flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          if (path.trim() !== "") void onPick(path.trim(), setting);
        }}
      >
        <div>
          <label htmlFor={`${ids}-path`} className={LABEL}>
            Folder path
          </label>
          <input
            id={`${ids}-path`}
            value={path}
            maxLength={260}
            placeholder="C:\Projects\MyApp"
            onChange={(event) => {
              setPath(event.target.value);
            }}
            className={`${FIELD_MONO} max-w-xl`}
          />
        </div>
        <fieldset>
          <legend className={LABEL}>Where the thinking happens</legend>
          <div className="flex flex-wrap gap-1.5">
            {(["off", "local_only", "our_server"] as const).map((s) => (
              <label key={s} className={`${MODE_CHIP} cursor-pointer`}>
                <input
                  type="radio"
                  name={`${ids}-setting`}
                  checked={setting === s}
                  onChange={() => {
                    setSetting(s);
                  }}
                  className="sr-only"
                />
                {SETTING_WORDS[s]}
              </label>
            ))}
            <label className={MODE_CHIP}>
              <input type="radio" disabled className="sr-only" /> Cloud (later)
            </label>
          </div>
        </fieldset>
        {setting === "our_server" && <p className="max-w-[80ch] text-[12.5px] text-muted">{OUR_SERVER_MEANS}</p>}
        <button type="submit" className={`${BUTTON_PRIMARY} self-start`}>
          <ScanFace className="size-4" aria-hidden="true" />
          Connect with Windows Hello
        </button>
      </form>
    </Panel>
  );
}

type Act = (work: () => Promise<unknown>, done: string) => Promise<void>;

function FolderItem({ slug, folder, act }: { slug: string; folder: Folder; act: Act }) {
  const [open, setOpen] = useState(false);
  const ids = useId();
  const readable = folder.setting !== "off";
  const look = statusLook(folder);
  const StatusIcon = look.icon;
  return (
    <li className="flex flex-col gap-4 p-4">
      <p className="flex items-center gap-2.5 font-mono text-[14px] break-all text-ink">
        <FolderIcon className="size-4 shrink-0 text-brand" aria-hidden="true" />
        {folder.path}
      </p>
      <div>
        <span id={`${ids}-modes`} className={LABEL}>
          Where the folder may be read
        </span>
        <div role="group" aria-labelledby={`${ids}-modes`} className="flex flex-wrap gap-1.5">
          {(["off", "local_only", "our_server"] as const).map((s) =>
            s === folder.setting ? (
              <button key={s} type="button" aria-pressed="true" className={MODE_CHIP}>
                <span>{SETTING_WORDS[s]}</span>
                <span className="sr-only"> (current setting)</span>
              </button>
            ) : (
              <button
                key={s}
                type="button"
                aria-pressed="false"
                aria-label={s === "off" ? "Set to Off" : `Set to ${SETTING_WORDS[s]} (Windows Hello)`}
                title={s === "off" ? undefined : "Windows Hello confirms this change"}
                className={MODE_CHIP}
                onClick={() => void act(() => signed.setting(slug, folder.id, s), `Set to ${SETTING_WORDS[s]}.`)}
              >
                {s !== "off" && <ScanFace className="size-3.5 text-muted" aria-hidden="true" />}
                {SETTING_WORDS[s]}
              </button>
            ),
          )}
          <button type="button" disabled className={MODE_CHIP}>
            Cloud (later)
          </button>
        </div>
      </div>
      <div className="flex flex-col gap-1">
        <p className={`inline-flex items-center gap-1.5 text-[13.5px] ${look.tone}`}>
          <StatusIcon className="size-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
          <span className="text-ink">{statusWords(folder)}</span>
        </p>
        {readable && folder.status !== null && folder.status.blocked > 0 && (
          <p className="text-[12.5px] text-muted">Blocked files (keys, passwords, databases) never leave this laptop.</p>
        )}
        {folder.setting === "our_server" && folder.paused && (
          <p className="inline-flex items-start gap-1.5 text-[12.5px] text-ink" role="status">
            <TriangleAlert className="mt-0.5 size-3.5 shrink-0 text-warn" aria-hidden="true" />
            {PAUSED_MEANS}
          </p>
        )}
        {folder.setting === "our_server" && <p className="text-[12.5px] text-muted">{OUR_SERVER_MEANS}</p>}
      </div>
      <div className="flex flex-wrap gap-2">
        {readable && (
          <button
            type="button"
            className={BUTTON}
            aria-expanded={open}
            onClick={() => {
              setOpen(!open);
            }}
          >
            {open ? "Close" : "Look inside"}
          </button>
        )}
        <button
          type="button"
          className={BUTTON_DANGER}
          onClick={() => void act(() => api.removeFolder(slug, folder.id), "Folder disconnected.")}
        >
          Disconnect
        </button>
      </div>
      {open && readable && <Explorer slug={slug} folder={folder} act={act} />}
    </li>
  );
}

function Explorer({ slug, folder, act }: { slug: string; folder: Folder; act: Act }) {
  const [where, setWhere] = useState("");
  const [listing, setListing] = useState<Load<FolderListing>>({
    state: "loading",
  });
  const [file, setFile] = useState<FolderText | string | null>(null);
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<FolderSearch | string | null>(null);
  const ids = useId();

  useEffect(() => {
    let live = true;
    api.browseFolder(slug, folder.id, where).then(
      (data) => {
        if (live) setListing({ state: "ready", data });
      },
      () => {
        if (live) setListing({ state: "failed" });
      },
    );
    return () => {
      live = false;
    };
  }, [slug, folder.id, where]);

  async function open(path: string) {
    try {
      setFile(await api.readFile(slug, folder.id, path));
    } catch (failure) {
      setFile(reasonFor(failure));
    }
  }

  return (
    <div className="flex flex-col gap-3 rounded-md border border-line bg-well p-3.5">
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          api.searchFolder(slug, folder.id, query).then(setFound, (failure: unknown) => {
            setFound(reasonFor(failure));
          });
        }}
      >
        <div className="min-w-0 flex-1 basis-56">
          <label htmlFor={`${ids}-q`} className={LABEL}>
            Search its words
          </label>
          <input
            id={`${ids}-q`}
            value={query}
            maxLength={420}
            onChange={(event) => {
              setQuery(event.target.value);
            }}
            className={`${FIELD} bg-panel`}
          />
        </div>
        <button type="submit" className={BUTTON}>
          <Search className="size-4" aria-hidden="true" />
          Search
        </button>
      </form>
      {typeof found === "string" && <p className="text-[13px] text-alert">{found}</p>}
      {found !== null && typeof found !== "string" && (
        <ul aria-label="Search results" className="flex flex-col gap-1 text-[13px]">
          {found.hits.length === 0 && <li className="text-muted">Nothing found.</li>}
          {found.hits.map((hit) => (
            <li key={`${hit.name}-${String(hit.line)}`}>
              <span className="font-mono text-[12.5px] text-ink">
                {hit.name}:{String(hit.line)}
              </span>{" "}
              <span className="text-muted">{hit.text}</span>
            </li>
          ))}
        </ul>
      )}
      <p className="text-xs text-muted">
        In: <span className="font-mono">{where === "" ? "the folder itself" : where}</span>
      </p>
      {listing.state === "failed" && <p className="text-[13px] text-alert">This folder could not be listed.</p>}
      {listing.state === "ready" && (
        <ul aria-label="Folder contents" className="flex flex-col gap-1 font-mono text-[12.5px]">
          {where !== "" && (
            <li>
              <button
                type="button"
                className={`${LINK_BUTTON} font-sans text-[13px]`}
                onClick={() => {
                  setWhere(where.split("/").slice(0, -1).join("/"));
                }}
              >
                Up one folder
              </button>
            </li>
          )}
          {listing.data.entries.map((entry) => {
            const path = listing.data.folder === "" ? entry.name : `${listing.data.folder}/${entry.name}`;
            return (
              <li key={entry.name} className="flex flex-wrap items-center gap-2">
                {entry.refused === null && entry.kind === "folder" && (
                  <button
                    type="button"
                    className={LINK_BUTTON}
                    onClick={() => {
                      setWhere(path);
                    }}
                  >
                    {entry.name}/
                  </button>
                )}
                {entry.refused === null && entry.kind === "file" && (
                  <button type="button" className={LINK_BUTTON} onClick={() => void open(path)}>
                    {entry.name}
                  </button>
                )}
                {(entry.refused !== null || (entry.kind !== "file" && entry.kind !== "folder")) && (
                  <span className="text-faint">{entry.name}</span>
                )}
                {entry.why !== null && <span className="font-sans text-faint">· {entry.why}</span>}
                {entry.refused === "bridge.blocked_name" && entry.kind === "file" && (
                  <button
                    type="button"
                    className={`${LINK_BUTTON} font-sans text-xs`}
                    onClick={() => void act(() => signed.unblock(slug, folder.id, path), "File unblocked.")}
                  >
                    Unblock this file (Windows Hello)
                  </button>
                )}
              </li>
            );
          })}
          {listing.data.cut && <li className="font-sans text-faint">Only the first 500 entries are shown.</li>}
        </ul>
      )}
      {typeof file === "string" && <p className="text-[13px] text-alert">{file}</p>}
      {file !== null && typeof file !== "string" && (
        <figure className="flex flex-col gap-1.5">
          <figcaption className="inline-flex items-center gap-1.5 font-mono text-[12.5px] text-ink">
            <FileText className="size-3.5 text-muted" aria-hidden="true" />
            {file.name}
          </figcaption>
          <pre className="max-h-96 overflow-auto rounded-md border border-line bg-panel p-3 font-mono text-xs whitespace-pre-wrap text-ink">
            {file.text}
          </pre>
          {file.cut && <p className="text-xs text-faint">Only the start of the file is shown.</p>}
        </figure>
      )}
    </div>
  );
}

function LeftLaptopPanel({ slug }: { slug: string }) {
  const [left, setLeft] = useState<Load<LeftLaptop>>({ state: "loading" });
  useEffect(() => {
    let live = true;
    api.leftLaptop(slug).then(
      (data) => {
        if (live) setLeft({ state: "ready", data });
      },
      () => {
        if (live) setLeft({ state: "failed" });
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  const records = left.state === "ready" ? left.data.records : [];
  return (
    <Panel
      title="What left this laptop"
      meta={left.state === "ready" && records.length > 0 ? `${String(records.length)} kept on record` : undefined}
      bodyClassName=""
    >
      {left.state === "loading" && <p className="p-4 text-[13px] text-muted">Loading…</p>}
      {left.state === "failed" && <p className="p-4 text-[13px] text-alert">The record could not be read.</p>}
      {left.state === "ready" && records.length === 0 && (
        <p className="p-4 text-[13px] text-muted">Nothing about this project&apos;s folders has left this laptop.</p>
      )}
      {left.state === "ready" && records.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-[13px]">
            <thead>
              <tr>
                <th scope="col" className="border-b border-line px-4 py-2 text-left text-xs font-medium text-muted">
                  When
                </th>
                <th scope="col" className="border-b border-line px-4 py-2 text-left text-xs font-medium text-muted">
                  What
                </th>
                <th scope="col" className="border-b border-line px-4 py-2 text-left text-xs font-medium text-muted">
                  Where to
                </th>
              </tr>
            </thead>
            <tbody>
              {records.map((r, i) => {
                const parts = leftParts(r);
                return (
                  <tr key={`${r.at}-${r.folder_short_id}-${String(i)}`} className="border-b border-line last:border-b-0">
                    <td className="px-4 py-2.5 align-top font-mono text-[12.5px] whitespace-nowrap text-body">
                      {parts.when}
                    </td>
                    <td className="px-4 py-2.5 align-top text-ink">{capitalised(parts.what)}</td>
                    <td className="px-4 py-2.5 align-top whitespace-nowrap text-body">{parts.where}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

