// Customize -> Customer names (white label G24): the customer-name check, set up by a customer alone.
// Agents' findings and email reply drafts are checked for the customers' names; the names are turned into
// codes at once and never kept. The panel shows, never a name: whether the check is on, and per project how
// many codes it holds, which services fed it last and what each said, and when. An admin turns it on (the key
// is made on this computer, used at once with no restart), reads a project's Paddle and Stripe again, or adds
// names typed one per line (the text goes to the server once and is cleared from the page).
import { CircleCheck, Fingerprint, Plus, RefreshCw, ShieldAlert, ShieldCheck, TriangleAlert } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { ApiError, api, type NameCheck, type NameProject } from "../api";
import { ago } from "../format";
import { BADGE, BUTTON, BUTTON_GHOST, BUTTON_PRIMARY, FIELD, LABEL, NOTE_ALERT, NOTE_PLAIN, NOTE_WARN } from "./ui/controlStyles";
import { Panel } from "./ui/Panel";
import { StateTag } from "./ui/StateTag";

// Where the drafts page sends people to set the check up.
export const NAME_CHECK_ANCHOR = "customer-names";

const PROBLEM: Record<string, string> = {
  "name_check.not_allowed": "Only admins and owners can change the customer-name check.",
  "name_check.off": "Turn the name check on first.",
  "name_check.key_unusable":
    "A name key file is already on this computer but could not be read. Ask whoever set it up, or move it away and try again.",
  "name_check.no_names": "Type at least one name, one per line.",
  "name_check.too_many": "That is too many names at once (5,000 lines at most). Add them in smaller batches.",
  "name_check.bad_names": "The names could not be sent. Please try again.",
  "name_check.read_only": "The name check needs the laptop database. Start the dashboard with --switches.",
  "name_check.store_unavailable": "The laptop database did not answer. Try again in a moment.",
};

function explain(failure: unknown): string {
  const known = failure instanceof ApiError && failure.code !== null ? PROBLEM[failure.code] : undefined;
  return known ?? "That did not work. Please try again.";
}

function codes(n: number): string {
  return n === 1 ? "1 code" : `${n.toLocaleString("en")} codes`;
}

interface ProjectProps {
  project: NameProject;
  busy: boolean;
  onRefresh: () => void;
  onAdd: (names: string) => Promise<boolean>;
}

