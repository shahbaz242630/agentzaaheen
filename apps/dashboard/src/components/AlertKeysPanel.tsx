// Customize -> Settings -> Alerts (ADR-047 slice 2): where Agent Zaaheen reaches its owner and how it
// measures uptime. Three settings, each a secret: the ntfy topic (phone alerts and the morning briefing),
// the Healthchecks ping address (told after each sent briefing) and the external checker's Cloudflare D1
// read key with its ACCOUNT_ID/DATABASE_ID (the uptime targets). Each is sealed in the vault, so every
// backup carries it; the page never gets a value back, only its last four characters. Saving and removing
// are the owner's alone, confirmed with their own passkey; Test tries the saved value once. The dashboard
// reads them when it starts, so a change is used after a restart (the panel says so). Each setting is a
// card; its own page (VaultShelf) holds what it does, what is saved, Replace, Test and Remove.
import { BellRing, Gauge, HeartPulse, type LucideIcon, ScanFace } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, type AlertKeys, type AlertSetting, api } from "../api";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { BUTTON_PRIMARY, FIELD_MONO, LABEL } from "./ui/controlStyles";
import { VaultShelf } from "./ui/VaultShelf";

// What each refusal or test result means, in plain words.
const PROBLEM: Record<string, string> = {
  "alerts.bad_topic": "An ntfy topic is 16 to 64 letters, digits, - or _, with no spaces. Pick one hard to guess.",
  "alerts.bad_ping": "Use the check's ping address from Healthchecks: https://hc-ping.com/ and the check's id.",
  "alerts.bad_key": "The D1 read key is 20 or more characters, with no spaces.",
  "alerts.bad_checker_db": "The checker's id is ACCOUNT_ID/DATABASE_ID, both as Cloudflare shows them.",
  "alerts.not_allowed": "Only the owner can change or test the alert settings, with their own passkey.",
  "alerts.passkey_failed": "Your passkey did not confirm it, so nothing changed. Please try again.",
  "alerts.no_vault": "The vault's key was not found when Agent Zaaheen started, so nothing can be saved.",
  "alerts.not_set": "Nothing is saved here yet.",
  "alerts.standby": "This copy is in standby: it sends nothing, not even a test. Go live first.",
  "alerts.read_only": "The alert settings need the database. Start the dashboard with --switches.",
  "alerts.store_unavailable": "The database did not answer. Try again in a moment.",
  "alerts.test_failed": "The test did not work with the saved value. Check it, save it again, then test.",
};

function explain(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code !== null ? PROBLEM[code] : undefined) ?? notDone(code);
}

interface Kind {
  setting: AlertSetting;
  title: string;
  icon: LucideIcon;
  about: string;
  field: string;
  placeholder: string;
  tested: string;
}

const KINDS: Kind[] = [
  {
    setting: "ntfy",
    title: "Phone alerts (ntfy)",
    icon: BellRing,
    about: "The ntfy topic your phone listens to: site-down alerts and the morning briefing go there.",
    field: "ntfy topic",
    placeholder: "a long topic only you know",
    tested: "Sent a test message. Check your phone.",
  },
  {
    setting: "healthchecks",
    title: "Briefing heartbeat (Healthchecks)",
    icon: HeartPulse,
    about:
      "The Healthchecks ping address told after each morning briefing is sent, so you hear when one is missed. Test checks the address only: a ping would tell Healthchecks a briefing went out.",
    field: "Ping address",
    placeholder: "https://hc-ping.com/…",
    tested: "The address is a Healthchecks ping address.",
  },
  {
    setting: "checker",
    title: "Uptime targets (checker's D1)",
    icon: Gauge,
    about:
      "The external checker's Cloudflare D1 read-only key and its ACCOUNT_ID/DATABASE_ID: the uptime targets' numbers are read with them.",
    field: "D1 read key",
    placeholder: "read-only key",
    tested: "Read the checker's counts once.",
  },
];

