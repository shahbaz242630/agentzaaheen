// What the scout found at a sample business: finished work, there to read. Its team was set up from it long ago.
import { CircleCheck } from "lucide-react";

import type { ScoutReport } from "../../../dashboard/src/api";
import { ago } from "../../../dashboard/src/format";

interface Props {
  name: string;
  report: ScoutReport;
  finishedAt: string | null;
}

export function SampleReport({ name, report, finishedAt }: Props) {
  const chosen = report.roles.filter((one) => one.recommend);
  const not = report.roles.filter((one) => !one.recommend);
  return (
    <div className="flex flex-col gap-4 text-[13px]">
      <p className="text-ink">{report.summary}</p>
      <p className="text-muted">
        This sample's scout finished{finishedAt === null ? "" : ` ${ago(finishedAt)}`}, and the team of {name} was set up from its report. Code checked every
        file it names.
      </p>
      <section>
        <h3 className="text-[13.5px] font-semibold text-ink">It recommended</h3>
        <ul className="mt-1.5 divide-y divide-line border-t border-line">
          {chosen.map((one) => (
            <li key={one.role_id} className="flex gap-2.5 py-2.5">
              <CircleCheck className="mt-0.5 size-4 shrink-0 text-ok" strokeWidth={1.8} aria-hidden="true" />
              <span className="min-w-0">
                <span className="block font-medium text-ink">{one.title}</span>
                <span className="block text-body">{one.reason}</span>
                {one.files.length > 0 && <span className="block wrap-anywhere text-muted">Found: {one.files.join(", ")}</span>}
              </span>
            </li>
          ))}
        </ul>
      </section>
      {not.length > 0 && (
        <section>
          <h3 className="text-[13.5px] font-semibold text-ink">It advised against</h3>
          <ul className="mt-1.5 divide-y divide-line border-t border-line">
            {not.map((one) => (
              <li key={one.role_id} className="py-2.5">
                <span className="block font-medium text-ink">{one.title}</span>
                <span className="block text-body">{one.reason}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
