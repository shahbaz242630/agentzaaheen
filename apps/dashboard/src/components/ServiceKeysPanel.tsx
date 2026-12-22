// Customize -> Keys -> Service keys (ADR-047 slice 5b-1): the keys Agent Zaaheen uses at outside services.
// Four, each a secret: the Exa and Tavily web search keys (an agent's web search tries Exa, then Tavily), the
// Healthchecks read-only key (Monitoring reads every check with it) and the Grafana send-only token (traces).
// Each is sealed in the vault, so every backup carries it; the page never gets a key back, only its last four
// characters. Saving and removing are the owner's alone, confirmed with their own passkey. Only the
// Healthchecks key has a Test (one free, read-only list of the checks): a search costs money and a test trace
// would write into the trace store. The dashboard reads them when it starts, so a change needs a restart.
// Each key is a card; its own page (VaultShelf) holds what it does, what is saved, Replace, Test and Remove.
import { Activity, Globe, type LucideIcon, ScanFace, Search, Waypoints } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, type ServiceKeys, type ServiceSetting, api } from "../api";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { BUTTON_PRIMARY, FIELD_MONO, LABEL } from "./ui/controlStyles";
import { VaultShelf } from "./ui/VaultShelf";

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
  return (code !== null ? PROBLEM[code] : undefined) ?? notDone(code);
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

interface FormProps {
  kind: Kind;
  saved: boolean;
  busy: boolean;
  onSave: (value: string) => void;
  done: () => void;
}

// The input for a new key, opened from the key's own page.
function ServiceKeyForm({ kind, saved, busy, onSave, done }: FormProps) {
  const [value, setValue] = useState("");
  const wanted = value.trim() !== "";
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (!wanted) return;
        onSave(value.trim());
        setValue(""); // never kept on the page after it is sent
        done();
      }}
    >
      <fieldset disabled={busy} className="contents">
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
        <div>
          <button type="submit" disabled={!wanted} className={BUTTON_PRIMARY}>
            <ScanFace className="size-4" aria-hidden="true" />
            {saved ? "Replace" : "Save"}
          </button>
        </div>
      </fieldset>
    </form>
  );
}

interface Props {
  canSign: boolean;
  // Told when a key's own page opens or closes (the Keys tab hides its other cards meanwhile).
  onOpenChange?: (open: boolean) => void;
}

export function ServiceKeysPanel({ canSign, onOpenChange }: Props) {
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

  const why = !keys.switches
    ? "Read-only here: the service keys need the database."
    : !keys.vault
      ? "The vault's key was not found at start, so nothing can be saved."
      : !canSign
        ? "Set up your passkey first: the owner confirms each change."
        : null;
  return (
    <VaultShelf
      heading="Service keys"
      intro="The keys Agent Zaaheen uses at outside services. Each is locked in the vault; this page never shows one again. One left unset only turns its part off."
      back="All keys"
      kinds={KINDS}
      statusOf={(kind) => keys.settings.find((s) => s.setting === kind.setting)}
      why={why}
      busy={busy}
      error={error}
      resultOf={(kind) => results[kind.setting] ?? null}
      canTest={(kind) => keys.settings.find((s) => s.setting === kind.setting)?.testable === true}
      onTest={test}
      onRemove={(kind) => {
        change(
          kind.setting,
          withPasskeyIfNeeded(
            () => api.removeServiceKey(kind.setting),
            () => api.removeServiceKeyOptions(kind.setting),
            (credential) => api.removeServiceKey(kind.setting, credential),
          ),
        );
      }}
      form={(kind, saved, done) => (
        <ServiceKeyForm
          kind={kind}
          saved={saved}
          busy={busy}
          done={done}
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
        />
      )}
      onOpenChange={onOpenChange}
    />
  );
}
