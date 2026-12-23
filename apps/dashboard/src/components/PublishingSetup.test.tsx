import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PublishingCard, PublishingView, setUpProblem } from "./PublishingSetup";
import { protectionWords } from "./publishWords";
import { KEY, PAGE, PUBLISHER, SIGNED, passkey, sent, serve } from "./publishTestKit";

const HERE = "/api/workspaces/shop/publishing";
const OFF = { ...PAGE, publisher: null };
const back = vi.fn();

function view(canSign = true) {
  render(<PublishingView slug="shop" name="Corner Shop" canSign={canSign} onBack={back} />);
}

beforeEach(() => {
  passkey();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  back.mockClear();
});

describe("the GitHub publishing card", () => {
  it("says whether it is set up and opens its page", async () => {
    const open = vi.fn();
    serve({ [`${HERE}/read`]: [[200, OFF]] });
    render(<PublishingCard slug="shop" name="Corner Shop" onOpen={open} />);
    expect(await screen.findByText("Not set up")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "GitHub publishing" }));
    expect(open).toHaveBeenCalledOnce();
    cleanup();
    serve({ [`${HERE}/read`]: [[200, PAGE]] });
    render(<PublishingCard slug="shop" name="Corner Shop" onOpen={open} />);
    expect(await screen.findByText("Connected")).toBeInTheDocument();
    expect(screen.getByText("Pull requests in corner-shop/website, folder content/blog")).toBeInTheDocument();
  });

  it("shows nothing where publishing is not available", async () => {
    const fetch = serve({ [`${HERE}/read`]: [[200, { ...OFF, available: false }]] });
    const { container } = render(<PublishingCard slug="shop" name="Corner Shop" onOpen={back} />);
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalled();
    });
    expect(container).toBeEmptyDOMElement();
  });
});

