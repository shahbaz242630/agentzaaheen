import { ExternalLink, FileUp, Fingerprint, GitPullRequest, RefreshCw, SquareX, TriangleAlert } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import { type ChainResult, type Publication, type PublishFile, type PublishingPage, api } from "../api";
import { ago } from "../format";
import { PublishUnknown, closePublicationWithPasskey, publishWithPasskey } from "../passkey";
import { SetUpPointer } from "./PublishingSetup";
import { protectionWords, publicWords, publishSaid } from "./publishWords";
import { BTN, BTN_PRIMARY } from "./ui/AgentsKit";

// Publishing one accepted result (ADR-SEC-024): Publish shows exactly the file, where it goes and every link in it;
// an owner or admin signs exactly that with their passkey; then one pull request opens on GitHub, which a person
// merges there. The text is a model's words: shown as plain text only, and its links are never clickable here.

const STATE: Record<Publication["state"], { label: string; tone: string }> = {
  approved: { label: "Publishing", tone: "border-line-strong bg-well text-body" },
  sending: { label: "Publishing", tone: "border-line-strong bg-well text-body" },
  opened: { label: "Pull request opened", tone: "border-ok-line bg-ok-soft text-ink" },
  failed: { label: "Not published", tone: "border-alert-line bg-alert-soft text-ink" },
  maybe: { label: "Checking on GitHub", tone: "border-warn-line bg-warn-soft text-ink" },
};

interface Props {
  slug: string;
  result: ChainResult;
  page: PublishingPage;
  onPage: (page: PublishingPage) => void;
}

export function PublishResult({ slug, result, page, onPage }: Props) {
  const [file, setFile] = useState<PublishFile | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The answer to a signed publish was lost: until a later look says otherwise, it may have been published.
  // Holds the newest publication known before it (or "none"), so an older failed one never answers for it.
  const [unsure, setUnsure] = useState<string | null>(null);
  // After a look that found nothing: Publish is offered again, and so is another look.
  const [looked, setLooked] = useState(false);
  // A pull request that was opened though its publication had already ended here: told with its link.
  const [late, setLate] = useState<string | null>(null);
  const publication = page.publications.find((p) => p.review_id === result.id) ?? null; // newest first
  const again = publication === null || publication.state === "failed";
  const connected = page.publisher?.connected === true;
  const waitingForNews = unsure !== null && (publication?.id ?? "none") === unsure;

  async function step(work: () => Promise<void>) {
    setBusy(true);
    setProblem(null);
    setNote(null);
    try {
      await work();
    } catch (failure) {
      if (failure instanceof PublishUnknown) await lost();
      else setProblem(publishSaid(failure));
    } finally {
      setBusy(false);
    }
  }

  // Never "try again" here: say that it is not known, and show what the server has written down.
  async function lost() {
    setFile(null);
    setUnsure(publication?.id ?? "none");
    setProblem(
      "No answer came back, so we do not know yet whether this was published. Do not publish it again: look here first.",
    );
    try {
      onPage(await api.publishing(slug));
    } catch {
      // Look again, below, reads it once the server answers.
    }
  }

  const lookAgain = () =>
    step(async () => {
      const known = unsure ?? publication?.id ?? "none"; // a second look finds what the first one did
      const now = await api.publishing(slug);
      onPage(now);
      setUnsure(null);
      if ((now.publications.find((p) => p.review_id === result.id)?.id ?? "none") === known) {
        setNote("Nothing is written down yet: no new publication of this result was found. You can publish it, or look again.");
        setLooked(true);
      }
    });

  const close = (one: Publication) =>
    step(async () => {
      const done = await closePublicationWithPasskey(slug, one.id);
      if ("refused" in done) {
        setProblem(done.refused);
        return;
      }
      onPage(done.publishing);
      if (done.publishing.publications.find((p) => p.id === one.id)?.code !== done.code) setNote(done.says);
    });

  const preview = () =>
    step(async () => {
      const found = await api.publishPreview(slug, result.id);
      setFile(found.file);
      if (found.file === null) setProblem(found.says ?? "It cannot be published right now.");
    });

  const publish = (shown: PublishFile) =>
    step(async () => {
      const done = await publishWithPasskey(slug, result.id, shown.digest);
      if ("refused" in done) {
        setFile(null);
        setProblem(done.refused);
        return;
      }
      setFile(null);
      setLooked(false);
      onPage(done.publishing);
      if (done.code === "publish.opened_late") setLate(done.pull_url);
      // A publication that began says how it ended in its own row; one refused before that says why here.
      if (done.publishing.publications.find((p) => p.review_id === result.id)?.code !== done.code) setProblem(done.says);
    });

  if (publication === null && !page.may_publish) return null;
  return (
    <section
      aria-label={`Publishing: ${result.chain_name}`}
      className="flex flex-col gap-2 rounded-md border border-line px-3 py-2.5"
    >
      {publication !== null && (
        <Status
          publication={publication}
          busy={busy}
          onCheck={
            page.may_publish
              ? () =>
                  void step(async () => {
                    const looked = await api.checkPublications(slug);
                    onPage(looked.publishing);
                    setNote(looked.says);
                  })
              : undefined
          }
          onClose={page.may_publish && publication.may_close ? () => void close(publication) : undefined}
        />
      )}
      {problem !== null && (
        <p role="alert" className="flex gap-2 rounded-md border border-alert-line bg-alert-soft px-3 py-2 text-[13px] text-ink">
          <SquareX className="mt-0.5 size-4 shrink-0 text-alert" strokeWidth={1.8} aria-hidden="true" />
          {problem}
        </p>
      )}
      {note !== null && (
        <p role="status" className="rounded-md border border-line bg-raised px-3 py-2 text-[13px] text-ink">
          {note}
        </p>
      )}
      {late !== null && (
        <a href={late} target="_blank" rel="noopener noreferrer" className={BTN}>
          <GitPullRequest className="size-4" strokeWidth={1.8} aria-hidden="true" />
          Look at that pull request
          <span className="sr-only"> (opens in a new tab)</span>
        </a>
      )}
      {(waitingForNews || looked) && (
        <div>
          <button type="button" className={BTN} disabled={busy} onClick={() => void lookAgain()}>
            <RefreshCw className="size-4" strokeWidth={1.8} aria-hidden="true" />
            Look again
          </button>
        </div>
      )}
      {page.may_publish && again && !waitingForNews && (
        <>
          {result.tainted ? (
            <p className="text-xs text-muted">This result may hold customer data, so it can never be published.</p>
          ) : !connected ? (
            <SetUpPointer />
          ) : file === null ? (
            <div>
              <button
                type="button"
                className={BTN}
                disabled={busy}
                aria-label={`Publish: ${result.chain_name}`}
                onClick={() => void preview()}
              >
                <FileUp className="size-4" strokeWidth={1.8} aria-hidden="true" />
                {busy ? "Preparing…" : "Publish"}
              </button>
            </div>
          ) : (
            <FileCard
              file={file}
              busy={busy}
              onPublish={() => void publish(file)}
              onCancel={() => {
                setFile(null);
              }}
            />
          )}
        </>
      )}
    </section>
  );
}

