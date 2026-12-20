import { describe, expect, it } from "vitest";

import type { ConnectService } from "../api";
import { cardStatus, keyEnding, projectsUsing, senderGuide, senderRecipe } from "./connectHelpers";

const NOW = new Date("2026-06-01T12:00:00Z");
const at = (days: number) => new Date(NOW.getTime() + days * 86_400_000).toISOString();
const BASE: ConnectService = {
  connector: "ledger",
  display_name: "Ledger",
  status: "live",
  connected_at: null,
  rotated_at: null,
  status_at: null,
  last_read_at: null,
  last_read_code: null,
  last_probe_at: null,
  last_probe_codes: [],
  key_expires_at: null,
  settings: {},
  write_proof: "probe",
};

describe("a key's end", () => {
  it("is amber at 30 days or fewer, red at 7 or fewer and once ended, plain otherwise", () => {
    expect(keyEnding(at(31), NOW)).toMatchObject({ tone: "ok" });
    expect(keyEnding(at(31), NOW).words).toMatch(/^Key ends /);
    expect(keyEnding(at(30), NOW)).toEqual({ words: "Key ends in 30 days", tone: "warn" });
    expect(keyEnding(at(8), NOW)).toEqual({ words: "Key ends in 8 days", tone: "warn" });
    expect(keyEnding(at(7), NOW)).toEqual({ words: "Key ends in 7 days", tone: "alert" });
    expect(keyEnding(at(1), NOW)).toEqual({ words: "Key ends in 1 day", tone: "alert" });
    expect(keyEnding(at(-1), NOW).words).toMatch(/^Key ended /);
    expect(keyEnding(at(-1), NOW).tone).toBe("alert");
  });
});

describe("a connection's card status", () => {
  it("says Live, a key's end, Problem, Stopped, Disconnected or Not connected", () => {
    expect(cardStatus(BASE, NOW)).toEqual({ words: "Live", tone: "ok" });
    expect(cardStatus({ ...BASE, key_expires_at: at(90) }, NOW)).toEqual({ words: "Live", tone: "ok" });
    expect(cardStatus({ ...BASE, key_expires_at: at(12) }, NOW)).toEqual({ words: "Key ends in 12 days", tone: "warn" });
    const box = { address: null, read_today: 0, last_poll_at: null, last_poll_code: null, needs_reconnecting: true };
    expect(cardStatus({ ...BASE, mailbox: box }, NOW)).toEqual({ words: "Problem: needs reconnecting", tone: "alert" });
    expect(cardStatus({ ...BASE, status: "failing", mailbox: box }, NOW).words).toBe("Problem: needs reconnecting");
    expect(cardStatus({ ...BASE, status: "failing" }, NOW).words).toBe("Problem: last reads failed");
    expect(cardStatus({ ...BASE, status: "refused_now_writes" }, NOW).words).toBe("Stopped: key can now write");
    expect(cardStatus({ ...BASE, status: "disconnected" }, NOW)).toEqual({ words: "Disconnected", tone: "plain" });
    expect(cardStatus({ ...BASE, status: "not_connected" }, NOW)).toEqual({ words: "Not connected", tone: "plain" });
  });
});

describe("who uses a connector", () => {
  it("joins the registry's uses with every project's connections, once each", () => {
    const projects = [
      { slug: "north", services: [BASE] },
      { slug: "south", services: [{ ...BASE, status: "not_connected" as const }] },
      { slug: "west", services: [{ ...BASE, connector: "other" }] },
    ];
    expect(projectsUsing("ledger", [{ project_id: "east" }, { project_id: "north" }], projects)).toEqual(["east", "north"]);
    expect(projectsUsing("ledger", [], [])).toEqual([]);
  });
});

describe("the sender's recipe", () => {
  it("is one short line and its steps, for Microsoft and for Google", () => {
    const microsoft = senderRecipe("microsoft");
    expect(microsoft.short).toMatch(/second app of your own/);
    expect(microsoft.steps.join(" ")).toMatch(/Mail\.Send, User\.Read and offline_access/);
    const google = senderRecipe(null);
    expect(google.steps.join(" ")).toMatch(/gmail\.send/);
    expect(senderGuide("microsoft")).toMatch(/Microsoft Entra/);
    expect(senderGuide("google")).toMatch(/Google Cloud/);
  });
});
