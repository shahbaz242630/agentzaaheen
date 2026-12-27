// One area: choose a service, read how it is connected for real, connect the sample.
import type { LucideIcon } from "lucide-react";
import { useState } from "react";

import { MODE_CHIP } from "../../../dashboard/src/components/ui/controlStyles";
import type { Pillar } from "./setupApi";
import { Body, Foot } from "./SetupFrame";
import { Connected, Thin, Thing } from "./SetupParts";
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
        icon={Icon}
        title={`Connect ${pillar.name}`}
        note="Sample connection"
        lead={pillar.what}
        explain={[
          option?.soon === true
            ? `Our product cannot connect ${name} yet: it comes next. Here you see a sample with made-up data.`
            : `Here a click connects a sample ${name} with made-up data.`,
          pillar.works_here ? "Your agents really work with this sample in the demo." : "It shows sample numbers in the demo. No agent works with them here.",
          "This page never asks for a password or a key.",
        ]}
      >
        {pillar.options.length > 1 && (
          <fieldset className="setup-choose">
            <legend className="mb-2 text-[14px] font-semibold text-ink">Choose one</legend>
            <div className="flex flex-wrap gap-2">
              {pillar.options.map((one) => (
                <label key={one.id} className={`${MODE_CHIP} min-h-9 cursor-pointer px-3.5 max-[859.98px]:min-h-11`}>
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
                  {one.soon && <span className="ml-1.5 text-[12px] text-muted">Coming next</span>}
                </label>
              ))}
            </div>
          </fieldset>
        )}
        <Thing
          icon={Icon}
          name={<h2 className="truncate">{name}</h2>}
          text={option?.what}
          state={
            same ? <Connected still /> : waiting ? <span className="text-[13px] text-muted max-[519.98px]:sr-only">Connecting…</span> : undefined
          }
          line={<Thin done={same || waiting ? 1 : 0} going={!same} className={waiting && !calm ? "setup-connects" : "duration-200 ease-out-soft"} />}
        >
          <div key={picked} className="setup-rise px-4 pt-3.5">
            <h3 className="text-[13px] font-semibold text-ink">{option?.soon === true ? "How it will work in your own install" : "How you do it in your own install"}</h3>
            <ol className="mt-2.5">
              {option?.guide.map((line, n) => (
                <li key={line} className={`relative flex setup-do gap-3 text-[14px] text-body ${n + 1 < option.guide.length ? "setup-wire" : ""}`}>
                  <span className="tabular grid size-6 shrink-0 place-items-center rounded-full bg-raised text-[13px] text-ink">{n + 1}</span>
                  <span className="pt-px">{line}</span>
                </li>
              ))}
            </ol>
          </div>
        </Thing>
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
