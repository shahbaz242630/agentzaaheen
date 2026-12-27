// The five areas a business connects, each with its picture: in the set-up and on Home.
import { Activity, CodeXml, CreditCard, type LucideIcon, Mail, PenLine, Plug } from "lucide-react";

const ICON: Record<string, LucideIcon> = {
  communication: Mail,
  monitoring: Activity,
  code: CodeXml,
  content: PenLine,
  payments: CreditCard,
};

export const areaIcon = (id: string): LucideIcon => ICON[id] ?? Plug;
