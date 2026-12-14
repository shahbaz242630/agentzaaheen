import {
  Activity,
  Bot,
  Briefcase,
  ChartColumn,
  ClipboardList,
  CodeXml,
  Compass,
  GitPullRequest,
  Inbox,
  type LucideIcon,
  Mail,
  Megaphone,
  PenLine,
  Shield,
  Telescope,
  TrendingUp,
  Wallet,
} from "lucide-react";
import { createElement } from "react";

// The icon on an agent's card and page (Agents tab, 14 Dec): one per starter role pack, then a guess from
// the words in a role's id for roles a customer adds, then a robot for anything else. Decorative only: the
// role's title beside it says who the agent is.
const BY_ROLE = new Map<string, LucideIcon>(Object.entries({
  analytics: ChartColumn,
  "code-reviewer": GitPullRequest,
  "content-writer": PenLine,
  "cost-watcher": Wallet,
  developer: CodeXml,
  "head-of-operations": Briefcase,
  monitoring: Activity,
  "research-competitors": Telescope,
  "revenue-tracker": TrendingUp,
  "support-triage": Inbox,
}));

// Checked in order: the first word found in the role id chooses the icon.
const BY_WORD: [string, LucideIcon][] = [
  ["review", GitPullRequest],
  ["research", Telescope],
  ["scout", Compass],
  ["writ", PenLine],
  ["content", PenLine],
  ["market", Megaphone],
  ["seo", TrendingUp],
  ["revenue", TrendingUp],
  ["sales", TrendingUp],
  ["financ", ChartColumn],
  ["analytic", ChartColumn],
  ["cost", Wallet],
  ["secur", Shield],
  ["secretar", ClipboardList],
  ["assistant", ClipboardList],
  ["support", Inbox],
  ["email", Mail],
  ["mail", Mail],
  ["monitor", Activity],
  ["develop", CodeXml],
  ["code", CodeXml],
  ["operation", Briefcase],
];

export function agentIcon(roleId: string): LucideIcon {
  const id = roleId.toLowerCase();
  return BY_ROLE.get(id) ?? BY_WORD.find(([word]) => id.includes(word))?.[1] ?? Bot;
}

// The icon in its soft rounded tile (the A2 brand tint, light and dark), hidden from screen readers.
export function AgentIcon({ roleId, large = false }: { roleId: string; large?: boolean }) {
  const icon = agentIcon(roleId);
  return (
    <span
      aria-hidden="true"
      data-icon={icon.displayName}
      className={`grid shrink-0 place-items-center rounded-[7px] bg-brand-soft text-brand ${large ? "size-[34px]" : "size-[30px]"}`}
    >
      {createElement(icon, { className: large ? "size-[18px]" : "size-4", strokeWidth: 1.8 })}
    </span>
  );
}