function ProjectRow({ project, busy, onRefresh, onAdd }: ProjectProps) {
  const [typing, setTyping] = useState(false);
  const [text, setText] = useState("");
  const fieldId = useId();
  return (
    <li className="flex flex-col gap-1.5 px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[13.5px] font-medium text-ink">{project.name}</span>
        <span className="font-mono text-[12px] text-muted">{project.slug}</span>
        <span className={`${BADGE} ml-auto`}>{codes(project.prints)}</span>
      </div>
      <p className="text-[13px] text-body">
        {project.refreshed_at === null
          ? "Not read from your services yet."
          : `Read from your services ${ago(project.refreshed_at)}.`}
      </p>
      {project.refreshed_at !== null && project.sources.length === 0 && (
        <p className="text-[12.5px] text-muted">
          No Paddle or Stripe is connected to this project. Connect one under Connectors, or add names by hand.
        </p>
      )}
      {project.sources.map((source) =>
        source.ok ? (
          <p key={source.source} className="inline-flex items-start gap-1.5 text-[12.5px] text-body">
            <CircleCheck className="mt-0.5 size-3.5 shrink-0 text-ok" aria-hidden="true" />
            {source.label}: {source.said}
          </p>
        ) : (
          <p key={source.source} className="inline-flex items-start gap-1.5 text-[12.5px] text-body">
            <TriangleAlert className="mt-0.5 size-3.5 shrink-0 text-warn" aria-hidden="true" />
            {source.label} could not be read. {source.said}
          </p>
        ),
      )}
      <p className="text-[12.5px] text-muted">
        Names of email senders are added as each email arrives
        {project.email_at === null ? "." : `; the last new ones ${ago(project.email_at)}.`}
        {project.typed_at !== null && ` Names were last added by hand ${ago(project.typed_at)}.`}
      </p>
      <div className="mt-1 flex flex-wrap items-center gap-2">
        <button type="button" className={BUTTON_GHOST} disabled={busy} onClick={onRefresh}>
          <RefreshCw className="size-3.5" aria-hidden="true" />
          Refresh now
        </button>
        {!typing && (
          <button
            type="button"
            className={BUTTON_GHOST}
            disabled={busy}
            onClick={() => {
              setTyping(true);
            }}
          >
            <Plus className="size-3.5" aria-hidden="true" />
            Add names by hand
          </button>
        )}
      </div>
      {typing && (
        <div className={`${NOTE_PLAIN} mt-1 flex flex-col gap-2`}>
          <label htmlFor={fieldId} className={LABEL}>
            Customer names for {project.name}, one per line
          </label>
          <textarea
            id={fieldId}
            className={`${FIELD} min-h-28`}
            value={text}
            autoComplete="off"
            spellCheck={false}
            onChange={(event) => {
              setText(event.target.value);
            }}
          />
          <p className="text-[12.5px] text-muted">
            Each name is turned into a code as soon as you press Add. The names themselves are not kept anywhere.
          </p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={BUTTON_PRIMARY}
              disabled={busy || text.trim() === ""}
              onClick={() => {
                void onAdd(text).then((added) => {
                  if (added) {
                    setText("");
                    setTyping(false);
                  }
                });
              }}
            >
              Add
            </button>
            <button
              type="button"
              className={BUTTON}
              onClick={() => {
                setText("");
                setTyping(false);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </li>
  );
}

export function NameCheckPanel({ focus = false }: { focus?: boolean }) {
  const [found, setFound] = useState<NameCheck | null | "failed">(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const here = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let live = true;
    api.nameCheck().then(
      (answer) => {
        if (live) setFound(answer);
      },
      () => {
        if (live) setFound("failed");
      },
    );
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    const node = here.current;
    // Some browsers' test doubles have no scrollIntoView: then it simply stays where it is.
    if (focus && node !== null && "scrollIntoView" in node) node.scrollIntoView({ block: "start" });
  }, [focus]);

  async function change(call: () => Promise<NameCheck>, said: string | null = null): Promise<boolean> {
    setBusy(true);
    setProblem(null);
    setDone(null);
    try {
      setFound(await call());
      setDone(said);
      return true;
    } catch (failure) {
      setProblem(explain(failure));
      return false;
    } finally {
      setBusy(false);
    }
  }

  const page = typeof found === "object" && found !== null ? found : null;
  return (
    <div id={NAME_CHECK_ANCHOR} ref={here}>
      <Panel
        title={
          <span className="inline-flex items-center gap-2">
            <Fingerprint className="size-4 text-muted" aria-hidden="true" />
            Customer names
          </span>
        }
        actions={
          page !== null && page.switches ? (
            <span className="ml-auto">
              {page.on ? (
                <StateTag tone="ok" icon={ShieldCheck}>
                  Name check on
                </StateTag>
              ) : (
                <StateTag tone="warn" icon={ShieldAlert}>
                  Name check off
                </StateTag>
              )}
            </span>
          ) : undefined
        }
        bodyClassName=""
      >
        {page !== null && <p className="px-4 pt-3 text-[13px] text-body">{page.explains}</p>}
        {problem !== null && (
          <p className={`${NOTE_ALERT} mx-4 mt-3`} role="alert">
            {problem}
          </p>
        )}
        {done !== null && (
          <p className="mx-4 mt-3 text-[13px] text-body" role="status">
            {done}
          </p>
        )}
        {found === null ? (
          <p className="px-4 py-3 text-[13px] text-muted">Loading the customer-name check…</p>
        ) : found === "failed" ? (
          <p className="px-4 py-3 text-[13px] text-muted">
            The customer-name check could not be loaded. Reload the page to try again.
          </p>
        ) : !found.switches ? (
          <p className="px-4 py-3 text-[13px] text-muted">
            The customer-name check is kept in the laptop database: start the dashboard with --switches to set it up.
          </p>
        ) : !found.on ? (
          <div className="flex flex-col gap-3 px-4 py-3">
            <p className={NOTE_WARN}>
              The check is not set up, so every email reply draft is held and agents' findings are not checked for
              your customers' names.
            </p>
            <div>
              <button
                type="button"
                className={BUTTON_PRIMARY}
                disabled={busy}
                onClick={() => {
                  void change(() => api.turnOnNameCheck(), "The name check is on.");
                }}
              >
                <ShieldCheck className="size-4" aria-hidden="true" />
                Turn on the name check
              </button>
            </div>
            <p className="text-[12.5px] text-muted">
              This makes a name key on this computer (it never leaves it) and reads your customers' names from each
              project's connected Paddle and Stripe. Admins and owners only.
            </p>
          </div>
        ) : found.projects.length === 0 ? (
          <p className="px-4 py-3 text-[13px] text-muted">No projects yet: add one to check its customers' names.</p>
        ) : (
          <ul className="mt-2 divide-y divide-line border-t border-line">
            {found.projects.map((project) => (
              <ProjectRow
                key={project.slug}
                project={project}
                busy={busy}
                onRefresh={() => {
                  void change(() => api.refreshNames(project.slug), `${project.name} was read again.`);
                }}
                onAdd={async (names) => {
                  let said = "";
                  const ok = await change(async () => {
                    const typed = await api.addNames(project.slug, names);
                    said = `${typed.names.toLocaleString("en")} names added: ${codes(typed.new)} new.`;
                    return typed.page;
                  });
                  if (ok) setDone(said);
                  return ok;
                }}
              />
            ))}
          </ul>
        )}
      </Panel>
    </div>
  );
}
