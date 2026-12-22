// Customize -> Customer names (white label G24): the customer-name check, set up by a customer alone.
// Agents' findings and email reply drafts are checked for the customers' names; the names are turned into
// codes at once and never kept. The panel shows, never a name: whether the check is on, and per project how
// many codes it holds, which services fed it last and what each said, and when. An admin turns it on (the key
// is made on this computer, used at once with no restart), reads a project's Paddle and Stripe again, or adds
// names typed one per line (the text goes to the server once and is cleared from the page).
// While the list holds no names, every email reply is held (Chairman, 8 Dec 2026): the panel says so plainly, and
// the owner alone may confirm "we have no customer names" with their own passkey; an admin can take it back.
// Names that are not customers (a company that emailed, one of your own team) the owner takes off every project's
// list with their own passkey (15 Dec 2026): typed one per line, or the names automated and team mail gave. The
// answer is a count only.
import {
  CircleCheck,
  Eraser,
  Fingerprint,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { ApiError, api, type NameCheck, type NameProject } from "../api";
import { ago } from "../format";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, confirmNoNamesWithPasskey, removeNamesWithPasskey } from "../passkey";
import { BADGE, BUTTON, BUTTON_GHOST, BUTTON_PRIMARY, FIELD, LABEL, NOTE_ALERT, NOTE_PLAIN, NOTE_WARN } from "./ui/controlStyles";
import { Panel } from "./ui/Panel";
import { StateTag } from "./ui/StateTag";

// Where the drafts page sends people to set the check up.
export const NAME_CHECK_ANCHOR = "customer-names";

const PROBLEM: Record<string, string> = {
  "name_check.not_allowed": "Only admins and owners can change the customer-name check.",
  "name_check.off": "Turn the name check on first.",
  "name_check.key_unusable":
    "A name key file is already on the machine the dashboard runs on but could not be read. Ask whoever set it up, or move it away and try again.",
  "name_check.no_names": "Type at least one name, one per line.",
  "name_check.too_many": "That is too many names at once (5,000 lines at most). Add them in smaller batches.",
  "name_check.bad_names": "The names could not be sent. Please try again.",
  "name_check.read_only": "The name check needs the database. Start the dashboard with --switches.",
  "name_check.store_unavailable": "The database did not answer. Try again in a moment.",
  "name_check.has_names": "The list already holds names, so there is nothing to confirm: replies are checked against them.",
  "name_check.passkey_failed": "Windows Hello did not confirm it, so nothing changed.",
  "name_check.no_vault": "There is no passkey here to confirm with. Set up your passkey first.",
};

// Saying there are no customer names is the owner's alone (with their own passkey).
const CONFIRM_PROBLEM: Record<string, string> = {
  "name_check.not_allowed": "Only the owner can confirm that there are no customer names, with their own passkey.",
  "passkey.no_passkey": "There is no passkey here to confirm with. Set up your passkey first.",
};

// Taking names off is the owner's alone (with their own passkey).
const REMOVE_PROBLEM: Record<string, string> = {
  "name_check.not_allowed": "Only the owner can take names off the list, with their own passkey.",
  "passkey.no_passkey": "There is no passkey here to confirm with. Set up your passkey first.",
};

function explain(failure: unknown, extra: Record<string, string> = {}): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  const known = code !== null ? (extra[code] ?? PROBLEM[code]) : undefined;
  return known ?? notDone(code);
}

function day(iso: string): string {
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
}

interface EmptyListProps {
  page: NameCheck;
  busy: boolean;
  onConfirm: () => void;
  onWithdraw: () => void;
}

