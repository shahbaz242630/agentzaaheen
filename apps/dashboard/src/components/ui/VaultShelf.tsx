import { type LucideIcon, TriangleAlert } from "lucide-react";
import { type ReactNode, useId, useState } from "react";

import { BUTTON, NOTE_PLAIN, NOTE_WARN } from "./controlStyles";
import { DetailBox, ReplaceOpens, SavedLine, keyStatus } from "./KeyDetail";
import { CardGrid, DetailPage, SlickCard } from "./SlickCard";

// A shelf of secrets sealed in the vault (the service keys, the alert settings): one card each with its
// status in words, and its own page, in place of the cards, with what it does, what is saved, and Replace,
// Test and Remove. The panel that uses it keeps every call and passkey step; this is only the layout.

export interface ShelfKind {
  setting: string;
  title: string;
  icon: LucideIcon;
  about: string;
}

export interface ShelfStatus {
  saved: boolean;
  ends_with: string | null;
  saved_at: string | null;
  from_credential: boolean;
  changed: boolean;
}

interface Props<K extends ShelfKind> {
  heading: string;
  intro: string;
  // The back button's words on a detail page ("All service keys").
  back: string;
  kinds: K[];
  statusOf: (kind: K) => ShelfStatus | undefined;
  // Why nothing can be changed here; null when the owner can change it.
  why: string | null;
  busy: boolean;
  error: string | null;
  resultOf: (kind: K) => string | null;
  canTest: (kind: K) => boolean;
  onTest: (kind: K) => void;
  onRemove: (kind: K) => void;
  // The input for a new value; call `done` once it is sent.
  form: (kind: K, saved: boolean, done: () => void) => ReactNode;
  // What is saved is a key, or a value ("A server credential was used for this ... over a value saved here").
  noun?: string;
  // Told when a detail page opens or closes, so the page around can hide its other cards meanwhile.
  onOpenChange?: ((open: boolean) => void) | undefined;
}

const RESTART = "Changed. Restart Agent Zaaheen to use it (self-host bundle: docker compose restart app).";

export function VaultShelf<K extends ShelfKind>({
  heading,
  intro,
  back,
  kinds,
  statusOf,
  why,
  busy,
  error,
  resultOf,
  canTest,
  onTest,
  onRemove,
  form,
  noun = "key",
  onOpenChange,
}: Props<K>) {
  const headingId = useId();
  const [openSetting, setOpenSetting] = useState<string | null>(null);
  const open = kinds.find((kind) => kind.setting === openSetting);

  function choose(setting: string | null) {
    setOpenSetting(setting);
    onOpenChange?.(setting !== null);
  }

  const problem = error !== null && (
    <p role="alert" className={`flex items-start gap-2 ${NOTE_WARN}`}>
      <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
      <span>{error}</span>
    </p>
  );

  if (open !== undefined) {
    const status = statusOf(open);
    const saved = status?.saved === true;
    const Icon = open.icon;
    const result = resultOf(open);
    return (
      <DetailPage
        back={back}
        onBack={() => {
          choose(null);
        }}
        icon={<Icon className="size-5" strokeWidth={1.8} />}
        title={open.title}
        subtitle={keyStatus(saved, status?.changed === true).status}
      >
        <DetailBox title="What it does">
          <p>{open.about}</p>
        </DetailBox>
        <DetailBox title={noun === "key" ? "Saved key" : "Saved value"}>
          {saved ? (
            <SavedLine endsWith={status.ends_with} savedAt={status.saved_at} />
          ) : (
            <p>Nothing saved yet.</p>
          )}
          {status?.from_credential === true && (
            <p className={NOTE_PLAIN}>
              A server credential was used for this when Agent Zaaheen started, and it wins over a {noun} saved here.
              Remove the credential to use this one.
            </p>
          )}
          {status?.changed === true && <p className={NOTE_WARN}>{RESTART}</p>}
          {why !== null ? (
            <p className="text-muted">{why}</p>
          ) : (
            <ReplaceOpens
              saved={saved}
              actions={
                saved && (
                  <>
                    {canTest(open) && (
                      <button
                        type="button"
                        className={BUTTON}
                        disabled={busy}
                        onClick={() => {
                          onTest(open);
                        }}
                      >
                        Test
                      </button>
                    )}
                    <button
                      type="button"
                      className={BUTTON}
                      disabled={busy}
                      onClick={() => {
                        onRemove(open);
                      }}
                    >
                      Remove
                    </button>
                  </>
                )
              }
            >
              {(done) => form(open, saved, done)}
            </ReplaceOpens>
          )}
          {result !== null && <p role="status">{result}</p>}
        </DetailBox>
        {problem}
      </DetailPage>
    );
  }

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-2.5">
      <div>
        <h2 id={headingId} className="text-[15px] font-semibold tracking-[-0.015em] text-ink">
          {heading}
        </h2>
        <p className="max-w-[80ch] text-[13px] text-muted">{intro}</p>
      </div>
      {why !== null && <p className="text-[13px] text-muted">{why}</p>}
      <CardGrid label={heading}>
        {kinds.map((kind) => {
          const status = statusOf(kind);
          const look = keyStatus(status?.saved === true, status?.changed === true);
          const Icon = kind.icon;
          return (
            <SlickCard
              key={kind.setting}
              icon={<Icon className="size-4" strokeWidth={1.8} />}
              title={kind.title}
              status={look.status}
              tone={look.tone}
              onOpen={() => {
                choose(kind.setting);
              }}
            />
          );
        })}
      </CardGrid>
      {problem}
    </section>
  );
}