interface StatusProps {
  publication: Publication;
  busy: boolean;
  onCheck: (() => void) | undefined;
  onClose: (() => void) | undefined;
}

function Status({ publication, busy, onCheck, onClose }: StatusProps) {
  const state = STATE[publication.state];
  const open = publication.state !== "opened" && publication.state !== "failed";
  return (
    <div role="status" className="flex flex-col items-start gap-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className={`rounded border px-2 py-px text-xs ${state.tone}`}>{state.label}</span>
        <span className="text-xs text-muted">{ago(publication.finished_at ?? publication.approved_at)}</span>
      </div>
      <p className="text-[13px] text-body">{publication.says}</p>
      <p className="text-xs wrap-anywhere text-muted">
        {publication.path} in {publication.repo}
      </p>
      {publication.pull_url !== null && (
        <a href={publication.pull_url} target="_blank" rel="noopener noreferrer" className={BTN}>
          <GitPullRequest className="size-4" strokeWidth={1.8} aria-hidden="true" />
          Open the pull request
          <ExternalLink className="size-3.5" aria-hidden="true" />
          <span className="sr-only"> (opens in a new tab)</span>
        </a>
      )}
      {open && onCheck !== undefined && (
        <button type="button" className={BTN} disabled={busy} onClick={onCheck}>
          <RefreshCw className="size-4" strokeWidth={1.8} aria-hidden="true" />
          Check on GitHub now
        </button>
      )}
      {open && onClose !== undefined && (
        <div className="flex flex-col items-start gap-1.5 rounded-md border border-warn-line bg-warn-soft px-3 py-2.5 text-[13px] text-ink">
          <p>
            Still not clear, perhaps because the repository was renamed or deleted, or the key can no longer see it. You have to look on GitHub first,
            under pull requests and branches, for this branch:
          </p>
          <code className="text-xs break-all">{publication.branch}</code>
          <p>If there is no pull request from it, you can close this one here. Nothing is sent, and the result can then be published again.</p>
          <button type="button" className={BTN} disabled={busy} onClick={onClose}>
            <Fingerprint className="size-4" aria-hidden="true" />
            I checked GitHub: close this one
          </button>
        </div>
      )}
    </div>
  );
}

