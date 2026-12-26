// The dashboard draws an agent's icon by its role; the set-up knows its area.
const ROLE: Record<string, string> = {
  customers: "support-triage",
  website: "website-monitor",
  marketing: "content-writer",
  analytics: "head-of-operations",
};

export const roleOf = (area: string): string => ROLE[area] ?? area;
