import { describe, expect, it } from "vitest";

import { findKey, keyFits } from "./keyShapes";

const CLAUDE = "sk-ant-api03-" + "k".repeat(40); // built here, never a real key
const OPENAI = "sk-proj-" + "q".repeat(40); // built here, never a real key

describe("findKey", () => {
  it("finds a Claude or OpenAI key anywhere in the text, and says whose it is", () => {
    expect(findKey(`my key is ${CLAUDE} thanks`)).toEqual({ key: CLAUDE, provider: "anthropic" });
    expect(findKey(OPENAI)).toEqual({ key: OPENAI, provider: "openai" });
    expect(findKey("sk-" + "a1".repeat(10))?.provider).toBe("openai");
  });

  it("finds other secrets too, without a provider", () => {
    expect(findKey("token ghp_" + "b".repeat(36))?.provider).toBeNull();
    expect(findKey("AKIA" + "A".repeat(16))?.provider).toBeNull();
    expect(findKey("RevenueCat sk" + "_" + "z".repeat(24))?.provider).toBeNull();
  });

  it("leaves ordinary questions alone", () => {
    const ordinary = ["How is revenue?", "risk-assessment-for-the-quarter", "sk-short", "the task_id_of_a_long_running_job", "a basic overview please"];
    for (const text of ordinary) {
      expect(findKey(text)).toBeNull();
    }
  });
});

describe("keyFits", () => {
  it("takes each provider's own keys only", () => {
    expect(keyFits("anthropic", CLAUDE)).toBe(true);
    expect(keyFits("anthropic", OPENAI)).toBe(false);
    expect(keyFits("openai", OPENAI)).toBe(true);
    expect(keyFits("openai", CLAUDE)).toBe(false);
    expect(keyFits("openai", "sk-")).toBe(false);
    expect(keyFits("openai", "sk-a b")).toBe(false);
  });
});