function Warning({ children }: { children: string }) {
  return (
    <li className="flex gap-2">
      <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
      {children}
    </li>
  );
}

// Exactly what the passkey signs. Focus moves to its heading when it opens.
function FileCard({ file, busy, onPublish, onCancel }: { file: PublishFile; busy: boolean; onPublish: () => void; onCancel: () => void }) {
  const ids = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);
  const guard = protectionWords(file.protection, file.base);
  return (
    <div className="flex flex-col gap-3">
      <h4 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
        Check exactly what will be published
      </h4>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[13px]">
        <dt className="text-muted">New file</dt>
        <dd className="font-mono text-xs wrap-anywhere text-ink">{file.path}</dd>
        <dt className="text-muted">Repository</dt>
        <dd className="wrap-anywhere text-ink">
          {file.repo} ({publicWords(file.public)})
        </dd>
        <dt className="text-muted">Asks to merge into</dt>
        <dd className="wrap-anywhere text-ink">{file.base}, on GitHub, by a person</dd>
      </dl>
      <ul
        aria-label="Before you approve"
        className="flex flex-col gap-1.5 rounded-md border border-warn-line bg-warn-soft px-3 py-2.5 text-[13px] text-ink"
      >
        {file.outside_text && (
          <Warning>
            This text was made from outside text (web pages or tools), or we do not know that it was not. Someone else's
            words may be in it: read all of it, and every link, before you approve.
          </Warning>
        )}
        {file.public && <Warning>The repository is public: anyone can read this as soon as the pull request opens.</Warning>}
        <Warning>Opening a pull request may start the website's own preview build, before anyone merges it.</Warning>
        {!guard.ok && <Warning>{guard.words}</Warning>}
      </ul>
      <div className="flex flex-col gap-1 text-[13px]">
        <p id={`${ids}-links`} className="font-medium text-ink">
          {file.links.length === 0 ? "No links in the text" : `Every link in the text (${String(file.links.length)})`}
        </p>
        {file.links.length > 0 && (
          <ul aria-labelledby={`${ids}-links`} className="flex list-disc flex-col gap-0.5 pl-5">
            {file.links.map((link) => (
              <li key={link} className="font-mono text-xs break-all text-body">
                {link}
              </li>
            ))}
          </ul>
        )}
        {file.names.length > 0 && (
          <>
            <p id={`${ids}-names`} className="mt-1.5 font-medium text-ink">
              Names some sites turn into links
            </p>
            <ul aria-labelledby={`${ids}-names`} className="flex list-disc flex-col gap-0.5 pl-5">
              {file.names.map((name) => (
                <li key={name} className="font-mono text-xs break-all text-body">
                  {name}
                </li>
              ))}
            </ul>
            <p className="text-xs text-muted">Websites differ on this, so there may be others in the text.</p>
          </>
        )}
      </div>
      {file.left_out.length > 0 && (
        <div className="flex flex-col gap-1 text-[13px]">
          <p id={`${ids}-left`} className="font-medium text-ink">
            Left out of the file, because it is only for you
          </p>
          <ul aria-labelledby={`${ids}-left`} className="flex list-disc flex-col gap-0.5 pl-5 text-body">
            {file.left_out.map((what) => (
              <li key={what}>{what}</li>
            ))}
          </ul>
        </div>
      )}
      {file.still_in.length > 0 && (
        <div className="flex flex-col gap-1 text-[13px]">
          <p id={`${ids}-still`} className="font-medium text-ink">
            Source numbers still in the file: check if they belong there
          </p>
          <ul aria-labelledby={`${ids}-still`} className="flex list-disc flex-col gap-0.5 pl-5 wrap-anywhere text-body">
            {file.still_in.map((words) => (
              <li key={words}>{words}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex flex-col gap-1">
        <p id={`${ids}-text`} className="text-[13px] font-medium text-ink">
          The whole file
        </p>
        <pre
          aria-labelledby={`${ids}-text`}
          tabIndex={0}
          role="region"
          className="max-h-96 overflow-auto rounded-md border border-line bg-well px-3 py-2.5 text-[12.5px] wrap-anywhere whitespace-pre-wrap text-body"
        >
          {file.text}
        </pre>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={BTN_PRIMARY} disabled={busy} onClick={onPublish}>
          <Fingerprint className="size-4" aria-hidden="true" />
          Approve and open the pull request
        </button>
        <button type="button" className={BTN} disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}
