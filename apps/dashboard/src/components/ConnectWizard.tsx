// The Connect wizard (F21): project → service → guide (numbered steps, a link to the vendor's page, the exact
// permissions to tick) → settings and key → Windows Hello → the probes' results → live. Opened on one service
// (from the Connectors catalogue), it asks only for the project; opened on one project's service, it starts at
// the guide.
//
// Before anything is saved the server proves the key: one read it must be allowed, and one change it must be
// refused. A key that is not proven read-only is never saved, and the page says what to fix. The key is
// sent once and never kept on the page: its box empties the moment it is sent, and no answer carries it.
import { ArrowLeft, CircleCheck, CircleX, Copy, ExternalLink, ScanFace, ShieldCheck, ShieldQuestion, TriangleAlert, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

import {
  api,
  type ConnectGuide,
  type ConnectInput,
  type ConnectResult,
  type ConnectionsPage,
  type OAuthClientInput,
} from "../api";
import { writeUnverified } from "../format";
import { withPasskeyIfNeeded } from "../passkey";
import { HealthchecksTagChoice } from "./HealthchecksMatch";
import {
  MAX_KEY,
  MAX_SECRET,
  OPEN,
  type ProviderWords,
  type Start,
  callbackAddress,
  clientProblem,
  connectSaid,
  day,
  directoryProblem,
  keyProblem,
  needsKey,
  providerWords,
  settingProblem,
  settingValues,
} from "./connectHelpers";
import { BUTTON, BUTTON_GHOST, BUTTON_PRIMARY, FIELD, FIELD_MONO, LABEL, MODE_CHIP, NOTE_ALERT, NOTE_PLAIN, NOTE_WARN } from "./ui/controlStyles";

type Step = "project" | "service" | "guide" | "key" | "checking" | "result";
const STEPS: { step: Step; label: string }[] = [
  { step: "project", label: "Project" },
  { step: "service", label: "Service" },
  { step: "guide", label: "Make the key" },
  { step: "key", label: "Settings and key" },
  { step: "checking", label: "Windows Hello" },
  { step: "result", label: "Result" },
];
// The same steps for a service with no key: nothing to make, only settings to fill in.
const KEYLESS_LABELS: Partial<Record<Step, string>> = { guide: "What it watches", key: "Settings" };
// And for a service you sign in to with your own OAuth app (Gmail, Outlook; ADR-045): no key at all.
function oauthLabels(words: ProviderWords): Partial<Record<Step, string>> {
  return { guide: "Make the OAuth app", key: "Client ID and secret", result: `Sign in at ${words.name}` };
}
// Each probe in plain words; for a service that can't prove a key read-only, the write line says so instead.
function ProbeLines({ result, unverified }: { result: ConnectResult; unverified: string | null }) {
  const unproven = result.code === "connect.accepted_write_unverified" && unverified !== null;
  return (
    <ul aria-label="What the key test found" className="flex flex-col gap-1.5">
      {unproven && (
        <li key="unverified" className="order-last flex items-start gap-2 text-[13px] text-ink">
          <ShieldQuestion className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
          {unverified}
        </li>
      )}
      {result.probes.filter((probe) => !unproven || probe.kind === "read").map((probe) => (
        <li key={probe.kind} className="flex items-start gap-2 text-[13px] text-ink">
          {probe.good ? (
            <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
          ) : (
            <CircleX className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
          )}
          {probe.says}
        </li>
      ))}
    </ul>
  );
}

interface WizardProps {
  page: ConnectionsPage;
  start: Start;
  canSign: boolean;
  onPage: (page: ConnectionsPage) => void;
  onClose: () => void;
  // Where the browser goes for a sign-in (Google's page); the real window by default, a stand-in in tests.
  navigate?: ((url: string) => void) | undefined;
}

export function leaveFor(url: string): void {
  window.location.assign(url);
}

// The Connect wizard. The key lives only in its own box until it is sent, then the box is emptied.
export function ConnectWizard({ page, start, canSign, onPage, onClose, navigate = leaveFor }: WizardProps) {
  const ids = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const preset = start.slug !== null && start.connector !== null;
  // Opened on one service (the catalogue's Connect): only the project is asked, then straight to its guide.
  const fixedService = start.slug === null ? start.connector : null;
  const [step, setStep] = useState<Step>(preset ? "guide" : "project");
  const [slug, setSlug] = useState<string | null>(start.slug);
  const [connector, setConnector] = useState<string | null>(start.connector);
  const [guide, setGuide] = useState<ConnectGuide | null>(null);
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [key, setKey] = useState("");
  const [ends, setEnds] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<ConnectResult | null>(null);
  const [loading, setLoading] = useState(preset);
  const [attested, setAttested] = useState(false);
  // "saved": use the key already saved on this server (offered only when there is one); "paste": paste a key.
  const [keyFrom, setKeyFrom] = useState<"saved" | "paste">("saved");
  // A sign-in service (ADR-045): the customer's own OAuth client (and, for Microsoft, its directory), and the
  // provider's page once a sign-in started.
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [directory, setDirectory] = useState("common");
  // Outlook only (ADR-SEC-020): the owner may also let it read shared mailboxes their account can open.
  const [shared, setShared] = useState(false);
  const [signInUrl, setSignInUrl] = useState<string | null>(null);
  const intent = start.intent;

  const project = page.projects.find((p) => p.slug === slug) ?? null;
  const service = project?.services.find((s) => s.connector === connector) ?? null;
  const choosable = page.projects.filter((p) =>
    p.services.some((s) => OPEN.has(s.status) && (fixedService === null || s.connector === fixedService)),
  );
  const name =
    guide?.display_name ??
    service?.display_name ??
    page.projects.flatMap((p) => p.services).find((s) => s.connector === fixedService)?.display_name ??
    "the service";

  // Each step (and the guide once it arrives) moves the focus to its heading, for keyboard and screen readers.
  useEffect(() => {
    heading.current?.focus();
  }, [step, guide]);

  function loadGuide(where: string, which: string) {
    setLoading(true);
    setProblem(null);
    api.connectGuide(where, which).then(
      (found) => {
        setGuide(found);
        setLoading(false);
        setStep("guide");
      },
      (failure: unknown) => {
        setProblem(connectSaid(failure));
        setLoading(false);
      },
    );
  }

  // Opened on one project's service (Connect or New key on the grid): its guide, once.
  useEffect(() => {
    if (start.slug === null || start.connector === null) return;
    let live = true;
    api.connectGuide(start.slug, start.connector).then(
      (found) => {
        if (!live) return;
        setGuide(found);
        setLoading(false);
      },
      (failure: unknown) => {
        if (!live) return;
        setProblem(connectSaid(failure));
        setLoading(false);
      },
    );
    return () => {
      live = false;
    };
  }, [start.slug, start.connector]);

  const settingProblems = guide === null || intent === "rotate" ? {} : Object.fromEntries(
    guide.settings.map((s) => [s.name, settingProblem(s, texts[s.name] ?? "")]),
  );
  const cleanedKey = key.trim();
  const keyWrong = guide === null || cleanedKey === "" ? null : keyProblem(cleanedKey, guide);
  const today = new Date().toISOString().slice(0, 10);
  const endsWrong = ends !== "" && ends <= today ? "The end date must be after today." : null;
  const unprovable = guide?.write_proof === "unavailable";
  // Probes run AND the owner's word is needed (Stripe: some writes cannot be probed safely).
  const partlyProvable = guide?.write_proof === "probe" && guide.attest_required === true;
  const needsWord = unprovable || partlyProvable;
  // A service with no key (uptime): settings only, confirmed with Windows Hello; nothing to paste or test.
  const keyless = guide !== null && !needsKey(guide);
  // The key already saved on this server (Healthchecks: the one Monitoring reads), for a new connection only.
  const useSaved = !keyless && intent === "connect" && guide?.saved_key === true && keyFrom === "saved";
  const oauth = guide?.oauth ?? null;
  const words = providerWords(oauth?.provider);
  const microsoft = oauth?.provider === "microsoft";
  const callback = guide === null ? null : callbackAddress(window.location.origin, guide);
  const cleanClientId = clientId.trim();
  const cleanSecret = clientSecret.trim();
  const cleanDirectory = directory.trim().toLowerCase() || "common";
  const clientWrong =
    clientProblem(cleanClientId, cleanSecret, oauth?.provider) ?? (microsoft ? directoryProblem(directory) : null);
  const clientReady = cleanClientId !== "" && cleanSecret !== "" && clientWrong === null;
  const settingsReady = Object.values(settingProblems).every((p) => p === null);
  const ready =
    guide !== null &&
    settingsReady &&
    (keyless ||
      ((!needsWord || attested) && (useSaved || (cleanedKey !== "" && keyWrong === null)) && endsWrong === null));

  // A sign-in: Windows Hello signs this client, then the browser goes to the provider. Nothing is kept until it
  // comes back and the server proves the grant (exact read-only scopes, a read). The secret box empties when sent.
  function signIn() {
    if (!clientReady || slug === null || connector === null) return;
    const input: OAuthClientInput = microsoft
      ? { client_id: cleanClientId, client_secret: cleanSecret, tenant: cleanDirectory, shared }
      : { client_id: cleanClientId, client_secret: cleanSecret };
    setClientSecret("");
    setProblem(null);
    setStep("checking");
    withPasskeyIfNeeded(
      () => api.oauthStart(slug, connector, input),
      () => api.oauthOptions(slug, connector, input),
      (credential) => api.oauthStart(slug, connector, input, credential),
    ).then(
      (url) => {
        setSignInUrl(url);
        setStep("result");
        navigate(url);
      },
      (failure: unknown) => {
        setProblem(connectSaid(failure));
        setStep("key");
      },
    );
  }

  function send() {
    if (oauth !== null) {
      signIn();
      return;
    }
    if (!ready || slug === null || connector === null) return;
    const sentKey = keyless || useSaved ? "" : cleanedKey;
    setKey(""); // never kept on the page once it is sent
    setProblem(null);
    setStep("checking");
    const expires_at = ends === "" || keyless ? null : `${ends}T23:59:59Z`;
    const attest_read_only = needsWord && attested;
    const asked =
      intent === "connect"
        ? (() => {
            const input: ConnectInput = {
              settings: settingValues(guide, texts),
              key: sentKey,
              expires_at,
              attest_read_only,
              ...(useSaved ? { use_saved_key: true } : {}),
            };
            return withPasskeyIfNeeded(
              () => api.connect(slug, connector, input),
              () => api.connectOptions(slug, connector, input),
              (credential) => api.connect(slug, connector, input, credential),
            );
          })()
        : withPasskeyIfNeeded(
            () => api.rotate(slug, connector, { key: sentKey, expires_at, attest_read_only }),
            () => api.rotateOptions(slug, connector, { key: sentKey, expires_at, attest_read_only }),
            (credential) => api.rotate(slug, connector, { key: sentKey, expires_at, attest_read_only }, credential),
          );
    asked.then(
      (answer) => {
        setResult(answer);
        onPage(answer.page);
        setStep("result");
      },
      (failure: unknown) => {
        setProblem(connectSaid(failure));
        setStep("key");
      },
    );
  }

  const labels = oauth !== null ? oauthLabels(words) : keyless ? KEYLESS_LABELS : {};
  const shownSteps = STEPS.filter(
    ({ step: s }) => !(preset && s === "project") && !((preset || fixedService !== null) && s === "service"),
  ).map((one) => ({
    ...one,
    label: labels[one.step] ?? one.label,
  }));
  const title =
    intent === "rotate"
      ? `New key for ${name}${project ? ` on ${project.name}` : ""}`
      : fixedService !== null
        ? `Connect ${name}`
        : "Connect a service";

  return (
    <section
      aria-labelledby={`${ids}-title`}
      className="flex flex-col gap-4 rounded-lg border border-line-strong bg-panel p-5 shadow-panel"
      onKeyDown={(event) => {
        if (event.key === "Escape" && step !== "checking") onClose();
      }}
    >
      <div className="flex items-start justify-between gap-3">
        <h2 id={`${ids}-title`} className="text-[17px] font-semibold tracking-[-0.015em] text-ink">
          {title}
        </h2>
        <button
          type="button"
          aria-label="Close"
          disabled={step === "checking"}
          onClick={onClose}
          className={BUTTON_GHOST}
        >
          <X className="size-4" aria-hidden="true" />
        </button>
      </div>

      <ol aria-label="Steps" className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        {shownSteps.map(({ step: s, label }, n) => (
          <li
            key={s}
            aria-current={s === step ? "step" : undefined}
            className={s === step ? "font-semibold text-ink" : undefined}
          >
            {n + 1}. {label}
          </li>
        ))}
      </ol>

      {problem !== null && (
        <p role="alert" className={`flex items-start gap-2 ${NOTE_ALERT}`}>
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
          {problem}
        </p>
      )}

      {step === "project" && (
        <fieldset className="flex flex-col gap-3">
          <legend className="contents">
            <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
              Which project is it for?
            </h3>
          </legend>
          {choosable.length === 0 ? (
            <p className="text-[13px] text-muted">
              {fixedService !== null
                ? `Every project offered ${name} already has it.`
                : "Every service offered to your projects is connected."}
            </p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {choosable.map((p) => (
                <label key={p.slug} className={MODE_CHIP}>
                  <input
                    type="radio"
                    name={`${ids}-project`}
                    checked={slug === p.slug}
                    onChange={() => {
                      setSlug(p.slug);
                      setConnector(fixedService);
                    }}
                    className="sr-only"
                  />
                  {p.name}
                </label>
              ))}
            </div>
          )}
          <div className="flex gap-2">
            <button
              type="button"
              disabled={slug === null || loading}
              onClick={() => {
                if (fixedService !== null && slug !== null) loadGuide(slug, fixedService);
                else setStep("service");
              }}
              className={BUTTON_PRIMARY}
            >
              Next
            </button>
          </div>
        </fieldset>
      )}

      {step === "service" && project !== null && (
        <fieldset className="flex flex-col gap-3">
          <legend className="contents">
            <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
              Which service for {project.name}?
            </h3>
          </legend>
          <div className="flex flex-wrap gap-2">
            {project.services
              .filter((s) => OPEN.has(s.status))
              .map((s) => (
                <label key={s.connector} className={MODE_CHIP}>
                  <input
                    type="radio"
                    name={`${ids}-service`}
                    checked={connector === s.connector}
                    onChange={() => {
                      setConnector(s.connector);
                    }}
                    className="sr-only"
                  />
                  {s.display_name}
                </label>
              ))}
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                setStep("project");
              }}
              className={BUTTON}
            >
              <ArrowLeft className="size-4" aria-hidden="true" />
              Back
            </button>
            <button
              type="button"
              disabled={connector === null || loading}
              onClick={() => {
                if (connector !== null) loadGuide(project.slug, connector);
              }}
              className={BUTTON_PRIMARY}
            >
              Next
            </button>
          </div>
        </fieldset>
      )}

      {step === "guide" && guide === null && (
        <p ref={heading} tabIndex={-1} className="text-[13px] text-muted outline-none">
          {loading ? "Loading the guide…" : "The guide could not be loaded."}
        </p>
      )}

      {step === "guide" && guide !== null && (
        <div className="flex flex-col gap-4">
          <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
            {oauth !== null
              ? `Make your own OAuth app for ${guide.display_name}`
              : keyless
                ? `What ${guide.display_name} watches`
                : `Make a read-only key at ${guide.display_name}`}
          </h3>
          <ol className="flex list-decimal flex-col gap-1.5 pl-5 text-[13px] text-body">
            {guide.steps.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ol>
          {guide.deep_link !== null && (
            <div>
              <a href={guide.deep_link} target="_blank" rel="noopener noreferrer" className={BUTTON}>
                <ExternalLink className="size-4" aria-hidden="true" />
                Open {guide.display_name}
                <span className="sr-only"> (opens in a new tab)</span>
              </a>
            </div>
          )}
          {oauth !== null ? (
            <div className={NOTE_PLAIN}>
              <p className="font-medium">Allow exactly this access, and nothing else:</p>
              <ul aria-label="Access to allow" className="mt-1.5 flex flex-col gap-1">
                {oauth.scopes.map((scope) => (
                  <li key={scope} className="flex items-start gap-1.5">
                    <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
                    <code className="break-all text-xs">{scope}</code>
                  </li>
                ))}
              </ul>
              {callback !== null && (
                <div className="mt-2">
                  <p className="font-medium">Authorised redirect URI to add, exactly:</p>
                  <div className="mt-1 flex flex-wrap items-center gap-2">
                    <code aria-label="Redirect URI" className="break-all text-xs">
                      {callback}
                    </code>
                    <button
                      type="button"
                      onClick={() => {
                        void navigator.clipboard.writeText(callback);
                      }}
                      className={BUTTON_GHOST}
                    >
                      <Copy className="size-3.5" aria-hidden="true" />
                      Copy
                    </button>
                  </div>
                  <p className="mt-1 text-xs text-muted">
                    It is the address this page is open at. Connect from this same address: if you also open the
                    dashboard at another one (localhost or your site address), add that address&apos;s redirect URI
                    too, or connect from here.
                  </p>
                </div>
              )}
              <p className="mt-2 text-xs text-muted">
                It is your own app: nobody else's app ever sees your mail. After you sign in we check {words.name} gave
                exactly read-only access and that the mailbox can be read; anything wider is refused and nothing is saved.
                Emails are read by code every few minutes; only counts are shown.
              </p>
            </div>
          ) : keyless ? (
            <div className={NOTE_PLAIN}>
              <p className="font-medium">No key is needed.</p>
              <p className="mt-1.5 text-xs text-muted">
                Only public https addresses can be watched: each is checked before it is saved. You confirm the
                addresses with Windows Hello, because they change what is asked on your behalf.
              </p>
            </div>
          ) : (
            <div className={NOTE_PLAIN}>
              <p className="font-medium">Tick exactly these permissions, and nothing else:</p>
              <ul aria-label="Permissions to tick" className="mt-1.5 flex flex-col gap-1">
                {guide.required_read_permissions.map((permission) => (
                  <li key={permission} className="flex items-start gap-1.5">
                    <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
                    {permission}
                  </li>
                ))}
              </ul>
              <p className="mt-2 text-xs text-muted">
                We test the key before saving it: it must be able to read and must be refused when it tries to change
                something. A key that can change anything is not saved.
              </p>
            </div>
          )}
          <div className="flex gap-2">
            {!preset && (
              <button
                type="button"
                onClick={() => {
                  setStep(fixedService !== null ? "project" : "service");
                }}
                className={BUTTON}
              >
                <ArrowLeft className="size-4" aria-hidden="true" />
                Back
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setStep("key");
              }}
              className={BUTTON_PRIMARY}
            >
              {oauth !== null ? "I have the client ID" : keyless ? "Next" : "I have the key"}
            </button>
          </div>
        </div>
      )}

      {step === "key" && guide !== null && oauth !== null && (
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            send();
          }}
        >
          <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
            Your OAuth client
          </h3>
          <div>
            <label htmlFor={`${ids}-client-id`} className={LABEL}>
              Client ID
            </label>
            <input
              id={`${ids}-client-id`}
              value={clientId}
              onChange={(event) => {
                setClientId(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              placeholder={words.clientHint}
              className={FIELD_MONO}
            />
            <p className="mt-1 text-xs text-muted">Not secret: kept with the connection.</p>
          </div>
          {microsoft && (
            <div>
              <label htmlFor={`${ids}-directory`} className={LABEL}>
                Directory
              </label>
              <input
                id={`${ids}-directory`}
                value={directory}
                onChange={(event) => {
                  setDirectory(event.target.value);
                }}
                autoComplete="off"
                spellCheck={false}
                maxLength={253}
                className={FIELD_MONO}
              />
              <p className="mt-1 text-xs text-muted">
                Your Directory (tenant) ID for one organisation; common for any work or personal account; organizations
                for work accounts only; consumers for personal accounts only. Not secret: kept with the connection.
              </p>
            </div>
          )}
          {microsoft && (
            <div className="text-[13px] text-ink">
              <label className="flex items-start gap-2">
                <input
                  type="checkbox"
                  checked={shared}
                  onChange={(event) => {
                    setShared(event.target.checked);
                  }}
                  className="mt-0.5 accent-brand"
                />
                Also read shared mailboxes
              </label>
              <p className="mt-1 text-xs text-muted">
                Only the owner can tick this. Tick it only if your app also has the Mail.Read.Shared permission. Then
                list the shared mailboxes to read (such as support@) on the project's Email tab; only those your
                account can already open are read. Leave it unticked otherwise.
              </p>
            </div>
          )}
          <div>
            <label htmlFor={`${ids}-client-secret`} className={LABEL}>
              Client secret
            </label>
            <input
              id={`${ids}-client-secret`}
              type="password"
              value={clientSecret}
              onChange={(event) => {
                setClientSecret(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              maxLength={MAX_SECRET}
              aria-describedby={`${ids}-client-check`}
              className={FIELD_MONO}
            />
            <p id={`${ids}-client-check`} aria-live="polite" className="mt-1 text-xs text-muted">
              {clientWrong !== null ? (
                <span className="text-ink">{clientWrong}</span>
              ) : (
                "Sent once, locked in the vault, never shown again."
              )}
            </p>
          </div>
          {!canSign && (
            <p className={NOTE_WARN}>Set up your passkey first (Access tab): connections are saved with Windows Hello.</p>
          )}
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                setStep("guide");
              }}
              className={BUTTON}
            >
              <ArrowLeft className="size-4" aria-hidden="true" />
              Back
            </button>
            <button type="submit" disabled={!clientReady || !canSign} className={BUTTON_PRIMARY}>
              <ScanFace className="size-4" aria-hidden="true" />
              Confirm with Windows Hello and sign in
            </button>
          </div>
        </form>
      )}

      {step === "key" && guide !== null && oauth === null && (
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            send();
          }}
        >
          <h3 ref={heading} tabIndex={-1} className="text-[14px] font-semibold text-ink outline-none">
            {keyless ? "Settings" : intent === "connect" ? "Settings and key" : "The new key"}
          </h3>
          {intent === "connect" &&
            guide.settings.map((setting) => {
              const fieldId = `${ids}-setting-${setting.name}`;
              const text = texts[setting.name] ?? "";
              const wrong = text.trim() === "" ? null : (settingProblems[setting.name] ?? null);
              const field = (
                <div key={setting.name}>
                  <label htmlFor={fieldId} className={LABEL}>
                    {setting.label}
                    {setting.required ? "" : " (optional)"}
                  </label>
                  <input
                    id={fieldId}
                    value={text}
                    onChange={(event) => {
                      setTexts({ ...texts, [setting.name]: event.target.value });
                    }}
                    type={setting.kind === "url" ? "url" : "text"}
                    autoComplete="off"
                    spellCheck={false}
                    required={setting.required}
                    aria-invalid={wrong !== null}
                    aria-describedby={`${fieldId}-hint`}
                    placeholder={setting.kind === "url" ? "https://" : undefined}
                    className={FIELD}
                  />
                  <p id={`${fieldId}-hint`} className="mt-1 text-xs text-muted">
                    {wrong ?? (setting.kind === "list" ? "Separate several with commas." : "Not secret: shown on this page.")}
                  </p>
                </div>
              );
              // Healthchecks: checks are matched to the project by themselves; a tag of its own is folded away.
              return connector === "healthchecks" && setting.name === "tag" ? (
                <HealthchecksTagChoice key={setting.name} slug={slug} open={text.trim() !== ""}>
                  {field}
                </HealthchecksTagChoice>
              ) : (
                field
              );
            })}
          {intent === "rotate" && service !== null && Object.keys(service.settings).length > 0 && (
            <p className="text-[13px] text-muted">Its settings stay as they are.</p>
          )}
          {!keyless && intent === "connect" && guide.saved_key === true && (
            <fieldset>
              <legend className={LABEL}>Which key?</legend>
              <label className="mt-1 flex items-start gap-2 text-[13px] text-ink">
                <input
                  type="radio"
                  name={`${ids}-key-from`}
                  checked={keyFrom === "saved"}
                  onChange={() => {
                    setKeyFrom("saved");
                  }}
                  className="mt-0.5 accent-brand"
                />
                Use the {guide.display_name} key already saved on this server
              </label>
              <label className="mt-1 flex items-start gap-2 text-[13px] text-ink">
                <input
                  type="radio"
                  name={`${ids}-key-from`}
                  checked={keyFrom === "paste"}
                  onChange={() => {
                    setKeyFrom("paste");
                  }}
                  className="mt-0.5 accent-brand"
                />
                Paste a key
              </label>
              {useSaved && (
                <p className="mt-1 text-xs text-muted">
                  The server uses the key it already has; it is never shown here. It is tested the same way as a
                  pasted key.
                </p>
              )}
            </fieldset>
          )}
          {!keyless && !useSaved && (
            <div>
              <label htmlFor={`${ids}-key`} className={LABEL}>
                {guide.key_label}
              </label>
              <input
                id={`${ids}-key`}
                type="password"
                value={key}
                onChange={(event) => {
                  setKey(event.target.value);
                }}
                autoComplete="off"
                spellCheck={false}
                maxLength={MAX_KEY}
                aria-invalid={keyWrong !== null}
                aria-describedby={`${ids}-key-check`}
                placeholder={guide.key_prefix !== null ? `${guide.key_prefix}…` : "Paste the key"}
                className={FIELD_MONO}
              />
              <p id={`${ids}-key-check`} aria-live="polite" className="mt-1 text-xs text-muted">
                {cleanedKey === "" ? (
                  guide.key_prefix !== null ? (
                    `A ${guide.key_label ?? "key"} starts with ${guide.key_prefix}. It is sent once and never shown again.`
                  ) : (
                    "It is sent once and never shown again."
                  )
                ) : keyWrong !== null ? (
                  <span className="text-ink">{keyWrong}</span>
                ) : (
                  <span className="inline-flex items-center gap-1 text-ink">
                    <CircleCheck className="size-3.5 text-ok" aria-hidden="true" />
                    Looks like a {guide.key_label}.
                  </span>
                )}
              </p>
            </div>
          )}
          {!keyless && (
            <div>
              <label htmlFor={`${ids}-ends`} className={LABEL}>
                The key's end date (optional)
              </label>
              <input
                id={`${ids}-ends`}
                type="date"
                value={ends}
                min={today}
                onChange={(event) => {
                  setEnds(event.target.value);
                }}
                aria-invalid={endsWrong !== null}
                aria-describedby={`${ids}-ends-hint`}
                className={`${FIELD} w-auto`}
              />
              <p id={`${ids}-ends-hint`} className="mt-1 text-xs text-muted">
                {endsWrong ??
                  (guide.expiry === "ask"
                    ? "Enter the end date you set for the key, so you are reminded before it ends."
                    : guide.expiry === "header"
                      ? `Leave it empty: ${guide.display_name} says when the key ends.`
                      : `Leave it empty and you will be reminded to make a new key after ${guide.default_days ?? 90} days.`)}
              </p>
            </div>
          )}
          {guide.write_proof === "unavailable" && (
            <div className={NOTE_WARN}>
              <p className="flex items-start gap-1.5 font-medium">
                <ShieldQuestion className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
                {guide.display_name} gives no way to prove a key cannot change things.
              </p>
              {guide.unverified_reason !== null && <p className="mt-1">{guide.unverified_reason}</p>}
              <p className="mt-1">We still check the key can read. The rest is on your word:</p>
              <label className="mt-2 flex items-start gap-2">
                <input
                  type="checkbox"
                  checked={attested}
                  required
                  onChange={(event) => {
                    setAttested(event.target.checked);
                  }}
                  className="mt-0.5 accent-brand"
                />
                I created this key with only these read permissions: {guide.required_read_permissions.join(", ")}.
              </label>
            </div>
          )}
          {partlyProvable && (
            <div className={NOTE_WARN}>
              <p className="flex items-start gap-1.5 font-medium">
                <ShieldQuestion className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
                We test that the key is refused on every change {guide.display_name} lets us try safely.
              </p>
              <p className="mt-1">Some changes cannot be tried safely, so for those we need your word too:</p>
              <label className="mt-2 flex items-start gap-2">
                <input
                  type="checkbox"
                  checked={attested}
                  required
                  onChange={(event) => {
                    setAttested(event.target.checked);
                  }}
                  className="mt-0.5 accent-brand"
                />
                I made this key with Read permissions only, and no Write permission anywhere.
              </label>
            </div>
          )}
          {!canSign && (
            <p className={NOTE_WARN}>Set up your passkey first (Access tab): keys are saved with Windows Hello.</p>
          )}
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                setStep("guide");
              }}
              className={BUTTON}
            >
              <ArrowLeft className="size-4" aria-hidden="true" />
              Back
            </button>
            <button type="submit" disabled={!ready || !canSign} className={BUTTON_PRIMARY}>
              <ScanFace className="size-4" aria-hidden="true" />
              {keyless ? "Confirm with Windows Hello" : "Test the key with Windows Hello"}
            </button>
          </div>
        </form>
      )}

      {step === "checking" && (
        <p ref={heading} tabIndex={-1} role="status" className="text-[13px] text-body outline-none">
          {oauth !== null
            ? `Confirm with Windows Hello, then ${words.name} asks you to allow read-only access to ${name}. Nothing is saved until you come back and the access is proven read-only.`
            : keyless
              ? `Confirm with Windows Hello to let ${name} watch these addresses. Nothing is saved or asked until you do.`
              : `Confirm with Windows Hello, then we test the key with ${name}: one read it must be allowed, and one change it must be refused. Nothing is saved unless both go as they should.`}
        </p>
      )}

      {step === "result" && signInUrl !== null && (
        <p ref={heading} tabIndex={-1} role="status" className="text-[13px] text-body outline-none">
          Taking you to {words.name} to sign in. If nothing happens,{" "}
          <a href={signInUrl} className="underline">
            open {words.name}'s sign-in page
          </a>
          .
        </p>
      )}

      {step === "result" && result !== null && result.accepted && (
        <div className="flex flex-col gap-3">
          <h3
            ref={heading}
            tabIndex={-1}
            className="flex items-center gap-2 text-[14px] font-semibold text-ink outline-none"
          >
            <CircleCheck className="size-4 text-ok" aria-hidden="true" />
            {intent === "connect" ? `${name} is connected and live` : `${name} has its new key`}
          </h3>
          {result.probes.length > 0 && (
            <ProbeLines
              result={result}
              unverified={guide?.write_proof === "unavailable" ? writeUnverified(name, guide.unverified_reason) : null}
            />
          )}
          {result.code === "connect.accepted_proven_and_attested" && (
            <p className="flex items-start gap-2 text-[13px] text-ink">
              <ShieldQuestion className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
              Refused on every change we could test. The changes that cannot be tested safely rest on your word: no
              Write permission anywhere.
            </p>
          )}
          {result.key_expires_at !== null && (
            <p className="text-[13px] text-body">
              {name} says this key ends on {day(result.key_expires_at)}. You will be reminded before then.
            </p>
          )}
          <p className="text-[13px] text-body">
            {keyless ? "No key was needed, so nothing was stored in the vault." : "The key is locked in the vault and never shown again."}
            {project !== null && ` The first numbers show on ${project.name}'s page within a few minutes.`}
          </p>
          <div>
            <button type="button" onClick={onClose} className={BUTTON_PRIMARY}>
              Done
            </button>
          </div>
        </div>
      )}

      {step === "result" && result !== null && !result.accepted && (
        <div className="flex flex-col gap-3">
          <div role="alert" className={NOTE_ALERT}>
            <h3
              ref={heading}
              tabIndex={-1}
              className="flex items-center gap-2 text-[14px] font-semibold text-ink outline-none"
            >
              <CircleX className="size-4 text-alert" aria-hidden="true" />
              Not connected: nothing was saved
            </h3>
            <p className="mt-1.5">{result.says}</p>
            {result.alarm && (
              <p className="mt-1.5 font-medium">
                Check {name} now for anything new, and delete this key there.
              </p>
            )}
          </div>
          <ProbeLines
            result={result}
            unverified={guide?.write_proof === "unavailable" ? writeUnverified(name, guide.unverified_reason) : null}
          />
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                setResult(null);
                setStep("guide");
              }}
              className={BUTTON_PRIMARY}
            >
              Try another key
            </button>
            <button type="button" onClick={onClose} className={BUTTON}>
              Close
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