describe("the GitHub publishing page", () => {
  it("guides the owner, says the risk, and sends the key once with a passkey", async () => {
    const fetch = serve({
      [`${HERE}/read`]: [[200, OFF]],
      [`${HERE}/connect`]: [
        [409, { detail: "publisher.needs_passkey" }],
        [200, PAGE],
      ],
      [`${HERE}/connect/options`]: [[200, { options: { challenge: "x" } }]],
    });
    view();
    expect(await screen.findByText(/Contents: Read and write, and Pull requests: Read and write/)).toBeInTheDocument();
    expect(screen.getByText(/this key could also change files or merge/)).toBeInTheDocument();
    expect(screen.getByText(/Protect your default branch/)).toBeInTheDocument();
    const connect = screen.getByRole("button", { name: "Connect with your passkey" });
    expect(connect).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Repository (owner/name)"), "corner-shop/website");
    await userEvent.type(screen.getByLabelText("Folder for new files"), "content/blog");
    const box = screen.getByLabelText(/GitHub fine-grained token/);
    expect(box).toHaveAttribute("type", "password");
    await userEvent.type(box, KEY);
    await userEvent.click(connect);
    expect(await screen.findByText(/^Connected\. An accepted result/)).toBeInTheDocument();
    const input = { repo: "corner-shop/website", folder: "content/blog", key: KEY };
    expect(sent(fetch).slice(1)).toEqual([
      { path: `${HERE}/connect`, body: input },
      { path: `${HERE}/connect/options`, body: input },
      { path: `${HERE}/connect`, body: { ...input, credential: SIGNED } },
    ]);
    expect(document.body.innerHTML).not.toContain(KEY);
  });

  it("empties the key box even when the server refuses, and says why in its words", async () => {
    serve({
      [`${HERE}/read`]: [[200, { ...OFF, publisher: { ...PUBLISHER, connected: false } }]],
      [`${HERE}/connect`]: [[409, { detail: { code: "publisher.key_too_wide", why: "The key can do more." } }]],
    });
    view();
    const box = await screen.findByLabelText(/GitHub fine-grained token/);
    expect(screen.getByLabelText("Repository (owner/name)")).toHaveValue("corner-shop/website"); // as it was
    await userEvent.type(box, KEY);
    await userEvent.click(screen.getByRole("button", { name: "Connect with your passkey" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The key can do more.");
    expect(box).toHaveValue("");
  });

  it("shows how it stands; only a branch GitHub showed as guarded is called protected", async () => {
    serve({ [`${HERE}/read`]: [[200, PAGE]] });
    view();
    const stands = await screen.findByRole("region", { name: "How it stands" });
    expect(stands).toHaveTextContent("corner-shop/website (Public: anyone can read it)");
    expect(within(stands).getByText("Branch protected")).toBeInTheDocument();
    for (const [protection, label] of [
      ["none", "Branch not protected"],
      ["unknown", "Could not check the branch"],
      ["some_rules", "Could not check the branch"],
    ] as const) {
      cleanup();
      serve({ [`${HERE}/read`]: [[200, { ...PAGE, publisher: { ...PUBLISHER, protection } }]] });
      view();
      expect(await screen.findByText(label)).toBeInTheDocument();
      expect(screen.queryByText("Branch protected")).toBeNull();
      expect(protectionWords(protection, "main").ok).toBe(false);
    }
  });

  it("changes the folder with a passkey and disconnects in one click", async () => {
    const fetch = serve({
      [`${HERE}/read`]: [[200, PAGE]],
      [`${HERE}/folder`]: [
        [409, { detail: "publisher.needs_passkey" }],
        [200, { ...PAGE, publisher: { ...PUBLISHER, folder: "posts" } }],
      ],
      [`${HERE}/folder/options`]: [[200, { options: {} }]],
      [`${HERE}/disconnect`]: [[200, { ...PAGE, publisher: { ...PUBLISHER, connected: false, key_ends: null } }]],
    });
    view();
    const folder = await screen.findByLabelText("Folder for new files");
    const save = screen.getByRole("button", { name: "Change the folder" });
    expect(save).toBeDisabled();
    await userEvent.clear(folder);
    await userEvent.type(folder, ".github");
    expect(screen.getByText(/No hidden folder/)).toBeInTheDocument();
    expect(save).toBeDisabled();
    await userEvent.clear(folder);
    await userEvent.type(folder, "posts");
    await userEvent.click(save);
    expect(await screen.findByText("The folder was changed.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Disconnect and delete the key" }));
    expect(await screen.findByText(/The key was deleted here/)).toBeInTheDocument();
    expect(sent(fetch).map((s) => s.path.slice(HERE.length))).toEqual([
      "/read",
      "/folder",
      "/folder/options",
      "/folder",
      "/disconnect",
    ]);
  });

  it("lets the owner replace the key, and shows an admin only what an admin may do", async () => {
    serve({ [`${HERE}/read`]: [[200, PAGE]] });
    view();
    await userEvent.click(await screen.findByRole("button", { name: "Use another key or repository" }));
    expect(screen.getByRole("heading", { name: "Make a key for this one repository" })).toBeInTheDocument();
    cleanup();
    serve({ [`${HERE}/read`]: [[200, { ...PAGE, may_connect: false }]] });
    view();
    expect(await screen.findByRole("button", { name: "Disconnect and delete the key" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Use another key or repository" })).toBeNull();
    expect(screen.queryByLabelText("Folder for new files")).toBeNull();
    cleanup();
    serve({ [`${HERE}/read`]: [[200, { ...OFF, may_connect: false }]] });
    view();
    expect(await screen.findByText(/Only the owner can set it up/)).toBeInTheDocument();
  });

  it("says when it cannot be read, or needs the database", async () => {
    serve({ [`${HERE}/read`]: [[503, { detail: "publishing.store_unavailable" }]] });
    view();
    expect(await screen.findByRole("alert")).toHaveTextContent("The database did not answer");
    await userEvent.click(screen.getByRole("button", { name: "All project connections" }));
    expect(back).toHaveBeenCalledOnce();
    cleanup();
    serve({ [`${HERE}/read`]: [[200, { ...OFF, available: false }]] });
    view();
    expect(await screen.findByText(/Publishing needs the database/)).toBeInTheDocument();
  });
});

describe("what is typed", () => {
  it.each([
    [{ repo: "", folder: "", key: "" }, null],
    [{ repo: "a/b", folder: "/content/blog/", key: KEY }, null],
    [{ repo: "website", folder: "", key: "" }, /owner\/name/],
    [{ repo: "", folder: "a/../b", key: "" }, /plain folder/],
    [{ repo: "", folder: "a..b", key: "" }, /plain folder/],
    [{ repo: "", folder: "", key: `ghp_${"a".repeat(36)}` }, /classic token/],
    [{ repo: "", folder: "", key: "github_pat_short" }, /whole token/],
  ])("%o", (input, words) => {
    const found = setUpProblem(input);
    if (words === null) expect(found).toBeNull();
    else expect(found).toMatch(words);
  });
});
