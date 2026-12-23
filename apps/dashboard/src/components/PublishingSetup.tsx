import { ExternalLink, FileUp, Fingerprint, ShieldAlert, ShieldCheck, ShieldQuestion, SquareX, Unplug } from "lucide-react";
import { type ReactNode, useEffect, useId, useState } from "react";

import { type PublisherInput, type PublishingPage, api } from "../api";
import { withPasskeyIfNeeded } from "../passkey";
import { SET_UP_PLACE, protectionWords, publicWords, publishSaid } from "./publishWords";
import { BUTTON, BUTTON_DANGER, BUTTON_PRIMARY, FIELD, FIELD_MONO, LABEL, NOTE_ALERT, NOTE_PLAIN, NOTE_WARN } from "./ui/controlStyles";
import { CardGrid, DetailPage, SlickCard } from "./ui/SlickCard";
import { StateTag } from "./ui/StateTag";

// "GitHub publishing" on a project's connections (ADR-SEC-024): a second key, beside the read-only GitHub connection,
// that can open a pull request with one new Markdown file. The owner connects it and chooses the folder with their
// passkey; an owner or admin disconnects it in one click. The key lives only in its own box until it is sent.

const REPO = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9_.-]{1,100}$/;
const FOLDER = /^\/?[A-Za-z0-9_][A-Za-z0-9._-]*(\/[A-Za-z0-9_][A-Za-z0-9._-]*)*\/?$/;
const KEY = /^github_pat_[A-Za-z0-9_]{60,255}$/;
const TOKEN_PAGE = "https://github.com/settings/personal-access-tokens/new";

const STEPS = [
  "On GitHub, open Settings, Developer settings, Personal access tokens, Fine-grained tokens, and choose Generate new token.",
  "Name it Agent Zaaheen publishing and set an end date. If a company owns the repository, choose it as the resource owner.",
  "Under Repository access choose Only select repositories, and pick this one repository.",
  "Under Repository permissions give Contents: Read and write, and Pull requests: Read and write. Metadata: Read-only is added by itself. Give nothing else, and never Workflows.",
  "Generate the token, copy it (it starts github_pat_) and paste it below. Do not reuse the read-only key.",
];

// Why the typed set-up can't be right, or null (the server checks everything again).
export function setUpProblem(input: PublisherInput): string | null {
  if (input.repo !== "" && !REPO.test(input.repo)) return "Write the repository as owner/name.";
  if (input.folder !== "" && (!FOLDER.test(input.folder) || input.folder.includes(".."))) {
    return "Write a plain folder, for example content/blog. No hidden folder and no '..'.";
  }
  if (/^gh[pousr]_/.test(input.key)) return "That is a classic token, which reaches every repository you can. Make a fine-grained one.";
  if (input.key !== "" && !KEY.test(input.key)) return "A fine-grained token starts github_pat_. Copy the whole token.";
  return null;
}

function Problem({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className={`flex items-start gap-2 ${NOTE_ALERT}`}>
      <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
      {children}
    </p>
  );
}

// The accepted risk, said before the key is pasted: GitHub has no "pull request only" permission.
function RiskNote() {
  return (
    <div className={`flex items-start gap-2 ${NOTE_WARN}`}>
      <ShieldAlert className="mt-0.5 size-4 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
      <div className="flex flex-col gap-1">
        <p className="font-medium">What this key could do</p>
        <p>
          GitHub has no "pull requests only" permission, so this key could also change files or merge. Agent Zaaheen only
          ever makes a new branch, adds one new file and opens a pull request: it never merges, and never changes or
          deletes a file. Protect your default branch on GitHub, so that nothing reaches it without a pull request.
        </p>
      </div>
    </div>
  );
}

