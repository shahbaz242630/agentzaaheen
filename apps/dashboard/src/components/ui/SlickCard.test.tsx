import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { CardGrid, DetailPage, SlickCard, TechDetails } from "./SlickCard";

describe("SlickCard", () => {
  it("opens from its name, says its status in words, and keeps its control separate", async () => {
    const onOpen = vi.fn();
    const onToggle = vi.fn();
    render(
      <CardGrid label="Connectors">
        <SlickCard
          icon={<span>i</span>}
          title="Paddle"
          status="Live"
          tone="ok"
          line="Payments"
          onOpen={onOpen}
          control={
            <button type="button" onClick={onToggle}>
              Switch off
            </button>
          }
        />
      </CardGrid>,
    );
    expect(screen.getByRole("list", { name: "Connectors" })).toBeInTheDocument();
    expect(screen.getByText("Live")).toBeInTheDocument();
    expect(screen.getByText("Payments")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Switch off" }));
    expect(onToggle).toHaveBeenCalledOnce();
    expect(onOpen).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Paddle" }));
    expect(onOpen).toHaveBeenCalledOnce();
  });
});

describe("DetailPage", () => {
  it("takes focus on its back button and goes back", async () => {
    const onBack = vi.fn();
    render(
      <DetailPage back="All connectors" onBack={onBack} icon={<span>i</span>} title="Paddle" subtitle="Payments">
        <p>Body</p>
        <TechDetails>v0.1.0</TechDetails>
      </DetailPage>,
    );
    const back = screen.getByRole("button", { name: "All connectors" });
    expect(back).toHaveFocus();
    expect(screen.getByRole("heading", { name: "Paddle" })).toBeInTheDocument();
    expect(screen.getByText("v0.1.0")).not.toBeVisible();
    await userEvent.click(back);
    expect(onBack).toHaveBeenCalledOnce();
  });
});
