// Step 4: the five areas a business connects. Each opens in this same place and comes back here with its tick.
import { Activity, Check, ChevronRight, CodeXml, CreditCard, type LucideIcon, Mail, PenLine, Plug } from "lucide-react";
import { useState } from "react";

import { FOCUS_RING } from "../../../dashboard/src/components/ui/controlStyles";
import type { Pillar } from "./setupApi";
import { Connector } from "./SetupConnector";
import { type Act, Body, Foot } from "./SetupFrame";

const ICON: Record<string, LucideIcon> = {
  communication: Mail,
  monitoring: Activity,
  code: CodeXml,
  content: PenLine,
  payments: CreditCard,
};
const nameOf = (pillar: Pillar) => pillar.options.find((one) => one.id === pillar.connected)?.name ?? pillar.connected;

interface Props {
  pillars: readonly Pillar[];
  back: boolean;
  busy: string | null; // the step being done
  problem: string | null;
  onBack: () => void;
  onOpen: () => void; // another view: an old problem goes
  onConnect: (pillar: string, option: string) => Promise<boolean>;
  onRest: () => void;
  onFinish: () => void;
}

export function Pillars({ pillars, back, busy, problem, onBack, onOpen, onConnect, onRest, onFinish }: Props) {
  const [open, setOpen] = useState<string | null>(null);
  const [came, setCame] = useState(back); // back from one area
  const shown = pillars.find((one) => one.id === open);
  const left = pillars.filter((one) => one.connected === null);
  const next = left[0];

  const show = (id: string | null) => {
    onOpen();
    setCame(id === null);
    setOpen(id);
  };
  if (shown !== undefined) {
    return (
      <Connector
        key={shown.id}
        pillar={shown}
        icon={ICON[shown.id] ?? Plug}
        busy={busy !== null}
        problem={problem}
        onBack={() => {
          show(null);
        }}
        onConnect={async (option) => {
          if (option === shown.connected || (await onConnect(shown.id, option))) show(null);
        }}
      />
    );
  }

  const all = next === undefined;
  const main: Act = all
    ? { label: busy === "finish" ? "Opening your dashboard…" : "Open the dashboard", busy: busy === "finish", onClick: onFinish }
    : {
        label: `Connect ${next.name}`,
        onClick: () => {
          show(next.id);
        },
      };
  const rest: Act | undefined = all
    ? undefined
    : { label: busy === "rest" ? "Connecting…" : left.length === pillars.length ? "Connect all for me" : "Connect the rest for me", busy: busy === "rest", onClick: onRest };
  return (
    <>
      <Body
        key={all ? "all" : "some"}
        title={all ? "Everything is connected" : "Connect the five areas of your business"}
        lead={
          all
            ? "Your team is ready. The dashboard shows what is connected and what the agents do."
            : "One service for each area is enough. You can add more later."
        }
        back={came}
        explain={[
          "These connections are samples with made-up data. No account of yours is touched.",
          "Your agents really work with the sample emails and the sample website. The other areas show sample numbers.",
          "In your own install, you sign in to the service or paste a read-only key once.",
        ]}
      >
        <ul className="divide-y divide-line rounded-lg border border-line bg-panel shadow-panel">
          {pillars.map((one) => {
            const Icon = ICON[one.id] ?? Plug;
            const done = one.connected !== null;
            return (
              <li key={one.id}>
                <button
                  type="button"
                  aria-disabled={busy !== null}
                  className={`group flex w-full items-center gap-3.5 rounded-lg px-4 py-3 text-left transition-colors hover:bg-tile-hover ${FOCUS_RING}`}
                  onClick={() => {
                    if (busy === null) show(one.id);
                  }}
                >
                  <span className={`grid size-[34px] shrink-0 place-items-center rounded-[7px] transition-colors ${done ? "bg-ok-soft text-ok" : "bg-brand-soft text-brand"}`} aria-hidden="true">
                    <Icon className="size-[18px]" strokeWidth={1.8} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-[14px] font-medium text-ink">{one.name}</span>
                    <span className="block text-[12.5px] text-muted">
                      {done ? `${nameOf(one) ?? ""}, sample` : one.options.map((option) => option.name).join(", ")}
                    </span>
                  </span>
                  {done ? (
                    <span className="flex items-center gap-1.5 text-[12.5px] font-medium text-ok">
                      <span className="setup-land grid size-6 place-items-center rounded-full border border-ok-line bg-ok-soft">
                        <Check className="size-3.5" strokeWidth={2.6} aria-hidden="true" />
                      </span>
                      <span className="max-[519.98px]:sr-only">Sample connected</span>
                    </span>
                  ) : (
                    <span className="text-[12.5px] text-muted max-[519.98px]:sr-only">Not connected yet</span>
                  )}
                  <ChevronRight className="size-4 shrink-0 text-muted transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
                </button>
              </li>
            );
          })}
        </ul>
      </Body>
      <Foot back={onBack} locked={busy !== null} problem={problem} main={main} other={rest} />
    </>
  );
}
