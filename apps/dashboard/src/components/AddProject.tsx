import { Plus, X } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { ApiError, api, type RepoList } from "../api";
import { notDone } from "../outerSignIn";
import { BUTTON, BUTTON_GHOST, BUTTON_PRIMARY, FIELD, LABEL, NOTE_ALERT } from "./ui/controlStyles";

type Load<T> = { state: "loading" } | { state: "ready"; data: T } | { state: "failed" };

const REASON: Record<string, string> = {
  "workspaces.read_only":
    "Adding a project needs Agent Zaaheen's database, and this copy was started without one. Restart it with its database turned on.",
  "workspaces.store_unavailable": "Agent Zaaheen's database did not answer. Please try again in a minute.",
  "workspaces.not_allowed": "That is not allowed from here.",
  "workspaces.bad_name": "Give the project a name (up to 80 characters).",
  "workspaces.bad_repo": "That repository name is not written owner/name.",
  "workspaces.name_taken": "A project with that name exists (or did once). Choose another name.",
  "workspaces.repo_taken": "Another project already reads that repository.",
  "workspaces.repo_not_covered":
    "Agent Zaaheen's read-only GitHub keys can't read that repository. Add it to a key on GitHub first.",
  "source.unavailable": "GitHub did not answer. Please try again in a minute.",
};

function said(failure: unknown): string {
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && REASON[code]) ?? notDone(code);
}

export interface Added {
  slug: string;
  name: string;
  repo: string | null;
}

interface Props {
  // The project was added, with the repository it reads (null: none): connect that, then open it.
  onAdded: (added: Added) => void;
}

// "+ Add a project" on the Board (F17 slice 5a): a name and, if wanted, one repository the token covers.
// Nothing in a new project runs or spends, so no Windows Hello here. With a repository, connecting GitHub for it
// comes next (ConnectRepository, signed by the owner), then the scout and agents.
export function AddProject({ onAdded }: Props) {
  const [open, setOpen] = useState(false);
  if (!open) {
    return (
      <button
        type="button"
        onClick={() => {
          setOpen(true);
        }}
        className={`${BUTTON} self-start`}
      >
        <Plus aria-hidden="true" className="size-4" />
        Add a project
      </button>
    );
  }
  return (
    <AddProjectForm
      onClose={() => {
        setOpen(false);
      }}
      onAdded={onAdded}
    />
  );
}

function AddProjectForm({ onClose, onAdded }: Props & { onClose: () => void }) {
  const id = useId();
  const [repos, setRepos] = useState<Load<RepoList>>({ state: "loading" });
  const [name, setName] = useState("");
  const [repo, setRepo] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api.repos().then(
      (data) => {
        if (live) setRepos({ state: "ready", data });
      },
      () => {
        if (live) setRepos({ state: "failed" });
      },
    );
    return () => {
      live = false;
    };
  }, []);

  function submit() {
    setBusy(true);
    setProblem(null);
    const picked = repo === "" ? null : repo;
    api.addProject(name, picked).then(
      (added) => {
        onAdded({ ...added, repo: picked });
      },
      (failure: unknown) => {
        setProblem(said(failure));
        setBusy(false);
      },
    );
  }

  return (
    <form
      aria-labelledby={`${id}-title`}
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
      className="flex max-w-[760px] flex-col gap-4 rounded-lg border border-line bg-panel p-4 shadow-panel"
    >
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 id={`${id}-title`} className="text-[15px] font-semibold tracking-[-0.015em] text-ink">
            Add a project
          </h3>
          <p className="mt-1 text-[13px] text-muted">
            It gets its own workspace. Nothing in it runs or spends until you choose agents and set a cap.
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close Add a project"
          className={BUTTON_GHOST}
        >
          <X aria-hidden="true" className="size-4" />
        </button>
      </div>

      <div className="flex flex-col">
        <label htmlFor={`${id}-name`} className={LABEL}>
          Project name
        </label>
        <input
          id={`${id}-name`}
          value={name}
          maxLength={80}
          required
          onChange={(event) => {
            setName(event.target.value);
          }}
          className={`${FIELD} max-w-md`}
        />
      </div>

      <div className="flex flex-col">
        <label htmlFor={`${id}-repo`} className={LABEL}>
          GitHub repository (read-only)
        </label>
        {repos.state === "loading" && <p className="text-[13px] text-muted">Reading the repositories Agent Zaaheen can see…</p>}
        {repos.state === "failed" && (
          <p className="text-[13px] text-muted">
            The list of repositories could not be read. You can still add the project without one.
          </p>
        )}
        {repos.state === "ready" && !repos.data.connected && (
          <p className="text-[13px] text-muted">
            GitHub is not connected yet, so the project is added without a repository. Then connect GitHub for it on
            the Customize page's Connectors tab: its documents and what it is built with are read from there.
          </p>
        )}
        {repos.state === "ready" && repos.data.connected && (
          <>
            <select
              id={`${id}-repo`}
              value={repo}
              onChange={(event) => {
                setRepo(event.target.value);
              }}
              className={`${FIELD} max-w-md`}
            >
              <option value="">No repository for now</option>
              {repos.data.repos.map((r) => (
                <option key={r.repo} value={r.repo} disabled={r.used_by !== null}>
                  {r.used_by === null ? r.repo : `${r.repo} (used by ${r.used_by})`}
                </option>
              ))}
            </select>
            <p className="mt-1.5 text-[13px] text-muted">
              Only repositories Agent Zaaheen's read-only GitHub keys cover are listed. For another one, add it to a key on
              GitHub first, or add the project without one and connect GitHub for it on the Connectors tab.
            </p>
          </>
        )}
      </div>

      {problem !== null && (
        <p role="alert" className={NOTE_ALERT}>
          {problem}
        </p>
      )}

      <div className="flex flex-wrap gap-3">
        <button
          type="submit"
          disabled={busy || name.trim() === ""}
          className={BUTTON_PRIMARY}
        >
          {busy ? "Adding…" : "Add project"}
        </button>
        <button type="button" onClick={onClose} className={BUTTON}>
          Cancel
        </button>
      </div>
    </form>
  );
}
