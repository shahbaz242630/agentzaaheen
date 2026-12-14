import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { AgentIcon, agentIcon } from "./agentIcons";

afterEach(cleanup);

const named = (roleId: string) => agentIcon(roleId).displayName;

describe("agent icons", () => {
  it("gives each starter role its own icon", () => {
    const starters = {
      analytics: "ChartColumn",
      "code-reviewer": "GitPullRequest",
      "content-writer": "PenLine",
      "cost-watcher": "Wallet",
      developer: "CodeXml",
      "head-of-operations": "Briefcase",
      monitoring: "Activity",
      "research-competitors": "Telescope",
      "revenue-tracker": "TrendingUp",
      "support-triage": "Inbox",
    };
    for (const [role, icon] of Object.entries(starters)) expect(named(role)).toBe(icon);
  });

  it("guesses from the words of a customer's own role, and falls back to a robot", () => {
    expect(named("Marketing-Lead")).toBe("Megaphone");
    expect(named("seo-helper")).toBe("TrendingUp");
    expect(named("finance")).toBe("ChartColumn");
    expect(named("security-guard")).toBe("Shield");
    expect(named("secretary")).toBe("ClipboardList");
    expect(named("email-helper")).toBe("Mail");
    expect(named("scout")).toBe("Compass");
    expect(named("blog-writer")).toBe("PenLine");
    expect(named("gardener")).toBe("Bot");
  });

  it("draws the icon in a tile screen readers skip, larger on the agent's page", () => {
    const { container } = render(
      <>
        <AgentIcon roleId="monitoring" />
        <AgentIcon roleId="monitoring" large />
      </>,
    );
    const [small, large] = Array.from(container.querySelectorAll("span[aria-hidden='true']"));
    expect(small?.getAttribute("data-icon")).toBe("Activity");
    expect(small?.className).toContain("size-[30px]");
    expect(large?.className).toContain("size-[34px]");
    expect(small?.querySelector("svg")).not.toBeNull();
  });
});
