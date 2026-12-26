// Links to Desert Rose's made-up website (/shop/), so a change can be seen where it happened.
import { ExternalLink } from "lucide-react";

import type { Proposal } from "../../../dashboard/src/api";
import { LINK_BUTTON } from "../../../dashboard/src/components/ui/controlStyles";

export const SITE = "the made-up website"; // as the server names it (desk/portal/live/proposals.py)

function pageOf(proposal: Proposal): string {
  return /\((\/shop\/[a-z-]*)\)/.exec(String(proposal.arguments.page))?.[1] ?? "/shop/";
}

export function ShopLink({ href = "/shop/", words = "See the made-up website", className = "" }) {
  return (
    <a href={href} target="_blank" rel="noopener" className={`inline-flex items-center gap-1 self-start text-[13px] ${LINK_BUTTON} ${className}`}>
      {words}
      <ExternalLink className="size-3 shrink-0" aria-hidden="true" />
      <span className="sr-only">(opens in a new tab)</span>
    </a>
  );
}

// Under a proposal about the website: the page as it is now, or with the change on it.
export function ProposalShopLink({ proposal }: { proposal: Proposal }) {
  if (proposal.server !== SITE) return null;
  const words = proposal.status === "sent" ? "See it on the made-up website" : "See the page as it is now";
  return <ShopLink href={pageOf(proposal)} words={words} />;
}

// In what is said after a yes: the page that has just changed.
export function DoneShopLink({ slug, note, proposals }: { slug: string; note: string; proposals: readonly Proposal[] }) {
  if (slug !== "desert-rose" || !note.startsWith("Sent once")) return null;
  const sent = proposals.filter((p) => p.server === SITE && p.status === "sent");
  const last = sent.sort((a, b) => (b.finished_at ?? "").localeCompare(a.finished_at ?? ""))[0];
  return last === undefined ? null : <ShopLink href={pageOf(last)} words="See it on the made-up website" />;
}
