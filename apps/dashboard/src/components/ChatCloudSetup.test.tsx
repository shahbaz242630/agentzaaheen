import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, type ModelChoice } from "../api";
import { ChatThreads } from "../chatThreads";
import { PasskeyProblem } from "../passkey";
import { setupProblem } from "./ChatCloudSetup";
import { ChatPanel, failureReply } from "./ChatPanel";

const CLAUDE_KEY = "sk-ant-api03-" + "k".repeat(40); // built here, never a real key
const OPENAI_KEY = "sk-proj-" + "q".repeat(40); // built here, never a real key
const SIGNED = { id: "cred", response: { signature: "sig" } };

function menu(claude: Partial<ModelChoice> = {}, gpt: Partial<ModelChoice> = {}): ModelChoice[] {
  const cloud = { where: "cloud" as const, available: false, default: false, note: "Opt-in." };
  return [
    {
      id: "local-gemma",
      label: "Gemma (local)",
      where: "local",
      available: true,
      default: true,
      note: "Free.",
      provider: null,
      needs_key: false,
      needs_notice: false,
    },
    { id: "cloud-claude", label: "Claude (cloud)", ...cloud, provider: "anthropic", needs_key: true, needs_notice: true, ...claude },
    { id: "cloud-gpt", label: "GPT (cloud)", ...cloud, provider: "openai", needs_key: true, needs_notice: true, ...gpt },
  ];
}

type Route = [status: number, body: unknown];

