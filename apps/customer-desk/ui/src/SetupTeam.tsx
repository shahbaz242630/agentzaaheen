// Step 3: the scout's report. The judge chooses the agents and approves.
import { FileText } from "lucide-react";
import { useState } from "react";

import { AgentIcon } from "../../../dashboard/src/components/agentIcons";
import { BADGE } from "../../../dashboard/src/components/ui/controlStyles";
import type { SetupState } from "./setupApi";
import { Body, Foot } from "./SetupFrame";
import { roleOf } from "./setupRoles";

const LABEL: Record<string, string> = { being_built: "In progress", planned: "Coming next" };
const count = (n: number) => `${n} ${n === 1 ? "agent" : "agents"}`;

interface Props {
  setup: SetupState;
  back: boolean;
  busy: boolean;
  problem: string | null;
  onBack: () => void;
  onApprove: (areas: string[]) => void;
}

export function Team({ setup, back, busy, problem, onBack, onApprove }: Props) {
  const { team, suggested, scout } = setup;
  const [chosen, setChosen] = useState(() => team.filter((one) => one.on).map((one) => one.area));
  const dropped =
    scout.dropped === 0
      ? "Every quote below was found in the file by our code, word for word."
      : `Every quote below was found in the file, word for word. ${scout.dropped === 1 ? "One statement was" : `${scout.dropped} statements were`} thrown away because the words were not there.`;
  return (
    <>
      <Body
        title="The scout suggests this team"
        lead={scout.about ?? "Choose the agents you want. You can change this later."}
        back={back}
        explain={[
          dropped,
          "An agent starts only after you approve it here. You can switch it off again later.",
          "These agents really work in this demo: they read, compare and write.",
        ]}
      >
        <fieldset>
          <legend className="sr-only">Agents for your team</legend>
          <div className="grid gap-3 min-[720px]:grid-cols-2">
            {team.map((one) => (
              <label
                key={one.area}
                className="flex cursor-pointer gap-3 rounded-lg border border-line-strong bg-panel p-4 shadow-panel transition-colors hover:border-muted has-checked:border-brand has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-brand"
              >
                <AgentIcon roleId={roleOf(one.area)} />
                <span className="min-w-0 flex-1">
                  <span className="block text-[14px] font-semibold text-ink">{one.agent}</span>
                  <span className="block text-[13px] text-body">{one.what}</span>
                  <Why reason={one.reason} quote={one.quote} file={one.file} />
                </span>
                <input
                  type="checkbox"
                  className="mt-0.5 size-[18px] shrink-0 cursor-pointer accent-brand outline-none"
                  checked={chosen.includes(one.area)}
                  onChange={(event) => {
                    const on = event.target.checked;
                    setChosen((before) => (on ? [...before, one.area] : before.filter((area) => area !== one.area)));
                  }}
                />
              </label>
            ))}
          </div>
        </fieldset>
        {suggested.length > 0 && (
          <section className="mt-6">
            <h2 className="text-[13.5px] font-semibold text-ink">Also found, but not part of this demo</h2>
            <ul className="mt-2 divide-y divide-line border-y border-line">
              {suggested.map((one) => (
                <li key={one.area} className="py-3">
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="text-[13.5px] font-medium text-ink">{one.name}</span>
                    <span className={BADGE}>{LABEL[one.label] ?? one.label}</span>
                  </span>
                  <Why reason={one.reason} quote={one.quote} file={one.file} />
                </li>
              ))}
            </ul>
          </section>
        )}
      </Body>
      <Foot
        back={onBack}
        locked={busy}
        problem={problem}
        main={{
          label: busy ? "Approving…" : chosen.length === 0 ? "Choose at least one agent" : `Approve ${count(chosen.length)}`,
          busy,
          off: chosen.length === 0,
          onClick: () => {
            onApprove(team.map((one) => one.area).filter((area) => chosen.includes(area)));
          },
        }}
      />
    </>
  );
}

function Why({ reason, quote, file }: { reason: string | null; quote: string | null; file: string | null }) {
  return (
    <>
      {reason !== null && (
        <span className="mt-2 block text-[13px] text-ink">
          <span className="font-medium">Why:</span> {reason}
        </span>
      )}
      {quote !== null && (
        <span className="mt-1.5 block text-[12.5px] text-body">
          “{quote}”
          {file !== null && (
            <span className="mt-0.5 flex items-center gap-1 font-mono text-[11.5px] text-muted">
              <FileText className="size-3 shrink-0" aria-hidden="true" />
              <span className="sr-only">From </span>
              <span className="min-w-0 truncate">{file}</span>
            </span>
          )}
        </span>
      )}
    </>
  );
}
