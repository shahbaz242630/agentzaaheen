// "Import N keys into the vault" (F21 slice 7): the keys the dashboard was started with (environment variables
// named by its flags) move into the vault with one Windows Hello touch. The server reads each key itself; this
// page only ever sees the variable's name. Each key is tested exactly like a pasted one before it is saved.
import { CircleCheck, CircleX, Import, ShieldQuestion, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { api, type ConnectionsPage, type ImportOffer, type ImportPage, type ImportResult } from "../api";
import { withPasskeyIfNeeded } from "../passkey";
import { BUTTON_PRIMARY, NOTE_ALERT, NOTE_PLAIN } from "./ui/controlStyles";
import { KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

interface Props {
  canSign: boolean;
  onPage: (page: ConnectionsPage) => void;
  // What went wrong, in plain words (the Connectors tab's own words for `connect.*` codes).
  said: (failure: unknown) => string;
}

function keys(count: number): string {
  return count === 1 ? "1 key" : `${String(count)} keys`;
}

// The banner shows only while there is something to import (or the result of an import to read).
export function ImportBanner({ canSign, onPage, said }: Props) {
  const [found, setFound] = useState<ImportPage | null>(null);
  const [word, setWord] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);

  useEffect(() => {
    let live = true;
    api.importOffers().then(
      (page) => {
        if (live) setFound(page);
      },
      () => {
        // No banner: the Connectors grid still works, and a key can be connected one by one.
      },
    );
    return () => {
      live = false;
    };
  }, []);

  const ready: ImportOffer[] = found?.available ? found.offers.filter((offer) => offer.state === "ready") : [];
  if (ready.length === 0 && result === null) return null;
  // Keys that need the owner's word: no write probe at all, or probes plus the word (Stripe).
  const unproven = ready.filter((offer) => offer.write_proof === "unavailable" || offer.attest_required === true);
  const worded = unproven.every((offer) => word.has(offer.id));

  function start() {
    const attest = [...word];
    setBusy(true);
    setProblem(null);
    withPasskeyIfNeeded(
      () => api.importKeys(attest),
      () => api.importOptions(attest),
      (credential) => api.importKeys(attest, credential),
    ).then(
      (answer) => {
        setResult(answer);
        onPage(answer.page);
        setWord(new Set());
        setBusy(false);
        api.importOffers().then(setFound, () => {
          setFound(null);
        });
      },
      (failure: unknown) => {
        setProblem(said(failure));
        setBusy(false);
      },
    );
  }

  return (
    <Panel title={<KeyTitle icon={Import}>{`Import ${keys(ready.length)} into the vault`}</KeyTitle>}>
      <div className="flex flex-col gap-3">
        {ready.length > 0 && (
          <>
            <p className="max-w-[70ch] text-[13px] text-body">
              The dashboard was started with these keys in environment variables. Move them into the vault with one
              Windows Hello touch: each is tested first, exactly like a pasted key, and saved only if it can read and
              cannot change anything. The keys never pass through this page.
            </p>
            <ul aria-label="Keys to import" className="flex flex-col gap-2">
              {ready.map((offer) => (
                <li key={offer.id} className="flex flex-col gap-1 text-[13px] text-ink">
                  <span>
                    {offer.display_name} for {offer.name} <span className="text-muted">(from {offer.source})</span>
                  </span>
                  {(offer.write_proof === "unavailable" || offer.attest_required === true) && (
                    <label className="flex items-start gap-2 text-body">
                      <input
                        type="checkbox"
                        checked={word.has(offer.id)}
                        disabled={busy}
                        onChange={(event) => {
                          const next = new Set(word);
                          if (event.target.checked) next.add(offer.id);
                          else next.delete(offer.id);
                          setWord(next);
                        }}
                      />
                      <span>
                        <ShieldQuestion className="mr-1 inline size-4 text-warn" aria-hidden="true" />
                        {offer.attest_required === true
                          ? `I made the ${offer.display_name} key with Read permissions only, and no Write permission anywhere.`
                          : `I made the ${offer.display_name} key with only the read permissions listed`}
                        {offer.attest_required === true
                          ? ""
                          : offer.unverified_reason !== null
                            ? ` (${offer.display_name} can't be tested: ${offer.unverified_reason.replace(/\.$/, "")}).`
                            : "."}
                      </span>
                    </label>
                  )}
                </li>
              ))}
            </ul>
            {canSign ? (
              <div>
                <button type="button" disabled={busy || !worded} onClick={start} className={BUTTON_PRIMARY}>
                  <Import className="size-4" aria-hidden="true" />
                  {`Import ${keys(ready.length)}`}
                </button>
              </div>
            ) : (
              <p className="text-[13px] text-muted">Set up your passkey first (Passkeys tab): keys are saved with Windows Hello.</p>
            )}
          </>
        )}
        {problem !== null && (
          <p role="alert" className={`flex items-start gap-2 ${NOTE_ALERT}`}>
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
            {problem}
          </p>
        )}
        {result !== null && (
          <div role="status" className={`flex flex-col gap-1.5 ${NOTE_PLAIN}`}>
            <p>{`${keys(result.imported)} imported, ${keys(result.refused)} not imported.`}</p>
            <ul aria-label="What the import did" className="flex flex-col gap-1">
              {result.lines.map((line) => (
                <li key={`${line.slug}/${line.connector}`} className="flex items-start gap-2">
                  {line.imported ? (
                    <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
                  ) : (
                    <CircleX className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
                  )}
                  <span>
                    {line.display_name} for {line.slug}: {line.imported ? "imported." : `not imported. ${line.says}`}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Panel>
  );
}