// The project's card in its grid. Nothing while it loads, or where publishing is not available.
export function PublishingCard({ slug, name, onOpen }: { slug: string; name: string; onOpen: () => void }) {
  const [page, setPage] = useState<PublishingPage | null>(null);
  useEffect(() => {
    let live = true;
    api.publishing(slug).then(
      (found) => {
        if (live) setPage(found);
      },
      () => {
        // Nothing to show for this project; its other connections stay.
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);
  if (page?.available !== true) return null;
  const connected = page.publisher?.connected === true;
  return (
    <CardGrid label={`Publishing for ${name}`}>
      <SlickCard
        icon={<FileUp className="size-4" strokeWidth={1.8} />}
        title="GitHub publishing"
        status={connected ? "Connected" : "Not set up"}
        tone={connected ? "ok" : "plain"}
        line={
          connected && page.publisher !== null
            ? `Pull requests in ${page.publisher.repo}, folder ${page.publisher.folder}`
            : "Turn an accepted result into a pull request with one new file."
        }
        onOpen={onOpen}
      />
    </CardGrid>
  );
}

interface ViewProps {
  slug: string;
  name: string;
  canSign: boolean;
  onBack: () => void;
}

// The set-up's own page, in place of the grid.
export function PublishingView({ slug, name, canSign, onBack }: ViewProps) {
  const [page, setPage] = useState<PublishingPage | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [replacing, setReplacing] = useState(false);

  useEffect(() => {
    let live = true;
    api.publishing(slug).then(
      (found) => {
        if (live) setPage(found);
      },
      (failure: unknown) => {
        if (live) setProblem(publishSaid(failure));
      },
    );
    return () => {
      live = false;
    };
  }, [slug]);

  async function change(ask: () => Promise<PublishingPage>, done: string): Promise<boolean> {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      setPage(await ask());
      setNote(done);
      return true;
    } catch (failure) {
      setProblem(publishSaid(failure));
      return false;
    } finally {
      setBusy(false);
    }
  }

  const publisher = page?.publisher ?? null;
  const connected = publisher?.connected === true;

  return (
    <DetailPage
      back="All project connections"
      onBack={onBack}
      icon={<FileUp className="size-4" strokeWidth={1.8} />}
      title="GitHub publishing"
      subtitle={`${name} · one new file in one pull request, after your passkey`}
    >
      {problem !== null && <Problem>{problem}</Problem>}
      {note !== null && (
        <p role="status" className={NOTE_PLAIN}>
          {note}
        </p>
      )}
      {page === null && problem === null && <p className="text-[13px] text-muted">Loading…</p>}
      {page?.available === false && (
        <p className="text-[13px] text-muted">Publishing needs the database. Start the dashboard with --switches.</p>
      )}
      {page?.available === true && connected && (
        <section
          aria-label="How it stands"
          className="flex flex-col gap-3 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel"
        >
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[13px]">
            <dt className="text-muted">Repository</dt>
            <dd className="wrap-anywhere text-ink">
              {publisher.repo} ({publicWords(publisher.public)})
            </dd>
            <dt className="text-muted">Folder</dt>
            <dd className="wrap-anywhere text-ink">{publisher.folder}</dd>
            <dt className="text-muted">Key ends</dt>
            <dd className="text-ink">
              {publisher.key_ends === null ? "Not known" : new Date(publisher.key_ends).toLocaleDateString()}
            </dd>
          </dl>
          <ProtectionNote publisher={publisher} />
          <FolderForm
            key={publisher.folder}
            folder={publisher.folder}
            may={page.may_connect && canSign}
            busy={busy}
            onSave={(folder) =>
              void change(
                () =>
                  withPasskeyIfNeeded(
                    () => api.setPublisherFolder(slug, folder),
                    () => api.publisherFolderOptions(slug, folder),
                    (credential) => api.setPublisherFolder(slug, folder, credential),
                  ),
                "The folder was changed.",
              )
            }
          />
          <div className="flex flex-wrap gap-2">
            {page.may_connect && !replacing && (
              <button
                type="button"
                className={BUTTON}
                disabled={busy || !canSign}
                onClick={() => {
                  setReplacing(true);
                }}
              >
                Use another key or repository
              </button>
            )}
            <button
              type="button"
              className={BUTTON_DANGER}
              disabled={busy || !page.may_disconnect}
              onClick={() =>
                void change(() => api.disconnectPublisher(slug), "Disconnected. The key was deleted here; delete it on GitHub too.")
              }
            >
              <Unplug className="size-4" strokeWidth={1.8} aria-hidden="true" />
              Disconnect and delete the key
            </button>
          </div>
        </section>
      )}
      {page !== null && page.available && (!connected || replacing) && (
        <>
          {page.may_connect ? (
            <ConnectForm
              repo={publisher?.repo ?? ""}
              folder={publisher?.folder ?? ""}
              canSign={canSign}
              busy={busy}
              onConnect={async (input) => {
                const done = await change(
                  () =>
                    withPasskeyIfNeeded(
                      () => api.connectPublisher(slug, input),
                      () => api.connectPublisherOptions(slug, input),
                      (credential) => api.connectPublisher(slug, input, credential),
                    ),
                  "Connected. An accepted result on the Proposals tab now shows Publish.",
                );
                if (done) setReplacing(false);
              }}
            />
          ) : (
            <p className={NOTE_PLAIN}>GitHub publishing is not set up for {name}. Only the owner can set it up.</p>
          )}
        </>
      )}
    </DetailPage>
  );
}

function ProtectionNote({ publisher }: { publisher: NonNullable<PublishingPage["publisher"]> }) {
  const { words, ok } = protectionWords(publisher.protection, publisher.base);
  const Icon = ok ? ShieldCheck : publisher.protection === "none" ? ShieldAlert : ShieldQuestion;
  const label = ok ? "Branch protected" : publisher.protection === "none" ? "Branch not protected" : "Could not check the branch";
  return (
    <div className="flex flex-col items-start gap-1.5">
      <StateTag tone={ok ? "ok" : publisher.protection === "none" ? "alert" : "warn"} icon={Icon}>
        {label}
      </StateTag>
      <p className="text-[13px] text-body">
        {words} <span className="text-muted">(Looked {new Date(publisher.checked_at).toLocaleString()}.)</span>
      </p>
    </div>
  );
}

function FolderForm({ folder, may, busy, onSave }: { folder: string; may: boolean; busy: boolean; onSave: (folder: string) => void }) {
  const id = useId();
  const [typed, setTyped] = useState(folder);
  const wrong = setUpProblem({ repo: "", folder: typed.trim(), key: "" });
  if (!may) return null;
  return (
    <form
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (wrong === null && typed.trim() !== "" && typed.trim() !== folder) onSave(typed.trim());
      }}
    >
      <label htmlFor={id} className={LABEL}>
        Folder for new files
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-[1_1_14rem]">
          <input
            id={id}
            className={FIELD_MONO}
            value={typed}
            maxLength={100}
            aria-invalid={wrong !== null}
            aria-describedby={wrong === null ? undefined : `${id}-wrong`}
            onChange={(event) => {
              setTyped(event.target.value);
            }}
          />
        </span>
        <button
          type="submit"
          className={BUTTON}
          disabled={busy || wrong !== null || typed.trim() === "" || typed.trim() === folder}
        >
          <Fingerprint className="size-4" aria-hidden="true" />
          Change the folder
        </button>
      </div>
      {wrong !== null && (
        <p id={`${id}-wrong`} className="mt-1 text-xs text-alert">
          {wrong}
        </p>
      )}
    </form>
  );
}

