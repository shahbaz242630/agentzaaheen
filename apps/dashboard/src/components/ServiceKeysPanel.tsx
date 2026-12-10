// Customize -> Settings -> Service keys (ADR-047 slice 5b-1): the keys Agent Zaaheen uses at outside services.
// Four, each a secret: the Exa and Tavily web search keys (an agent's web search tries Exa, then Tavily), the
// Healthchecks read-only key (Monitoring reads every check with it) and the Grafana send-only token (traces).
// Each is sealed in the vault, so every backup carries it; the page never gets a key back, only its last four
// characters. Saving and removing are the owner's alone, confirmed with their own passkey. Only the
// Healthchecks key has a Test (one free, read-only list of the checks): a search costs money and a test trace
// would write into the trace store. The dashboard reads them when it starts, so a change needs a restart.
import { Activity, Globe, KeyRound, type LucideIcon, ScanFace, Search, ShieldCheck, TriangleAlert, Waypoints } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, type ServiceKey, type ServiceKeys, type ServiceSetting, api } from "../api";
import { ago } from "../format";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { BUTTON, BUTTON_PRIMARY, FIELD_MONO, LABEL, NOTE_PLAIN, NOTE_WARN } from "./ui/controlStyles";
import { KeySaved, KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

// What each refusal or test result means, in plain words.
const PROBLEM: Record<string, string> = {
  "services.bad_key": "A key is 16 to 512 characters with no spaces. Copy it again from the service.",
  "services.not_allowed": "Only the owner can change or test the service keys, with their own passkey.",
  "services.passkey_failed": "Your passkey did not confirm it, so nothing changed. Please try again.",
  "services.no_vault": "The vault's key was not found when Agent Zaaheen started, so nothing can be saved.",
  "services.not_set": "Nothing is saved here yet.",
  "services.no_test": "This key has no free test: a real search costs money.",
  "services.read_only": "The service keys need the database. Start the dashboard with --switches.",
  "services.store_unavailable": "The database did not answer. Try again in a moment.",
  "services.test_failed": "Healthchecks did not accept the saved key. Check it is a read-only API key, save it again, then test.",
};

function explain(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code !== null ? PROBLEM[code] : undefined) ?? "That did not work. Please try again.";
}

interface Kind {
  setting: ServiceSetting;
  title: string;
  icon: LucideIcon;
  about: string;
  field: string;
  tested?: string; // said after a passed test (only a key with a test has one)
}

const KINDS: Kind[] = [
  {
    setting: "exa",
    title: "Web search (Exa)",
    icon: Search,
    about: "An agent's web search tries Exa first. There is no Test: every search is billed.",
    field: "Exa API key",
  },
  {
    setting: "tavily",
    title: "Web search (Tavily)",
    icon: Globe,
    about: "Tried when Exa has no answer. There is no Test: every search counts against your plan.",
    field: "Tavily API key",
  },
  {
    setting: "healthchecks",
    title: "Monitoring (Healthchecks)",
    icon: Activity,
    about:
      "The read-only API key Monitoring reads your checks with. Test lists your checks once; it changes nothing.",
    field: "Read-only API key",
    tested: "Read your checks once with the saved key.",
  },
  {
    setting: "traces",
    title: "Traces (Grafana)",
    icon: Waypoints,
    about:
      "The send-only token traces go out with. The trace store's address and stack id stay in otel.txt in the config folder; without that file no traces are sent.",
    field: "Send-only token",
  },
];

interface KeyProps {
  kind: Kind;
  status: ServiceKey | undefined;
  editable: boolean;
  busy: boolean;
  onSave: (value: string) => void;
  onRemove: () => void;
  onTest: () => void;
  result: string | null;
}