// While the list is empty: replies are held, or the owner confirmed there are no customer names (and when).
function EmptyList({ page, busy, onConfirm, onWithdraw }: EmptyListProps) {
  if (page.replies_held) {
    return (
      <div className="mx-4 mt-3 flex flex-col gap-2">
        <p className={NOTE_WARN}>
          <strong>Empty list: email replies are held.</strong> No customer names are in the list yet, so the check
          could not catch another customer's name in a reply. Every email reply draft is held and nothing is sent
          until names are added (from Paddle, Stripe, email senders or typed below), or the owner confirms you have
          no customer names.
        </p>
        <div>
          <button type="button" className={BUTTON} disabled={busy} onClick={onConfirm}>
            <Fingerprint className="size-4" aria-hidden="true" />
            Confirm we have no customer names
          </button>
        </div>
        <p className="text-[12.5px] text-muted">
          The owner only, with their own passkey. Once any name is added, the list is used again.
        </p>
      </div>
    );
  }
  if (page.no_names_at === null) return null;
  return (
    <div className="mx-4 mt-3 flex flex-col gap-2">
      <p className={NOTE_PLAIN}>
        Owner confirmed no customer names on {day(page.no_names_at)}. Email replies are not held for the empty list;
        they are still checked for secrets and customer details, and once any name is added the list is used.
      </p>
      <div>
        <button type="button" className={BUTTON_GHOST} disabled={busy} onClick={onWithdraw}>
          Take it back and hold replies again
        </button>
      </div>
    </div>
  );
}

function codes(n: number): string {
  return n === 1 ? "1 code" : `${n.toLocaleString("en")} codes`;
}

interface NotCustomersProps {
  busy: boolean;
  onRemove: (names: string | null) => Promise<boolean>;
}

// Names that are not customers: taken off every project's list, so text naming them is no longer stopped.
function NotCustomers({ busy, onRemove }: NotCustomersProps) {
  const [text, setText] = useState("");
  const fieldId = useId();
  return (
    <div className="flex flex-col gap-2 border-t border-line px-4 py-3">
      <label htmlFor={fieldId} className={LABEL}>
        Names that are not customers
      </label>
      <p className="text-[12.5px] text-muted">
        This list stops customer names reaching cloud models. If a company or one of your own team got on it by
        mistake, type them here, one per line, to take them off every project.
      </p>
      <textarea
        id={fieldId}
        className={`${FIELD} min-h-20`}
        value={text}
        autoComplete="off"
        spellCheck={false}
        onChange={(event) => {
          setText(event.target.value);
        }}
      />
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className={BUTTON}
          disabled={busy || text.trim() === ""}
          onClick={() => {
            void onRemove(text).then((removed) => {
              if (removed) setText("");
            });
          }}
        >
          <Eraser className="size-3.5" aria-hidden="true" />
          Remove
        </button>
        <button
          type="button"
          className={BUTTON_GHOST}
          disabled={busy}
          onClick={() => {
            void onRemove(null);
          }}
        >
          Remove automated and team senders
        </button>
      </div>
      <p className="text-[12.5px] text-muted">The owner only, with their own passkey. The names are not kept.</p>
    </div>
  );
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

  async function change(
    call: () => Promise<NameCheck>,
    said: string | null = null,
    problems: Record<string, string> = {},
  ): Promise<boolean> {
    setBusy(true);
    setProblem(null);
    setDone(null);
    try {
      setFound(await call());
      setDone(said);
      return true;
    } catch (failure) {
      setProblem(explain(failure, problems));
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
        {page !== null && page.switches && page.on && (
          <EmptyList
            page={page}
            busy={busy}
            onConfirm={() => {
              void change(confirmNoNamesWithPasskey, "Confirmed: you have no customer names.", CONFIRM_PROBLEM);
            }}
            onWithdraw={() => {
              void change(() => api.withdrawNoNames(), "Taken back: email replies are held while the list is empty.");
            }}
          />
        )}
        {found === null ? (
          <p className="px-4 py-3 text-[13px] text-muted">Loading the customer-name check…</p>
        ) : found === "failed" ? (
          <p className="px-4 py-3 text-[13px] text-muted">
            The customer-name check could not be loaded. Reload the page to try again.
          </p>
        ) : !found.switches ? (
          <p className="px-4 py-3 text-[13px] text-muted">
            The customer-name check is kept in the database: start the dashboard with --switches to set it up.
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
              This makes a name key on the machine the dashboard runs on (it never leaves it) and reads your customers' names from each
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
        {page !== null && page.switches && page.on && (
          <NotCustomers
            busy={busy}
            onRemove={async (names) => {
              let said = "";
              const ok = await change(
                async () => {
                  const removed = await removeNamesWithPasskey(names);
                  said = `Removed ${removed.removed.toLocaleString("en")}.`;
                  return removed.page;
                },
                null,
                REMOVE_PROBLEM,
              );
              if (ok) setDone(said);
              return ok;
            }}
          />
        )}
      </Panel>
    </div>
  );
}
