import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { Card } from "../api";
import { CardView, NOT_CONNECTED_NOTE } from "./CardView";

const NOW = new Date("2026-12-05T10:00:00Z");

const LIVE: Card = {
  id: "uptime",
  title: "Uptime",
  source: "Uptime (live)",
  freshness: "fresh",
  last_success_at: "2026-12-05T09:58:00Z",
  sample: false,
  connected: true,
  metrics: [
    { label: "Up", value: { kind: "count", value: 9 }, detail: "of 10 addresses" },
    { label: "Down", value: { kind: "count", value: 1 }, detail: null },
    { label: "Disk used", value: { kind: "percent", basis_points: 6200 }, detail: null },
  ],
  entries: [
    { text: "api-sandbox is down: page not found (http 404)", tone: "alert", at: "2026-12-05T09:58:00Z" },
    { text: "All good on main", tone: "ok", at: null },
  ],
};

afterEach(cleanup);

describe("a card drawn from the API's data", () => {
  it("shows a live card's first number large, the others as a list, and when it was read", () => {
    render(<CardView card={LIVE} now={NOW} />);
    const card = screen.getByRole("article", { name: "Uptime" });
    expect(card).toHaveTextContent("Up9of 10 addresses");
    expect(within(card).getByText("Down")).toBeInTheDocument();
    expect(within(card).getByText("live")).toBeInTheDocument();
    expect(card).toHaveTextContent("Updated 2 min ago");
    expect(card).not.toHaveTextContent(/sample/i);
  });

  it("gives a percentage a meter", () => {
    render(<CardView card={LIVE} now={NOW} />);
    const meter = screen.getByRole("meter", { name: "Disk used" });
    expect(meter).toHaveAttribute("aria-valuenow", "62");
  });

  it("says what each line is in words, not by colour alone", () => {
    render(<CardView card={LIVE} now={NOW} />);
    expect(screen.getByText("api-sandbox is down: page not found (http 404)").parentElement).toHaveTextContent(
      "Problem: api-sandbox is down",
    );
    expect(screen.getByText("All good on main").parentElement).toHaveTextContent("Good: All good on main");
  });

  it("marks a sample card as made up, with the note, and never as live", () => {
    render(<CardView card={{ ...LIVE, sample: true }} now={NOW} />);
    const card = screen.getByRole("article", { name: "Uptime" });
    expect(card).toHaveTextContent("SAMPLE DATA");
    expect(card).toHaveTextContent(NOT_CONNECTED_NOTE);
    expect(card).toHaveTextContent("sample, not real");
    expect(card.className).toContain("sample-hatch");
    expect(within(card).queryByText("live")).not.toBeInTheDocument();
  });

  it("does not call unknown numbers made up", () => {
    const unknown = { kind: "unknown", reason: "source.not_connected" } as const;
    const never: Card = {
      ...LIVE,
      sample: true,
      freshness: "never",
      last_success_at: null,
      metrics: [{ label: "Up", value: unknown, detail: null }],
      entries: [],
    };
    render(<CardView card={never} now={NOW} />);
    const card = screen.getByRole("article", { name: "Uptime" });
    expect(card).toHaveTextContent("Not connected yet.");
    expect(card).not.toHaveTextContent("made up");
    expect(within(card).getByText("unknown")).toHaveAttribute("title", "Not connected yet");
  });

  it("drops the live mark once a real card is out of date", () => {
    const unknown = { kind: "unknown", reason: "freshness.stale" } as const;
    const stale: Card = { ...LIVE, freshness: "stale", metrics: [{ label: "Up", value: unknown, detail: null }] };
    render(<CardView card={stale} now={NOW} />);
    const card = screen.getByRole("article", { name: "Uptime" });
    expect(within(card).queryByText("live")).not.toBeInTheDocument();
    expect(card).toHaveTextContent("Out of date: numbers hidden");
  });
});
