// Customize -> Settings -> Site address (ADR-042 §8): one https address the dashboard is also reached at,
// through the owner's own tunnel or reverse proxy (Cloudflare Tunnel with Cloudflare Access in front is the
// recommended gate). Localhost keeps working too. Each passkey works only at the address it was made at, so
// the panel says plainly: sign in at the site address with a passkey made there. Setting, changing or
// clearing it is the owner's alone, confirmed with their own passkey; the server checks the address again.
import { Globe, ScanFace, ShieldCheck, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type SiteAddress } from "../api";
import { ago } from "../format";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { BUTTON, BUTTON_PRIMARY, FIELD_MONO, LABEL, NOTE_PLAIN, NOTE_WARN } from "./ui/controlStyles";
import { KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

// What each refusal means, in plain words.
const PROBLEM: Record<string, string> = {
  "site.not_https": "The address must start with https:// (your tunnel or proxy gives it a certificate).",
  "site.has_path": "Only the address itself, like https://team.example.com, with nothing after the name.",
  "site.has_user": "The address can't hold a user name or password.",
  "site.bad_host": "That isn't a usable web address. Use a full name, like https://team.example.com.",
  "site.ip_address": "Passkeys need a name, not a number. Use a name like https://team.example.com.",
  "site.local_name": "That name only works on the machine itself. Use your public name, like https://team.example.com.",
  "site.bad_port": "The port must be a number from 1 to 65535, or left out.",
  "site.too_long": "That address is too long.",
  "site.not_allowed": "Only the owner can change the site address, with their own passkey.",
  "site.passkey_failed": "Your passkey did not confirm it, so nothing changed. Please try again.",
  "site.read_only": "The site address needs the database and sign-in. Start the dashboard with --switches.",
  "settings.store_unavailable": "The database did not answer. Try again in a moment.",
};

function explain(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code !== null ? PROBLEM[code] : undefined) ?? notDone(code);
}

// The host name a site address names, for the plain words below it (the server checked the address).
export function hostOf(address: string): string {
  try {
    return new URL(address).hostname;
  } catch {
    return address;
  }
}

// Whether this page is open on the machine the dashboard runs on (localhost), as the server saw it. Where it is
// open elsewhere (a server reached through its site address) the words say "the machine it runs on".
export function openedLocally(openedAt: string): boolean {
  const name = hostOf(openedAt).replace(/^\[|\]$/g, "");
  return name === "localhost" || name === "::1" || name.startsWith("127.");
}

interface Props {
  canSign: boolean;
}

export function SiteAddressPanel({ canSign }: Props) {
  const [site, setSite] = useState<SiteAddress | null>(null);
  const [failed, setFailed] = useState(false);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api.siteAddress().then(
      (found) => {
        if (!live) return;
        setSite(found);
        setTyped(found.address ?? "");
      },
      () => {
        if (live) setFailed(true);
      },
    );
    return () => {
      live = false;
    };
  }, []);

  if (site === null) {
    return failed ? (
      <p className="text-[13px] text-muted">The site address could not be loaded. Reload the page to try again.</p>
    ) : null;
  }

  function save(address: string) {
    setBusy(true);
    setError(null);
    withPasskeyIfNeeded(
      () => api.saveSiteAddress(address),
      () => api.siteAddressOptions(address),
      (credential) => api.saveSiteAddress(address, credential),
    ).then(
      (saved) => {
        setSite(saved);
        setTyped(saved.address ?? "");
        setBusy(false);
      },
      (failure: unknown) => {
        setError(explain(failure));
        setBusy(false);
      },
    );
  }

  const editable = site.switches && canSign;
  const trimmed = typed.trim();
  const changed = trimmed !== (site.address ?? "");
  const host = site.address === null ? null : hostOf(site.address);

  return (
    <Panel title={<KeyTitle icon={Globe}>Site address</KeyTitle>} bodyClassName="flex flex-col gap-3 p-4">
      {host !== null ? (
        <p className={NOTE_PLAIN}>
          <ShieldCheck className="mr-1 inline size-4 text-ok" aria-hidden="true" />
          The dashboard answers at <strong className="font-mono">{site.address}</strong>
          {site.changed_at !== null ? `, saved ${ago(site.changed_at)}` : ""}. Sign in there with a passkey made
          there.
        </p>
      ) : (
        <p className="text-[13px] text-body">
          {openedLocally(site.opened_at)
            ? "No site address yet: the dashboard opens only on this computer."
            : `No site address saved: you opened it at ${hostOf(site.opened_at)}.`}{" "}
          To use it from anywhere, save its https address here.
        </p>
      )}
      <details className="text-[12.5px] text-muted">
        <summary className="cursor-pointer text-body">How the site address works</summary>
        <div className="mt-2 flex flex-col gap-2">
          <p>
            Out of the box the dashboard opens only on the machine it runs on, at localhost. To use it from elsewhere
            (a server that runs all day, or a team), put your own tunnel or reverse proxy in front of it, then save
            its https address here. Localhost keeps working too. We strongly advise a sign-in gate in front, such as
            Cloudflare Access.
          </p>
          <p>
            Passkeys belong to one address: a passkey made at localhost doesn&apos;t work at the site address, and
            one made there doesn&apos;t work at localhost.
          </p>
          {host !== null && (
            <p>
              Locked out of {host}? On the machine the dashboard runs on, restart it with{" "}
              <code className="font-mono">--recover-owner --keep-other-passkeys</code>, open {site.address}, type
              the code it printed, and confirm with your device. Your other passkeys keep working. More passkeys for{" "}
              {host}: Your passkeys, once signed in there.
            </p>
          )}
        </div>
      </details>
      {!site.switches ? (
        <p className="text-[13px] text-muted">
          Read-only here: the site address needs the database, with sign-in on.
        </p>
      ) : (
        !canSign && <p className="text-[13px] text-muted">Set up your passkey first: the owner confirms the change.</p>
      )}
      <form
        className="flex flex-col gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (editable && changed && trimmed !== "") save(trimmed);
        }}
      >
        <fieldset disabled={!editable || busy} className="contents">
          <label>
            <span className={LABEL}>Site address</span>
            <input
              value={typed}
              onChange={(event) => {
                setTyped(event.target.value);
              }}
              placeholder="https://team.example.com"
              autoComplete="off"
              spellCheck={false}
              maxLength={300}
              className={FIELD_MONO}
            />
          </label>
          <div className="flex flex-wrap items-center gap-3">
            <button type="submit" disabled={!changed || trimmed === ""} className={BUTTON_PRIMARY}>
              <ScanFace className="size-4" aria-hidden="true" />
              Save site address
            </button>
            {site.address !== null && (
              <button
                type="button"
                className={BUTTON}
                onClick={() => {
                  save("");
                }}
              >
                Remove the site address
              </button>
            )}
          </div>
        </fieldset>
      </form>
      {error !== null && (
        <p role="alert" className={`flex items-start gap-2 ${NOTE_WARN}`}>
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
          <span>{error}</span>
        </p>
      )}
    </Panel>
  );
}
