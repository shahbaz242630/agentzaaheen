import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ModelChoice } from "../api";
import { ChatThreads } from "../chatThreads";
import { answerText, ChatPanel, splitUsed } from "./ChatPanel";

const MODELS: ModelChoice[] = [
  {
    id: "local-gemma",
    label: "Gemma (local)",
    where: "local",
    available: false,
    default: true,
    note: "On this laptop.",
    provider: null,
    needs_key: false,
    needs_notice: false,
  },
];

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("splitUsed", () => {
  it("splits the answer's last Used: paragraph into its labels", () => {
    const text = answerText({
      model_id: "local-gemma",
      answer: "Zaaheen keeps memories.",
      from_sample: false,
      used: ["Folder file: README.md", "Document: docs/roadmap.md"],
    });
    expect(splitUsed(text)).toEqual({
      body: "Zaaheen keeps memories.",
      used: ["Folder file: README.md", "Document: docs/roadmap.md"],
    });
  });

  it("leaves a text without a closing Used: paragraph whole", () => {
    expect(splitUsed("Plain answer.")).toEqual({ body: "Plain answer.", used: [] });
    expect(splitUsed("A\n\nUsed: x\nmore")).toEqual({ body: "A\n\nUsed: x\nmore", used: [] });
    expect(splitUsed("A\n\nUsed: ")).toEqual({ body: "A\n\nUsed: ", used: [] });
  });
});

describe("ChatPanel", () => {
  it("shows what an answer read as plain tags, never links, and keeps the words for screen readers", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response("{}", { status: 404 }))),
    );
    const threads = new ChatThreads();
    threads.say(null, "What is it?", "A memory app.\n\nUsed: Folder file: README.md · Document: <b>x</b>");
    const { container } = render(<ChatPanel models={MODELS} projectId={null} projectName={null} threads={threads} />);
    const answer = screen.getByText(/A memory app\./);
    expect(answer).toHaveTextContent("Used: Folder file: README.md · Document: <b>x</b>");
    expect(within(answer).getByText("Folder file: README.md")).toBeInTheDocument();
    expect(container.querySelector("a")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByText(/What is it\?/)).toHaveTextContent("You: What is it?");
  });
});
