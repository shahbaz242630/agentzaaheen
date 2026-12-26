// One area: choose a service, read how it is connected for real, connect the sample.
import type { LucideIcon } from "lucide-react";
import { useState } from "react";

import { MODE_CHIP } from "../../../dashboard/src/components/ui/controlStyles";
import type { Pillar } from "./setupApi";
import { Body, Foot } from "./SetupFrame";
import { useCalm } from "./useCalm";

const PAUSE_MS = 900; // a connection that is there in no time looks like nothing happened

interface Props {
  pillar: Pillar;
  icon: LucideIcon;
  busy: boolean;
  problem: string | null;
  onBack: () => void;
  onConnect: (option: string) => Promise<void>;
}

export function Connector({ pillar, icon: Icon, busy, problem, onBack, onConnect }: Props) {
  const calm = useCalm();
  const [picked, setPicked] = useState(pillar.connected ?? pillar.options[0]?.id ?? "");
  const [waiting, setWaiting] = useState(false);
  const option = pillar.options.find((one) => one.id === picked);
  const name = option?.name ?? pillar.name;
  const same = pillar.connected === picked;
  const going = waiting || busy;

  async function connect() {
    setWaiting(true);
    if (!same && !calm) await new Promise((resolve) => setTimeout(resolve, PAUSE_MS));
    await onConnect(picked);
    setWaiting(false);
  }

  return (
    <>
      <Body
        title={`Connect ${pillar.name}`}
        lead={pillar.what}
        explain={[
          `Here a click connects a sample ${name} with made-up data.`,
          pillar.works_here ? "Your agents really work with this sample in the demo." : "It shows sample numbers in the demo. No agent works with them here.",
          "This page never asks for a password or a key.",
        ]}
      >
        {pillar.options.length > 1 && (
          <fieldset className="mb-4">
            <legend className="mb-2 text-[13.5px] font-semibold text-ink">Choose one</legend>
            <div className="flex flex-wrap gap-2">
              {pillar.options.map((one) => (
                <label key={one.id} className={`${MODE_CHIP} min-h-10 cursor-pointer px-4`}>
                  <input
                    type="radio"
                    name="option"
                    className="sr-only"
                    checked={picked === one.id}
                    disabled={going}
                    onChange={() => {
                      setPicked(one.id);
                    }}
                  />
                  {one.name}
                </label>
              ))}
            </div>
          </fieldset>
        )}
        <section key={picked} className="setup-rise rounded-lg border border-line bg-panel p-4 shadow-panel">
          <div className="flex items-center gap-3">
            <span className="grid size-[34px] shrink-0 place-items-center rounded-[7px] bg-brand-soft text-brand" aria-hidden="true">
              <Icon className="size-[18px]" strokeWidth={1.8} />
            </span>
            <div>
              <h2 className="text-[14.5px] font-semibold text-ink">{name}</h2>
              <p className="text-[13px] text-body">{option?.what}</p>
            </div>
          </div>
          <h3 className="mt-4 text-[13px] font-medium text-ink">How you do it in your own install</h3>
          <ol className="mt-2 space-y-2">
            {option?.guide.map((line, n) => (
              <li key={line} className="flex gap-3 text-[13.5px] text-body">
                <span className="figure grid size-[22px] shrink-0 place-items-center rounded-full border border-line-strong text-[11.5px] text-ink">
                  {n + 1}
                </span>
                {line}
              </li>
            ))}
          </ol>
        </section>
      </Body>
      <Foot
        back={onBack}
        locked={going}
        problem={problem}
        main={{
          label: same ? `Keep ${name}` : waiting ? `Connecting ${name}…` : `Connect sample ${name}`,
          busy: waiting && !same,
          off: option === undefined,
          onClick: () => void connect(),
        }}
      />
    </>
  );
}