interface FormProps {
  repo: string;
  folder: string;
  canSign: boolean;
  busy: boolean;
  onConnect: (input: PublisherInput) => Promise<void>;
}

// The guided steps, the risk, then the three things to give. The key's box empties as soon as it is sent.
function ConnectForm({ repo: firstRepo, folder: firstFolder, canSign, busy, onConnect }: FormProps) {
  const ids = useId();
  const [repo, setRepo] = useState(firstRepo);
  const [folder, setFolder] = useState(firstFolder);
  const [key, setKey] = useState("");
  const input = { repo: repo.trim(), folder: folder.trim(), key: key.trim() };
  const wrong = setUpProblem(input);
  const ready = canSign && !busy && wrong === null && input.repo !== "" && input.folder !== "" && input.key !== "";
  return (
    <section
      aria-labelledby={`${ids}-title`}
      className="flex flex-col gap-3.5 rounded-lg border border-line bg-panel px-4 py-3.5 shadow-panel"
    >
      <h3 id={`${ids}-title`} className="text-[14px] font-semibold text-ink">
        Make a key for this one repository
      </h3>
      <ol className="flex list-decimal flex-col gap-1.5 pl-5 text-[13px] text-body">
        {STEPS.map((step) => (
          <li key={step}>{step}</li>
        ))}
      </ol>
      <div>
        <a href={TOKEN_PAGE} target="_blank" rel="noopener noreferrer" className={BUTTON}>
          <ExternalLink className="size-4" aria-hidden="true" />
          Open GitHub
          <span className="sr-only"> (opens in a new tab)</span>
        </a>
      </div>
      <RiskNote />
      <form
        noValidate
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (!ready) return;
          setKey(""); // never kept on the page once it is sent
          void onConnect(input);
        }}
      >
        <div>
          <label htmlFor={`${ids}-repo`} className={LABEL}>
            Repository (owner/name)
          </label>
          <input
            id={`${ids}-repo`}
            className={FIELD_MONO}
            value={repo}
            placeholder="my-company/website"
            autoComplete="off"
            onChange={(event) => {
              setRepo(event.target.value);
            }}
          />
        </div>
        <div>
          <label htmlFor={`${ids}-folder`} className={LABEL}>
            Folder for new files
          </label>
          <input
            id={`${ids}-folder`}
            className={FIELD_MONO}
            value={folder}
            placeholder="content/blog"
            autoComplete="off"
            onChange={(event) => {
              setFolder(event.target.value);
            }}
          />
        </div>
        <div>
          <label htmlFor={`${ids}-key`} className={LABEL}>
            GitHub fine-grained token (kept sealed, never shown again)
          </label>
          <input
            id={`${ids}-key`}
            type="password"
            className={FIELD}
            value={key}
            autoComplete="off"
            spellCheck={false}
            onChange={(event) => {
              setKey(event.target.value);
            }}
          />
        </div>
        {wrong !== null && <p className="text-xs text-alert">{wrong}</p>}
        <p className="text-xs text-muted">
          Before it is saved, the key is tested with requests that change nothing: it must be able to write files and open
          pull requests here, and nothing else we can test. GitHub gives no harmless way to test for the Workflows
          permission, so check that yourself.
        </p>
        <div>
          <button type="submit" className={BUTTON_PRIMARY} disabled={!ready}>
            <Fingerprint className="size-4" aria-hidden="true" />
            Connect with your passkey
          </button>
        </div>
      </form>
    </section>
  );
}

// Where the set-up is, for a result that could be published if it were set up.
export function SetUpPointer() {
  return <p className="text-xs text-muted">To publish this as a GitHub pull request, set it up under {SET_UP_PLACE}.</p>;
}
