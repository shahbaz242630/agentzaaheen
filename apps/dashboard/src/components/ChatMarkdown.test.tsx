import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ChatThreads } from "../chatThreads";
import { ChatMarkdown } from "./ChatMarkdown";
import { ChatPanel } from "./ChatPanel";

describe("ChatMarkdown", () => {
  it("shows bold, italic, code and lists as formatting, not stars", () => {
    const { container } = render(
      <ChatMarkdown text={"Today **two** things:\n\n- *first* `one`\n- second\n\n1. a\n2. b"} />,
    );
    expect(screen.getByText("two").tagName).toBe("STRONG");
    expect(screen.getByText("first").tagName).toBe("EM");
    expect(screen.getByText("one").tagName).toBe("CODE");
    expect(container.querySelectorAll("ul > li")).toHaveLength(2);
    expect(container.querySelectorAll("ol > li")).toHaveLength(2);
    expect(container).not.toHaveTextContent("*");
  });

  it("never turns HTML or links in an answer into elements", () => {
    const { container } = render(
      <ChatMarkdown text={'**<img src=x onerror="alert(1)">** <script>x()</script> [a](https://example.com)'} />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("a")).toBeNull();
    expect(container).toHaveTextContent('<img src=x onerror="alert(1)"> <script>x()</script> [a](https://example.com)');
  });

  it("shows a half-written marker as plain text", () => {
    const { container } = render(<ChatMarkdown text="Revenue is **up" />);
    expect(container).toHaveTextContent("Revenue is **up");
    expect(container.querySelector("strong")).toBeNull();
  });

  it("keeps the number a list starts at", () => {
    const { container } = render(<ChatMarkdown text={"3. c\n4. d"} />);
    expect(container.querySelector("ol")).toHaveAttribute("start", "3");
  });
});

describe("the chat shows markdown only in the model's answers", () => {
  it("formats the answer and leaves your own message as you typed it", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response("{}", { status: 404 }))),
    );
    const threads = new ChatThreads();
    threads.say(null, "Is **this** bold?", "Yes, **this** is.");
    const { container } = render(<ChatPanel models={[]} projectId={null} projectName={null} threads={threads} />);
    const strong = container.querySelectorAll("strong");
    expect(strong).toHaveLength(1);
    expect(strong[0]?.closest("[data-message]")).toHaveAttribute("data-message", "agentzaaheen");
    expect(screen.getByText(/Is \*\*this\*\* bold\?/)).toHaveTextContent("You: Is **this** bold?");
    vi.unstubAllGlobals();
  });
});