interface FormProps {
  kind: Kind;
  saved: boolean;
  busy: boolean;
  onSave: (value: string, checkerDb: string | null) => void;
  done: () => void;
}

// The input for a new value, opened from the setting's own page.
function AlertSettingForm({ kind, saved, busy, onSave, done }: FormProps) {
  const [value, setValue] = useState("");
  const [checkerDb, setCheckerDb] = useState("");
  const wanted = value.trim() !== "" && (kind.setting !== "checker" || checkerDb.trim() !== "");
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (!wanted) return;
        onSave(value.trim(), kind.setting === "checker" ? checkerDb.trim() : null);
        setValue(""); // never kept on the page after it is sent
        done();
      }}
    >
      <fieldset disabled={busy} className="contents">
        {kind.setting === "checker" && (
          <label>
            <span className={LABEL}>Checker id (ACCOUNT_ID/DATABASE_ID)</span>
            <input
              value={checkerDb}
              onChange={(event) => {
                setCheckerDb(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              maxLength={200}
              className={FIELD_MONO}
            />
          </label>
        )}
        <label>
          <span className={LABEL}>{kind.field}</span>
          <input
            type="password"
            value={value}
            onChange={(event) => {
              setValue(event.target.value);
            }}
            placeholder={kind.placeholder}
            autoComplete="off"
            spellCheck={false}
            maxLength={400}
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
  // Told when a setting's own page opens or closes (the tab around can hide its other cards meanwhile).
  onOpenChange?: (open: boolean) => void;
}

export function AlertKeysPanel({ canSign, onOpenChange }: Props) {
  const [keys, setKeys] = useState<AlertKeys | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<Record<AlertSetting, string | null>>({
    ntfy: null,
    healthchecks: null,
    checker: null,
  });

  useEffect(() => {
    let live = true;
    api.alertKeys().then(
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
      <p className="text-[13px] text-muted">The alert settings could not be loaded. Reload the page to try again.</p>
    ) : null;
  }

  function change(setting: AlertSetting, made: Promise<AlertKeys>) {
    setBusy(true);
    setError(null);
    setResults((now) => ({ ...now, [setting]: null }));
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
    api.testAlertKey(kind.setting).then(
      (answer) => {
        const said = answer.passed ? kind.tested : (PROBLEM[answer.verdict] ?? "The test did not work.");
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
    ? "Read-only here: the alert settings need the database."
    : !keys.vault
      ? "The vault's key was not found at start, so nothing can be saved."
      : !canSign
        ? "Set up your passkey first: the owner confirms each change."
        : null;
  return (
    <VaultShelf
      heading="Alerts"
      intro="Where Agent Zaaheen sends its phone alerts and morning briefing, and how it reads your uptime targets. Each value is locked in the vault; this page never shows one again."
      back="All alert settings"
      noun="value"
      kinds={KINDS}
      statusOf={(kind) => keys.settings.find((s) => s.setting === kind.setting)}
      why={why}
      busy={busy}
      error={error}
      resultOf={(kind) => results[kind.setting]}
      canTest={() => true}
      onTest={test}
      onRemove={(kind) => {
        change(
          kind.setting,
          withPasskeyIfNeeded(
            () => api.removeAlertKey(kind.setting),
            () => api.removeAlertKeyOptions(kind.setting),
            (credential) => api.removeAlertKey(kind.setting, credential),
          ),
        );
      }}
      form={(kind, saved, done) => (
        <AlertSettingForm
          kind={kind}
          saved={saved}
          busy={busy}
          done={done}
          onSave={(value, checkerDb) => {
            change(
              kind.setting,
              withPasskeyIfNeeded(
                () => api.saveAlertKey(kind.setting, value, checkerDb),
                () => api.alertKeyOptions(kind.setting, value, checkerDb),
                (credential) => api.saveAlertKey(kind.setting, value, checkerDb, credential),
              ),
            );
          }}
        />
      )}
      onOpenChange={onOpenChange}
    />
  );
}
