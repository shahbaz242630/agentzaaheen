// Healthchecks checks are matched to their project automatically (20 Dec 2026). One Healthchecks project often
// holds the checks of every product; the server matches each check to its project by itself: one the owner
// chose for it, one tagged with the project's tag (its short name, unless the connection set another), or one whose
// name starts with the project's name. Nothing to tag by hand.
//
// - `HealthchecksTagChoice`: the Connect wizard's note saying so, with "Use a different tag" folded away.
// - `UnownedChecks`: the checks that belong to no project (no match, or two), each with a "Belongs to" choice
//   that Windows Hello signs. Names come from Healthchecks: shown as plain text only.
import { CircleHelp, ScanFace, TriangleAlert } from "lucide-react";
import { type ReactNode, useEffect, useId, useState } from "react";

import { ApiError, api, type AssignInput, type AssignmentsPage, type UnownedItem } from "../api";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { BUTTON_PRIMARY, FIELD, LABEL, NOTE_ALERT, NOTE_PLAIN } from "./ui/controlStyles";
import { KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

export const UNOWNED_ID = "unowned-checks"; // where Home's Action required sends you

// The server's `assign.*` codes in plain words.
export const ASSIGN_PROBLEM: Record<string, string> = {
  "assign.needs_passkey": "Confirm with Windows Hello to save this.",
  "assign.passkey_failed": "Windows Hello did not confirm it. Nothing was saved; try again.",
  "assign.not_allowed": "Only the owner can say which project a check belongs to.",
  "assign.bad_item": "That is not a check this page knows. Reload the page and try again.",
  "assign.unknown_item": "Healthchecks no longer has that check (or it was not read yet). Reload the page.",
  "assign.unknown_project": "That project is not one of yours any more. Reload the page.",
  "assign.not_available": "Choosing a check's project needs the database and the vault on this server.",
  "assign.store_unavailable": "The database did not answer. Try again in a moment.",
};

export function assignSaid(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  if (failure instanceof ApiError && failure.code !== null) {
    return ASSIGN_PROBLEM[failure.code] ?? notDone(failure.code, "That did not work. Try again in a moment.");
  }
  return "That did not work. Try again in a moment.";
}

export function checkCount(count: number): string {
  return count === 1 ? "1 check belongs" : `${String(count)} checks belong`;
}

// What to call a check: its name, else its short name.
export function checkLabel(item: UnownedItem): string {
  return item.name ?? item.slug ?? "A check with no name";
}

// The wizard's words, and the optional tag of the connection's own folded under "Use a different tag".
export function HealthchecksTagChoice({ slug, open, children }: { slug: string | null; open: boolean; children: ReactNode }) {
  const tag = slug ?? "the project's short name";
  return (
    <div className="flex flex-col gap-2">
      <p className="text-[13px] text-body">
        Checks are matched to this project automatically: by the tag <code className="font-mono">{tag}</code>, or by a
        name that starts with the project's name. Nothing to tag by hand; a check that matches no project shows on this
        page to choose for.
      </p>
      <details open={open} className="text-[13px]">
        <summary className="cursor-pointer text-muted">Use a different tag</summary>
        <div className="mt-2">{children}</div>
      </details>
    </div>
  );
}

function ItemLine({
  item,
  connector,
  projects,
  busy,
  canSign,
  onSave,
}: {
  item: UnownedItem;
  connector: string;
  projects: AssignmentsPage["projects"];
  busy: boolean;
  canSign: boolean;
  onSave: (input: AssignInput) => void;
}) {
  const id = useId();
  const [chosen, setChosen] = useState("");
  return (
    <li className="flex flex-wrap items-end gap-3 py-2.5">
      <div className="min-w-[14rem] flex-1">
        <b className="block font-medium text-ink">{checkLabel(item)}</b>
        <small className="block text-[12.5px] text-muted">
          {item.slug !== null && item.name !== null ? `${item.slug} · ` : ""}
          {item.status}
        </small>
      </div>
      <div>
        <label htmlFor={id} className={LABEL}>
          Belongs to
        </label>
        <select
          id={id}
          value={chosen}
          disabled={busy || !canSign}
          onChange={(event) => {
            setChosen(event.target.value);
          }}
          className={FIELD}
        >
          <option value="">Choose a project…</option>
          {projects.map((p) => (
            <option key={p.slug} value={p.slug}>
              {p.name}
            </option>
          ))}
        </select>
      </div>
      <button
        type="button"
        disabled={busy || !canSign || chosen === ""}
        onClick={() => {
          onSave({ connector, key: item.key, project: chosen });
        }}
        className={BUTTON_PRIMARY}
      >
        <ScanFace className="size-4" aria-hidden="true" />
        Save
      </button>
    </li>
  );
}

// "N checks belong to no project yet": shown on Customize, Connectors only while there are some.
export function UnownedChecks({ canSign }: { canSign: boolean }) {
  const [page, setPage] = useState<AssignmentsPage | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api.assignments().then(
      (found) => {
        if (live) setPage(found);
      },
      () => {
        // Nothing shown: Home says whether checks could be read; the connections still work.
      },
    );
    return () => {
      live = false;
    };
  }, []);

  function save(input: AssignInput) {
    setBusy(true);
    setProblem(null);
    setDone(null);
    withPasskeyIfNeeded(
      () => api.assign(input),
      () => api.assignOptions(input),
      (credential) => api.assign(input, credential),
    ).then(
      (next) => {
        const name = page?.projects.find((p) => p.slug === input.project)?.name ?? input.project;
        setPage(next);
        setDone(`Saved: that check now belongs to ${name ?? "no project"}.`);
        setBusy(false);
      },
      (failure: unknown) => {
        setProblem(assignSaid(failure));
        setBusy(false);
      },
    );
  }

  if (page === null || !page.available || (page.count === 0 && done === null)) return null;
  return (
    <section id={UNOWNED_ID} aria-label="Checks that belong to no project">
      <Panel
        title={<KeyTitle icon={CircleHelp}>{`${checkCount(page.count)} to no project yet`}</KeyTitle>}
        bodyClassName="flex flex-col gap-3 p-4"
      >
        <p className="max-w-[70ch] text-[13px] text-body">
          These checks carry no project's tag and their names match no project (or match two), so no project shows
          them. Choose where each belongs; Windows Hello confirms it. Checks you make yourself are matched with no tag
          when their name starts with the project's short name (such as <code className="font-mono">myproduct-backup</code>).
        </p>
        {!canSign && <p className="text-[13px] text-muted">Set up your passkey first (Access tab) to choose.</p>}
        {problem !== null && (
          <p role="alert" className={`flex items-start gap-2 ${NOTE_ALERT}`}>
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
            {problem}
          </p>
        )}
        {done !== null && (
          <p role="status" className={NOTE_PLAIN}>
            {done}
          </p>
        )}
        {page.groups.map((group) => (
          <div key={group.connector}>
            <h3 className="text-[13px] font-semibold text-ink">{group.display_name}</h3>
            <ul className="divide-y divide-line">
              {group.items.map((item) => (
                <ItemLine
                  key={item.key}
                  item={item}
                  connector={group.connector}
                  projects={page.projects}
                  busy={busy}
                  canSign={canSign}
                  onSave={save}
                />
              ))}
            </ul>
          </div>
        ))}
      </Panel>
    </section>
  );
}
