// A project's folders on this laptop (F18 slices 1b and 3a, ADR-040, ADR-SEC-012).
// Only the Folder Bridge reads them. File names and text come from the Chairman's own files: shown as
// plain text, never as markup. In Local only nothing about a folder leaves the laptop; in Our server the
// chat may send short passages to our own server's model, each listed under What left this laptop.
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
import { PasskeyProblem, withPasskeyIfNeeded } from "../passkey";

type Load<T> = { state: "loading" } | { state: "ready"; data: T } | { state: "failed" };

const REASON: Record<string, string> = {
  "folders.passkey_failed": "Windows Hello did not confirm it, so nothing changed.",
  "folders.already_picked": "That folder is already connected to this project.",
  "folders.no_such_folder": "That folder is not connected any more.",
  "folders.off": "This folder is set to Off: set it to Local only or Our server to look inside.",
  "folders.store_unavailable": "The laptop database did not answer. Is it running?",
  "folders.not_here": "Folders can only be connected on your laptop's dashboard.",
  "bridge.mode_not_built": "Cloud comes in a later step. For now: Off, Local only or Our server.",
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
    return REASON[failure.code] ?? `Refused (${failure.code}).`;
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

export const SETTING_WORDS: Record<"off" | "local_only" | "our_server", string> = {
  off: "Off",
  local_only: "Local only",
  our_server: "Our server",
};

export const OUR_SERVER_MEANS =
  "Our server: when you ask this project's chat a question, or one of its agents a task, up to 3 short passages of matching files may go with it to our own server's model (never a cloud model). They are checked for secrets first, are not kept there, and each one is listed under What left this laptop. An agent that reads them can no longer use outside tools in that task.";

// One line of the What left this laptop record, in plain words (never a file name).
export function leftWords(r: LeftLaptop["records"][number]): string {
  const when = new Date(r.at).toLocaleString();
  if (r.kind === "passage" && r.scan === "blocked") {
    return `${when}: a passage from folder ${r.folder_short_id} was stopped: it looked like it held a secret, so it never left.`;
  }
  if (r.kind === "passage") {
    const with_ = r.why === "agent.run" ? "for an agent's task" : "with a chat question";
    return `${when}: a passage from folder ${r.folder_short_id} went to our server's model ${with_} (you allowed it with Our server).`;
  }
  return `${when}: ${r.kind} of folder ${r.folder_short_id} to ${r.destination} (${r.why}), approved by ${r.approved_by}, scan ${r.scan}.`;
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
    <section aria-label="Folders on this laptop" className="flex flex-col gap-4">
      <header className="flex flex-col gap-1">
        <h2 className="text-lg font-semibold text-ink">Folders on this laptop</h2>
        <p className="text-sm text-muted">
          Connect a folder to {name}. Only the Folder Bridge reads it: keys, passwords and databases are blocked, and
          nothing outside the folder is ever read. In Local only, nothing about it leaves this laptop. In Our
          server, the chat may send short passages to our own server&apos;s model.
        </p>
      </header>
      {folders.state === "loading" && <p className="text-muted">Loading…</p>}
      {folders.state === "failed" && <p className="text-alert">The folders could not be loaded.</p>}
      {folders.state === "ready" && !folders.data.here && (
        <p className="text-muted">
          Folders can only be connected on your laptop&apos;s dashboard, never on our server.
        </p>
      )}
      {folders.state === "ready" && folders.data.here && (
        <>
          <PickForm onPick={(path, setting) => act(() => signed.pick(slug, path, setting), "Folder connected.")} />
          {said !== null && (
            <p role="status" className="text-sm text-ink">
              {said}
            </p>
          )}
          {folders.data.folders.length === 0 ? (
            <p className="text-muted">No folder connected yet.</p>
          ) : (
            <ul aria-label="Connected folders" className="flex flex-col gap-3">
              {folders.data.folders.map((folder) => (
                <FolderItem key={folder.id} slug={slug} folder={folder} act={act} />
              ))}
            </ul>
          )}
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
    <form
      className="flex flex-col gap-2 rounded-xl border border-line px-4 py-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (path.trim() !== "") void onPick(path.trim(), setting);
      }}
    >
      <label htmlFor={`${ids}-path`} className="text-sm font-medium text-ink">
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
        className="min-h-11 rounded-lg border border-line px-3 text-ink"
      />
      <fieldset className="flex flex-wrap gap-4 text-sm">
        <legend className="mb-1 font-medium text-ink">Where the thinking happens</legend>
        {(["off", "local_only", "our_server"] as const).map((s) => (
          <label key={s} className="flex items-center gap-2">
            <input
              type="radio"
              name={`${ids}-setting`}
              checked={setting === s}
              onChange={() => {
                setSetting(s);
              }}
            />
            {SETTING_WORDS[s]}
          </label>
        ))}
        <label className="flex items-center gap-2 text-faint">
          <input type="radio" disabled /> Cloud (later)
        </label>
      </fieldset>
      {setting === "our_server" && <p className="text-sm text-muted">{OUR_SERVER_MEANS}</p>}
      <button type="submit" className="min-h-11 self-start rounded-lg bg-brand px-4 text-sm font-medium text-on-brand">
        Connect with Windows Hello
      </button>
    </form>
  );
}

type Act = (work: () => Promise<unknown>, done: string) => Promise<void>;

