// Step 3: the scout's report. The judge chooses the agents and approves.
import { FileText, UsersRound } from "lucide-react";
import { useState } from "react";

import { agentIcon } from "../../../dashboard/src/components/agentIcons";
import type { SetupState } from "./setupApi";
import { Body, Foot } from "./SetupFrame";
import { Pic } from "./SetupParts";
import { roleOf } from "./setupRoles";

const LABEL: Record<string, string> = { being_built: "In progress", planned: "Coming next" };
// Who, why and the box stand under each other in every row.
const ROW = "grid grid-cols-[32px_minmax(0,1fr)_18px] gap-x-3 gap-y-1.5 px-4 py-2.5 min-[700px]:grid-cols-[32px_minmax(0,1fr)_minmax(0,1.12fr)_18px]";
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
  const scouted = scout.state === "done";
  const dropped =
    scout.dropped === 0
      ? "Every quote here was found in the file by our code, word for word."
      : `Every quote here was found in the file, word for word. ${scout.dropped === 1 ? "One statement was" : `${scout.dropped} statements were`} thrown away because the words were not there.`;
  return (
    <>
      <Body
        icon={UsersRound}
        title={scouted ? "The scout suggests this team" : "Choose your team"}
        note={`${chosen.length} of ${team.length} chosen`}
        lead={scout.about ?? "Choose the agents you want. You can change this later."}
        from={back ? "back" : "next"}
        explain={[
          scouted ? dropped : "The scout did not finish, so nothing here is its advice. You choose.",
          "An agent starts only after you approve it here. You can switch it off again later.",
          "These agents really work in this demo: they read, compare and write.",
        ]}
      >
        <fieldset>
          <legend className="sr-only">Agents for your team</legend>
          <div className="divide-y divide-line overflow-hidden rounded-[10px] border border-line">
            {team.map((one, n) => (
              <label
                key={one.area}
                className={`${ROW} cursor-pointer transition-colors hover:bg-tile-hover has-focus-visible:outline-2 has-focus-visible:-outline-offset-2 has-focus-visible:outline-brand ${back ? "" : "setup-rise"}`}
                style={{ animationDelay: `${n * 50}ms` }}
              >
                <Pic icon={agentIcon(roleOf(one.area))} />
                <span className="min-w-0">
                  <span className="block text-[14px] font-semibold text-ink">{one.agent}</span>
                  <span className="block text-[13px] text-body">{one.what}</span>
                </span>
                <Why reason={one.reason} quote={one.quote} file={one.file} />
                <input
                  type="checkbox"
                  className="col-start-3 row-start-1 mt-0.5 size-[17px] cursor-pointer justify-self-end accent-brand outline-none min-[700px]:col-start-4"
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
          <section className="mt-5">
            <h2 className="text-[14px] font-semibold text-ink">Also found, but not part of this demo</h2>
            <ul className="mt-2 divide-y divide-line rounded-[10px] border border-line">
              {suggested.map((one) => (
                <li key={one.area} className={ROW}>
                  <Pic icon={agentIcon(roleOf(one.area))} />
                  <span className="min-w-0">
                    <span className="block text-[14px] font-semibold text-ink">{one.name}</span>
                    <span className="block text-[13px] text-muted">{LABEL[one.label] ?? one.label}</span>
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
    <span className="col-start-2 block min-w-0 text-[13px] min-[700px]:col-start-3">
      {reason !== null && (
        <span className="block text-ink">
          <span className="font-medium">Why:</span> {reason}
        </span>
      )}
      {quote !== null && (
        <span className="mt-0.5 flex items-center gap-1.5 text-muted max-[699.98px]:items-start max-[699.98px]:[&>svg]:mt-1" title={file === null ? quote : `${file}: “${quote}”`}>
          <FileText className="size-3 shrink-0" aria-hidden="true" />
          <span className="min-w-0 min-[700px]:truncate">“{quote}”</span>
          {file !== null && <span className="sr-only">From {file}</span>}
        </span>
      )}
    </span>
  );
}