// A pretend server: each path answers the next reply queued for it (GET /api/models the menu given).
function serve(replies: Record<string, Route[]> = {}, models: ModelChoice[] = menu()) {
  const fetch = vi.fn((path: string) => {
    if (path === "/api/models") return Promise.resolve(new Response(JSON.stringify({ models }), { status: 200 }));
    const [status, body] = replies[path]?.shift() ?? [404, { detail: "nope" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

// What the page asked, leaving out the chat's own read of its conversation when it opens.
function sent(fetch: ReturnType<typeof serve>) {
  const calls = fetch.mock.calls as unknown as [string, RequestInit | undefined][];
  return calls.filter(([path]) => path !== "/api/chat/conversation").map(([path, init]) => ({
    path,
    body: init?.body === undefined ? null : (JSON.parse(init.body as string) as Record<string, unknown>),
  }));
}

// A pretend Windows Hello at localhost that signs with a fixed answer.
function windowsHello() {
  class FakeCredential {
    toJSON() {
      return SIGNED;
    }
  }
  vi.stubGlobal(
    "PublicKeyCredential",
    Object.assign(FakeCredential, {
      parseCreationOptionsFromJSON: (o: unknown) => ({ parsed: o }),
      parseRequestOptionsFromJSON: (o: unknown) => ({ parsed: o }),
    }),
  );
  vi.stubGlobal("navigator", { credentials: { get: vi.fn(() => Promise.resolve(new FakeCredential())) } });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
}

function show(models: ModelChoice[], threads = new ChatThreads()) {
  const onModels = vi.fn();
  render(<ChatPanel models={models} projectId={null} projectName={null} threads={threads} onModels={onModels} />);
  return { onModels, threads };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("setting up a cloud model in the chat", () => {
  it("shows a key box with its own password field when a model with no key is picked", async () => {
    serve();
    show(menu());
    expect(screen.getByRole("option", { name: /Claude \(cloud\) · set up/ })).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Model"), "cloud-claude");
    expect(screen.getByText("Add your Claude key")).toBeInTheDocument();
    expect(screen.getByLabelText("Claude key")).toHaveAttribute("type", "password");
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  it("saves the key with the passkey, never in the chat, and the menu switches at once", async () => {
    windowsHello();
    const ready = menu({ needs_key: false });
    const fetch = serve(
      {
        "/api/claude-key": [
          [409, { detail: "claude_key.needs_passkey" }],
          [200, { switches: true, vault: true, saved: true, saved_at: new Date().toISOString() }],
        ],
        "/api/claude-key/options": [[200, { options: { challenge: "c" } }]],
      },
      ready,
    );
    const { onModels, threads } = show(menu());
    await userEvent.selectOptions(screen.getByLabelText("Model"), "cloud-claude");
    await userEvent.type(screen.getByLabelText("Claude key"), CLAUDE_KEY);
    await userEvent.click(screen.getByRole("button", { name: "Save with passkey" }));
    await vi.waitFor(() => {
      expect(onModels).toHaveBeenCalledWith(ready);
    });
    expect(sent(fetch).map((c) => c.path)).toEqual([
      "/api/claude-key",
      "/api/claude-key/options",
      "/api/claude-key",
      "/api/models",
    ]);
    expect(sent(fetch)[2]?.body).toEqual({ key: CLAUDE_KEY, credential: SIGNED });
    expect(JSON.stringify(threads.get(null))).not.toContain(CLAUDE_KEY);
  });

  it("says plainly what goes to the company before the first question, and a yes switches to it", async () => {
    const after = menu({ needs_key: false, needs_notice: false, available: true });
    const fetch = serve({ "/api/chat/cloud/cloud-gpt/accept": [[200, { models: after }]] });
    const { onModels } = show(menu({}, { needs_key: false }));
    await userEvent.selectOptions(screen.getByLabelText("Model"), "cloud-gpt");
    expect(screen.getByText("Before OpenAI answers")).toBeInTheDocument();
    expect(screen.getByText(/are sent to OpenAI to answer them/)).toBeInTheDocument();
    expect(screen.getByText(/Customer names, email addresses/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "I understand, use OpenAI" }));
    await vi.waitFor(() => {
      expect(onModels).toHaveBeenCalledWith(after);
    });
    expect(sent(fetch)[0]?.path).toBe("/api/chat/cloud/cloud-gpt/accept");
  });

  it("goes back to the local model on request", async () => {
    serve();
    show(menu());
    await userEvent.selectOptions(screen.getByLabelText("Model"), "cloud-gpt");
    await userEvent.click(screen.getByRole("button", { name: "Keep using Gemma (local)" }));
    expect(screen.getByLabelText("Model")).toHaveDisplayValue(/Gemma/);
    expect(screen.queryByText("Add your OpenAI key")).not.toBeInTheDocument();
  });

  it("explains a refused yes and a refused key in words", async () => {
    serve({ "/api/chat/cloud/cloud-claude/accept": [[403, { detail: "cloud_chat.not_allowed" }]] });
    show(menu({ needs_key: false }));
    await userEvent.selectOptions(screen.getByLabelText("Model"), "cloud-claude");
    await userEvent.click(screen.getByRole("button", { name: "I understand, use Claude" }));
    expect(await screen.findByText(/Only an owner or admin can do this/)).toBeInTheDocument();
  });
});

describe("a key pasted into the chat box", () => {
  it("is never sent or kept: the box empties and the key box opens with it", async () => {
    const fetch = serve();
    const { threads } = show(menu());
    await userEvent.type(screen.getByLabelText("Message"), `use this ${OPENAI_KEY}{Enter}`);
    expect(screen.getByRole("alert")).toHaveTextContent(/looks like your OpenAI key, so it was not sent/);
    expect(screen.getByLabelText("Message")).toHaveValue("");
    expect(screen.getByLabelText("Model")).toHaveDisplayValue(/GPT/);
    expect(screen.getByLabelText("OpenAI key")).toHaveValue(OPENAI_KEY);
    expect(sent(fetch)).toEqual([]);
    expect(threads.get(null).messages).toEqual([]);
  });

  it("is caught as it is pasted, even for a model already set up", () => {
    serve();
    show(menu({ needs_key: false, needs_notice: false, available: true }));
    const box = screen.getByLabelText("Message");
    fireEvent.paste(box, { clipboardData: { getData: () => CLAUDE_KEY } });
    expect(box).toHaveValue("");
    expect(screen.getByText("Add your Claude key")).toBeInTheDocument();
    expect(screen.getByLabelText("Claude key")).toHaveValue(CLAUDE_KEY);
  });

  it("warns about another kind of secret, offers no save, and can be dismissed", async () => {
    const fetch = serve();
    show(menu());
    await userEvent.type(screen.getByLabelText("Message"), `ghp_${"b".repeat(36)}{Enter}`);
    expect(screen.getByRole("alert")).toHaveTextContent(/replace it where it came from/);
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(sent(fetch)).toEqual([]);
  });

  it("lets ordinary text through", () => {
    serve();
    show(menu());
    const box = screen.getByLabelText("Message");
    fireEvent.paste(box, { clipboardData: { getData: () => "How is revenue?" } });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("the words for what went wrong", () => {
  const claude = menu()[1];

  it.each([
    ["chat.key_in_question", /not sent to any model and not kept/],
    ["chat.needs_key", /not set up yet/],
    ["model.customer_data", /customer's details/],
    ["model.secret", /looks like a secret key/],
    ["model.use_cap_reached", /limit for cloud models is reached/],
    ["model.declined", /declined to answer/],
    ["net.auth", /refused the saved key/],
    ["net.rate_limited", /busy right now/],
  ])("says %s plainly", (code, words) => {
    expect(failureReply(new ApiError("/api/chat", 409, code), claude, null)).toMatch(words);
  });

  it("names our own key for the local model's refusal", () => {
    expect(failureReply(new ApiError("/api/chat", 502, "net.auth"), menu()[0], null)).toMatch(/model key/);
  });

  it.each([
    ["openai_key.bad_key", /an OpenAI API key/],
    ["openai_key.passkey_failed", /did not confirm/],
    ["openai_key.no_vault", /no master key/],
    ["openai_key.not_allowed", /owner or admin/],
    ["openai_key.read_only", /can't be saved on this copy/],
    ["something.else", /Nothing was changed/],
  ])("explains a key save ending as %s", (code, words) => {
    expect(setupProblem(new ApiError("/api/openai-key", 409, code), "openai")).toMatch(words);
  });

  it("explains a closed passkey prompt", () => {
    expect(setupProblem(new PasskeyProblem("cancelled"), "anthropic")).toMatch(/Windows Hello was closed/);
  });
});
