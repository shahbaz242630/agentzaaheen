import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Trash2 } from "lucide-react";
import { describe, expect, it, vi } from "vitest";

import { ManageMenu } from "./ManageMenu";

describe("ManageMenu", () => {
  it("shows nothing with nothing to do", () => {
    const { container } = render(<ManageMenu name="Manage it" items={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("opens on its first item that can be used, runs the chosen one, and closes", async () => {
    const remove = vi.fn();
    render(
      <ManageMenu
        name="Manage Feed on Shop"
        items={[
          { label: "New key", icon: Trash2, disabled: true, onSelect: vi.fn() },
          { label: "Remove", name: "Remove Feed on Shop", icon: Trash2, danger: true, onSelect: remove },
        ]}
      />,
    );
    const button = screen.getByRole("button", { name: "Manage Feed on Shop" });
    expect(button).toHaveAttribute("aria-haspopup", "menu");
    await userEvent.click(button);
    expect(button).toHaveAttribute("aria-controls", screen.getByRole("menu").id);
    expect(screen.getByRole("menuitem", { name: "Remove Feed on Shop" })).toHaveFocus();
    await userEvent.keyboard("{ArrowDown}");
    expect(screen.getByRole("menuitem", { name: "Remove Feed on Shop" })).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(remove).toHaveBeenCalledOnce();
    expect(screen.queryByRole("menu")).toBeNull();
    await userEvent.click(button);
    await userEvent.click(button);
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("can be turned off as a whole", () => {
    render(<ManageMenu name="Manage it" disabled items={[{ label: "Remove", icon: Trash2, onSelect: vi.fn() }]} />);
    expect(screen.getByRole("button", { name: "Manage it" })).toBeDisabled();
  });
});
