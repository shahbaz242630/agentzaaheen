// The Customize page's Keys tab (Chairman, 20 Dec): every key is a card with its icon, its name and its
// status in words ("Saved", "Not saved", "Not needed now"). Clicking one opens its own page in place of
// the cards, holding what it does, what is saved, and Replace (which opens the input). While one key's page
// is open, the other cards are hidden. The calls and Windows Hello steps stay with each key's own panel.
import { Cpu, KeyRound, Server } from "lucide-react";
import { useState } from "react";

import type { ClaudeKeyStatus, ModelKeyStatus, ServerTokenStatus } from "../api";
import { CLAUDE_KEY_TITLE, ClaudeKeyPanel, claudeKeyStatus } from "./ClaudeKeyPanel";
import { MODEL_KEY_TITLE, ModelKeyPanel, modelKeyStatus } from "./ModelKeyPanel";
import { SERVER_TOKEN_TITLE, ServerTokenPanel, serverTokenStatus } from "./ServerTokenPanel";
import { ServiceKeysPanel } from "./ServiceKeysPanel";
import { CardGrid, SlickCard } from "./ui/SlickCard";

type Open = "claude" | "token" | "model" | "service" | null;

interface Props {
  claudeKey: ClaudeKeyStatus | null;
  serverToken: ServerTokenStatus | null;
  modelKey: ModelKeyStatus | null;
  canSign: boolean;
  busy: boolean;
  onSaveClaudeKey: (key: string) => void;
  onSaveServerToken: (clientId: string, clientSecret: string) => void;
  onSaveModelKey: (key: string) => void;
}

export function KeysTab({
  claudeKey,
  serverToken,
  modelKey,
  canSign,
  busy,
  onSaveClaudeKey,
  onSaveServerToken,
  onSaveModelKey,
}: Props) {
  const [open, setOpen] = useState<Open>(null);
  const back = () => {
    setOpen(null);
  };
  const claude = claudeKey?.switches === true ? claudeKey : null;
  const token = serverToken?.switches === true ? serverToken : null;
  const model = modelKey?.switches === true ? modelKey : null;

  const detail =
    open === "claude" && claude !== null ? (
      <ClaudeKeyPanel status={claude} canSign={canSign} busy={busy} onSave={onSaveClaudeKey} onBack={back} />
    ) : open === "token" && token !== null ? (
      <ServerTokenPanel status={token} canSign={canSign} busy={busy} onSave={onSaveServerToken} onBack={back} />
    ) : open === "model" && model !== null ? (
      <ModelKeyPanel status={model} canSign={canSign} busy={busy} onSave={onSaveModelKey} onBack={back} />
    ) : null;

  const cards = [
    claude !== null && { id: "claude" as const, icon: KeyRound, title: CLAUDE_KEY_TITLE, look: claudeKeyStatus(claude) },
    model !== null && { id: "model" as const, icon: Cpu, title: MODEL_KEY_TITLE, look: modelKeyStatus(model) },
    token !== null && { id: "token" as const, icon: Server, title: SERVER_TOKEN_TITLE, look: serverTokenStatus(token) },
  ].filter((card) => card !== false);

  // The service keys stay mounted under a model key's page (hidden), so they are not loaded again on Back.
  return (
    <div>
      {detail}
      <div hidden={detail !== null}>
        <div className="flex flex-col gap-5">
          {open !== "service" && cards.length > 0 && (
            <section aria-labelledby="keys-models" className="flex flex-col gap-2.5">
              <div>
                <h2 id="keys-models" className="text-[15px] font-semibold tracking-[-0.015em] text-ink">
                  Model keys
                </h2>
                <p className="max-w-[80ch] text-[13px] text-muted">
                  The keys the agents call their models with. Each is sealed in the vault; this page never shows one again.
                </p>
              </div>
              <CardGrid label="Model keys">
                {cards.map(({ id, icon: Icon, title, look }) => (
                  <SlickCard
                    key={id}
                    icon={<Icon className="size-4" strokeWidth={1.8} />}
                    title={title}
                    status={look.status}
                    tone={look.tone}
                    onOpen={() => {
                      setOpen(id);
                    }}
                  />
                ))}
              </CardGrid>
            </section>
          )}
          <ServiceKeysPanel
            canSign={canSign}
            onOpenChange={(opened) => {
              setOpen(opened ? "service" : null);
            }}
          />
        </div>
      </div>
    </div>
  );
}
