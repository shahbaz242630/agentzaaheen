// What a proposal would do, for a person: a website fix as it is now and as it would be, a post as it would read.
import { ArrowDown, ArrowRight } from "lucide-react";

import type { Proposal } from "../../../dashboard/src/api";
import { ProposalShopLink, SITE } from "./ShopLink";

// The words over each side, by what became of the proposal.
const SIDES: Partial<Record<Proposal["status"], [string, string]>> = {
  sent: ["Before", "On the page now"],
  rejected: ["Stays on the page", "Turned down"],
};
const ASKED: [string, string] = ["On the page now", "After your yes"];

const words = (value: unknown) => (typeof value === "string" ? value : JSON.stringify(value));
const pageName = (page: unknown) => words(page).replace(/ \(\/shop\/[^)]*\)$/, "");

export function ProposalDetails({ proposal }: { proposal: Proposal }) {
  const { page, why, before, after, title, text } = proposal.arguments;
  if (proposal.server !== SITE) return <Lines of={proposal.arguments} />;
  if (before === undefined || after === undefined) {
    return (
      <div className="rounded-md border border-line bg-well px-3.5 py-3 text-[13px] text-body">
        <p className="font-semibold text-ink">{words(title)}</p>
        <p className="mt-1 wrap-anywhere whitespace-pre-line">{words(text)}</p>
        <div className="mt-2.5">
          <ProposalShopLink proposal={proposal} />
        </div>
      </div>
    );
  }
  const price = proposal.server_tool === "Change a price";
  const [left, right] = SIDES[proposal.status] ?? ASKED;
  return (
    <div data-demo="website-fix" className="flex flex-col gap-2.5">
      <p className="text-[13px] text-body">
        {price ? "A price" : "A link"} on the page <strong className="font-medium text-ink">{pageName(page)}</strong>
      </p>
      <dl className="grid items-stretch gap-2 min-[560px]:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)]">
        <Side label={left} value={words(before)} price={price} tone="border-alert-line bg-alert-soft" />
        <div className="grid place-items-center text-muted" aria-hidden="true">
          <ArrowRight className="size-5 max-[559.98px]:hidden" />
          <ArrowDown className="size-5 min-[560px]:hidden" />
        </div>
        <Side label={right} value={words(after)} price={price} tone="border-ok-line bg-ok-soft" />
      </dl>
      <p className="text-[13px] wrap-anywhere text-body">
        <span className="font-medium text-ink">Why:</span> {words(why)}
      </p>
      <ProposalShopLink proposal={proposal} />
    </div>
  );
}

function Side({ label, value, price, tone }: { label: string; value: string; price: boolean; tone: string }) {
  return (
    <div className={`rounded-md border px-3.5 py-2.5 ${tone}`}>
      <dt className="text-xs text-body">{label}</dt>
      <dd className="mt-0.5 wrap-anywhere text-ink">
        {price ? (
          <>
            <span className="figure text-[22px] leading-tight font-medium">{value}</span> dirhams
          </>
        ) : (
          <span className="font-mono text-[13px]">{value}</span>
        )}
      </dd>
    </div>
  );
}

function Lines({ of }: { of: Proposal["arguments"] }) {
  return (
    <dl className="grid gap-x-4 gap-y-1.5 rounded-md border border-line bg-well px-3.5 py-3 text-[13px] min-[560px]:grid-cols-[auto_minmax(0,1fr)]">
      {Object.entries(of).map(([name, value]) => (
        <div key={name} className="contents">
          <dt className="text-muted first-letter:uppercase">{name.replaceAll("_", " ")}</dt>
          <dd className="wrap-anywhere whitespace-pre-line text-ink">{words(value)}</dd>
        </div>
      ))}
    </dl>
  );
}