function FolderItem({ slug, folder, act }: { slug: string; folder: Folder; act: Act }) {
  const [open, setOpen] = useState(false);
  const readable = folder.setting !== "off";
  const others = (["off", "local_only", "our_server"] as const).filter((s) => s !== folder.setting);
  return (
    <li className="flex flex-col gap-2 rounded-xl border border-line px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium break-all text-ink">{folder.path}</span>
        <span className="rounded-full bg-line px-2 text-xs text-ink">{SETTING_WORDS[folder.setting]}</span>
      </div>
      <p className="text-sm text-muted">{statusWords(folder)}</p>
      {folder.setting === "our_server" && <p className="text-xs text-muted">{OUR_SERVER_MEANS}</p>}
      <div className="flex flex-wrap gap-2 text-sm">
        {others.map((s) => (
          <button
            key={s}
            type="button"
            className="min-h-11 rounded-lg border border-line px-3"
            onClick={() => void act(() => signed.setting(slug, folder.id, s), `Set to ${SETTING_WORDS[s]}.`)}
          >
            {s === "off" ? "Set to Off" : `Set to ${SETTING_WORDS[s]} (Windows Hello)`}
          </button>
        ))}
        {readable && (
          <button
            type="button"
            className="min-h-11 rounded-lg border border-line px-3"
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
          className="min-h-11 rounded-lg border border-line px-3 text-alert"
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
    <div className="flex flex-col gap-3 border-t border-line pt-3">
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          api.searchFolder(slug, folder.id, query).then(setFound, (failure: unknown) => {
            setFound(reasonFor(failure));
          });
        }}
      >
        <label htmlFor={`${ids}-q`} className="text-sm font-medium text-ink">
          Search its words
        </label>
        <input
          id={`${ids}-q`}
          value={query}
          maxLength={420}
          onChange={(event) => {
            setQuery(event.target.value);
          }}
          className="min-h-11 rounded-lg border border-line px-3 text-ink"
        />
        <button type="submit" className="min-h-11 rounded-lg border border-line px-3 text-sm">
          Search
        </button>
      </form>
      {typeof found === "string" && <p className="text-sm text-alert">{found}</p>}
      {found !== null && typeof found !== "string" && (
        <ul aria-label="Search results" className="flex flex-col gap-1 text-sm">
          {found.hits.length === 0 && <li className="text-muted">Nothing found.</li>}
          {found.hits.map((hit) => (
            <li key={`${hit.name}-${String(hit.line)}`}>
              <span className="font-medium text-ink">
                {hit.name}:{String(hit.line)}
              </span>{" "}
              <span className="text-muted">{hit.text}</span>
            </li>
          ))}
        </ul>
      )}
      <p className="text-sm text-muted">In: {where === "" ? "the folder itself" : where}</p>
      {listing.state === "failed" && <p className="text-sm text-alert">This folder could not be listed.</p>}
      {listing.state === "ready" && (
        <ul aria-label="Folder contents" className="flex flex-col gap-1 text-sm">
          {where !== "" && (
            <li>
              <button
                type="button"
                className="underline"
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
                    className="underline"
                    onClick={() => {
                      setWhere(path);
                    }}
                  >
                    {entry.name}/
                  </button>
                )}
                {entry.refused === null && entry.kind === "file" && (
                  <button type="button" className="underline" onClick={() => void open(path)}>
                    {entry.name}
                  </button>
                )}
                {(entry.refused !== null || (entry.kind !== "file" && entry.kind !== "folder")) && (
                  <span className="text-faint">{entry.name}</span>
                )}
                {entry.why !== null && <span className="text-faint">· {entry.why}</span>}
                {entry.refused === "bridge.blocked_name" && entry.kind === "file" && (
                  <button
                    type="button"
                    className="text-xs underline"
                    onClick={() => void act(() => signed.unblock(slug, folder.id, path), "File unblocked.")}
                  >
                    Unblock this file (Windows Hello)
                  </button>
                )}
              </li>
            );
          })}
          {listing.data.cut && <li className="text-faint">Only the first 500 entries are shown.</li>}
        </ul>
      )}
      {typeof file === "string" && <p className="text-sm text-alert">{file}</p>}
      {file !== null && typeof file !== "string" && (
        <figure className="flex flex-col gap-1">
          <figcaption className="text-sm font-medium text-ink">{file.name}</figcaption>
          <pre className="max-h-96 overflow-auto rounded-lg bg-line/40 p-3 text-xs whitespace-pre-wrap text-ink">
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
  return (
    <section aria-label="What left this laptop" className="flex flex-col gap-1 rounded-xl bg-line/30 px-4 py-3">
      <h3 className="font-semibold text-ink">What left this laptop</h3>
      {left.state === "loading" && <p className="text-sm text-muted">Loading…</p>}
      {left.state === "failed" && <p className="text-sm text-alert">The record could not be read.</p>}
      {left.state === "ready" && left.data.records.length === 0 && (
        <p className="text-sm text-muted">Nothing about this project&apos;s folders has left this laptop.</p>
      )}
      {left.state === "ready" && left.data.records.length > 0 && (
        <ul className="flex flex-col gap-1 text-sm text-ink">
          {left.data.records.map((r, i) => (
            <li key={`${r.at}-${r.folder_short_id}-${String(i)}`}>{leftWords(r)}</li>
          ))}
        </ul>
      )}
    </section>
  );
}