function ServiceKeyForm({ kind, status, editable, busy, onSave, onRemove, onTest, result }: KeyProps) {
  const [value, setValue] = useState("");
  const saved = status?.saved === true;
  const wanted = value.trim() !== "";
  return (
    <section aria-label={kind.title} className="flex flex-col gap-2 border-t border-line pt-3 first:border-t-0 first:pt-0">
      <div className="flex items-center gap-2">
        <KeyTitle icon={kind.icon}>{kind.title}</KeyTitle>
        <span className="ml-auto">
          <KeySaved saved={saved} no="Not set" />
        </span>
      </div>
      <p className="text-[13px] text-body">{kind.about}</p>
      {saved && (
        <p className="inline-flex items-start gap-1.5 text-[13px] text-body">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
          Locked in the vault{status.ends_with !== null ? `, ending in ${status.ends_with}` : ""}
          {status.saved_at !== null ? `, saved ${ago(status.saved_at)}` : ""}.
        </p>
      )}
      {status?.from_credential === true && (
        <p className={NOTE_PLAIN}>
          A server credential was used for this when Agent Zaaheen started, and it wins over a key saved here.
          Remove the credential to use this one.
        </p>
      )}
      {status?.changed === true && (
        <p className={NOTE_WARN}>Changed. Restart Agent Zaaheen to use it (self-host bundle: docker compose restart app).</p>
      )}
      <form
        className="flex flex-col gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (!editable || !wanted) return;
          onSave(value.trim());
          setValue(""); // never kept on the page after it is sent
        }}
      >
        <fieldset disabled={!editable || busy} className="contents">
          <label>
            <span className={LABEL}>{kind.field}</span>
            <input
              type="password"
              value={value}
              onChange={(event) => {
                setValue(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              maxLength={600}
              className={FIELD_MONO}
            />
          </label>
          <div className="flex flex-wrap items-center gap-3">
            <button type="submit" disabled={!wanted} className={BUTTON_PRIMARY}>
              <ScanFace className="size-4" aria-hidden="true" />
              {saved ? "Replace" : "Save"}
            </button>
            {saved && status.testable && (
              <button type="button" className={BUTTON} onClick={onTest}>
                Test
              </button>
            )}
            {saved && (
              <button type="button" className={BUTTON} onClick={onRemove}>
                Remove
              </button>
            )}
          </div>
        </fieldset>
      </form>
      {result !== null && (
        <p role="status" className="text-[13px] text-body">
          {result}
        </p>
      )}
    </section>
  );
}

interface Props {
  canSign: boolean;
}

export function ServiceKeysPanel({ canSign }: Props) {
  const [keys, setKeys] = useState<ServiceKeys | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<Partial<Record<ServiceSetting, string>>>({});

  useEffect(() => {
    let live = true;
    api.serviceKeys().then(
      (found) => {
        if (live) setKeys(found);
      },
      () => {
        if (live) setFailed(true);
      },
    );
    return () => {
      live = false;
    };
  }, []);

  if (keys === null) {
    return failed ? (
      <p className="text-[13px] text-muted">The service keys could not be loaded. Reload the page to try again.</p>
    ) : null;
  }

  function change(setting: ServiceSetting, made: Promise<ServiceKeys>) {
    setBusy(true);
    setError(null);
    setResults((now) => ({ ...now, [setting]: undefined }));
    made.then(
      (next) => {
        setKeys(next);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(explain(failure));
        setBusy(false);
      },
    );
  }

  function test(kind: Kind) {
    setBusy(true);
    setError(null);
    api.testServiceKey(kind.setting).then(
      (answer) => {
        const said = answer.passed ? (kind.tested ?? "It worked.") : (PROBLEM[answer.verdict] ?? "The test did not work.");
        setResults((now) => ({ ...now, [kind.setting]: said }));
        setBusy(false);
      },
      (failure: unknown) => {
        setError(explain(failure));
        setBusy(false);
      },
    );
  }

  const editable = keys.switches && keys.vault && canSign;
  return (
    <Panel title={<KeyTitle icon={KeyRound}>Service keys</KeyTitle>} bodyClassName="flex flex-col gap-3 p-4">
      <p className="text-[13px] text-body">
        The keys Agent Zaaheen uses at outside services: web search, Monitoring and traces. Each is locked in the
        vault and travels in every backup; this page never shows it again, only its last four characters. Agent
        Zaaheen reads them when it starts; one left unset only turns its part off.
      </p>
      {!keys.switches ? (
        <p className="text-[13px] text-muted">Read-only here: the service keys need the database.</p>
      ) : !keys.vault ? (
        <p className="text-[13px] text-muted">The vault&apos;s key was not found at start, so nothing can be saved.</p>
      ) : (
        !canSign && <p className="text-[13px] text-muted">Set up your passkey first: the owner confirms each change.</p>
      )}
      {KINDS.map((kind) => (
        <ServiceKeyForm
          key={kind.setting}
          kind={kind}
          status={keys.settings.find((s) => s.setting === kind.setting)}
          editable={editable}
          busy={busy}
          result={results[kind.setting] ?? null}
          onSave={(value) => {
            change(
              kind.setting,
              withPasskeyIfNeeded(
                () => api.saveServiceKey(kind.setting, value),
                () => api.serviceKeyOptions(kind.setting, value),
                (credential) => api.saveServiceKey(kind.setting, value, credential),
              ),
            );
          }}
          onRemove={() => {
            change(
              kind.setting,
              withPasskeyIfNeeded(
                () => api.removeServiceKey(kind.setting),
                () => api.removeServiceKeyOptions(kind.setting),
                (credential) => api.removeServiceKey(kind.setting, credential),
              ),
            );
          }}
          onTest={() => {
            test(kind);
          }}
        />
      ))}
      {error !== null && (
        <p role="alert" className={`flex items-start gap-2 ${NOTE_WARN}`}>
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
          <span>{error}</span>
        </p>
      )}
    </Panel>
  );
}
