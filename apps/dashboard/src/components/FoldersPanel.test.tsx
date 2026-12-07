import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, type Folder } from "../api";
import { FoldersPanel, leftParts, leftWords, reasonFor, statusWords } from "./FoldersPanel";

const BASE = "/api/workspaces/eva";
const FOLDER: Folder = {
  id: "11111111-2222-4333-8444-555555555555",
  short_id: "11111111",
  path: "C:\\Projects\\Eva",
  setting: "local_only",
  added_at: "2026-12-04T05:00:00Z",
  status: {
    state: "ready",
    setting: "local_only",
    indexed: 214,
    blocked: 3,
    too_big: 1,
    binary: 0,
    online_only: 0,
    unreadable: 0,
    links_not_followed: 0,
    too_deep: 0,
    cut: false,
  },
  indexed_at: "2026-12-04T05:01:00Z",
  paused: false,
};
if (FOLDER.status === null) throw new Error("the test folder has counts");
const STATUS = FOLDER.status;
const FOLDER_PATH = `${BASE}/folders/${FOLDER.id}`;

type Answer = { status?: number; body: unknown };

function serve(answers: Record<string, Answer>, calls: { path: string; init: RequestInit | undefined }[] = []) {
  vi.stubGlobal(
    "fetch",
    vi.fn((path: string, init?: RequestInit) => {
      calls.push({ path, init });
      const found = answers[`${init?.method ?? "GET"} ${path}`];
      if (found === undefined) return Promise.resolve(new Response("{}", { status: 404 }));
      return Promise.resolve(
        new Response(JSON.stringify(found.body), {
          status: found.status ?? 200,
        }),
      );
    }),
  );
  return calls;
}

const NOTHING_LEFT = {
  [`GET ${BASE}/left-laptop`]: { body: { here: true, records: [] } },
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("statusWords", () => {
  it("says the counts in plain words, and Off, not read yet and not ready", () => {
    expect(statusWords(FOLDER)).toBe("Ready: 214 files indexed, 3 blocked, 1 too big.");
    expect(statusWords({ ...FOLDER, setting: "off" })).toBe("Off: nothing is read.");
    expect(statusWords({ ...FOLDER, status: null })).toBe("Not read yet: it is read within 15 minutes.");
    expect(
      statusWords({
        ...FOLDER,
        status: { ...STATUS, state: "not_ready" as const },
      }),
    ).toMatch(/^Not ready/);
    expect(statusWords({ ...FOLDER, status: { ...STATUS, cut: true } })).toMatch(/first 20,000 files/);
  });

  it("explains refusals by their code", () => {
    expect(reasonFor(new ApiError("/x", 422, "bridge.folder_refused"))).toMatch(/home folder/);
    expect(reasonFor(new ApiError("/x", 422, "bridge.something_new"))).toBe("Refused (bridge.something_new).");
  });
});

describe("FoldersPanel", () => {
  it("says folders are the laptop's only, on our server", async () => {
    serve({ [`GET ${BASE}/folders`]: { body: { here: false, folders: [] } } });
    render(<FoldersPanel slug="eva" name="Eva" />);
    expect(await screen.findByText(/only be connected on your laptop/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Connect/ })).not.toBeInTheDocument();
  });

  it("lists connected folders with their counts and says nothing left the laptop", async () => {
    serve({
      [`GET ${BASE}/folders`]: { body: { here: true, folders: [FOLDER] } },
      ...NOTHING_LEFT,
    });
    render(<FoldersPanel slug="eva" name="Eva" />);
    const list = await screen.findByRole("list", { name: "Connected folders" });
    expect(within(list).getByText("C:\\Projects\\Eva")).toBeInTheDocument();
    expect(within(list).getByText("Ready: 214 files indexed, 3 blocked, 1 too big.")).toBeInTheDocument();
    expect(await screen.findByText(/has left this laptop/)).toBeInTheDocument();
  });

  it("offers Off, Local only and Your model host (explained when picked); Cloud is greyed out", async () => {
    const calls = serve({
      [`GET ${BASE}/folders`]: { body: { here: true, folders: [] } },
      [`POST ${BASE}/folders`]: { status: 403, body: { detail: "folders.passkey_failed" } },
      ...NOTHING_LEFT,
    });
    render(<FoldersPanel slug="eva" name="Eva" />);
    expect(await screen.findByLabelText("Cloud (later)")).toBeDisabled();
    expect(screen.getByLabelText("Local only")).toBeChecked();
    expect(screen.queryByText(/up to 3 short passages/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Your model host (private)"));
    expect(screen.getByText(/up to 3 short passages/)).toHaveTextContent(/never a cloud model/);
    fireEvent.change(screen.getByLabelText("Folder path"), { target: { value: "C:\\Projects\\Eva" } });
    fireEvent.click(screen.getByRole("button", { name: "Connect with Windows Hello" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Windows Hello did not confirm/);
    const posted = calls.find((c) => c.init?.method === "POST");
    expect(JSON.parse(posted?.init?.body as string)).toMatchObject({ setting: "our_server" });
  });

  it("an Our server folder can be looked inside and set to the other two settings", async () => {
    const ours: Folder = { ...FOLDER, setting: "our_server", status: { ...STATUS, setting: "our_server" } };
    serve({
      [`GET ${BASE}/folders`]: { body: { here: true, folders: [ours] } },
      ...NOTHING_LEFT,
    });
    render(<FoldersPanel slug="eva" name="Eva" />);
    const list = await screen.findByRole("list", { name: "Connected folders" });
    expect(within(list).getByText("Your model host (private)", { selector: "span" })).toBeInTheDocument();
    expect(within(list).getByRole("button", { name: "Set to Off" })).toBeInTheDocument();
    expect(within(list).getByRole("button", { name: "Set to Local only (Windows Hello)" })).toBeInTheDocument();
    expect(within(list).queryByRole("button", { name: /Set to Your model host/ })).not.toBeInTheDocument();
    expect(within(list).getByRole("button", { name: "Look inside" })).toBeInTheDocument();
    expect(within(list).queryByText(/^Paused:/)).not.toBeInTheDocument();
  });

  it("says a folder approved for another model host is paused until approved again", async () => {
    const paused: Folder = {
      ...FOLDER,
      setting: "our_server",
      status: { ...STATUS, setting: "our_server" },
      paused: true,
    };
    serve({
      [`GET ${BASE}/folders`]: { body: { here: true, folders: [paused] } },
      ...NOTHING_LEFT,
    });
    render(<FoldersPanel slug="eva" name="Eva" />);
    const list = await screen.findByRole("list", { name: "Connected folders" });
    expect(within(list).getByText(/^Paused:/)).toHaveTextContent(/approve the host in use/);
  });

  it("says each passage that left, or was stopped, in plain words", async () => {
    const sent = {
      folder_short_id: "11111111",
      kind: "passage",
      destination: "our_server",
      why: "chat.question",
      approved_by: "user:chairman",
      scan: "clean",
      at: "2026-12-04T09:00:00Z",
    };
    expect(leftWords(sent)).toMatch(/went to your private model host with a chat question/);
    expect(leftWords({ ...sent, scan: "blocked" })).toMatch(/was stopped: .* never left/);
    expect(leftWords({ ...sent, why: "agent.run" })).toMatch(/went to your private model host for an agent's task/);
    serve({
      [`GET ${BASE}/folders`]: { body: { here: true, folders: [FOLDER] } },
      [`GET ${BASE}/left-laptop`]: { body: { here: true, records: [sent, sent, { ...sent, scan: "blocked" }] } },
    });
    render(<FoldersPanel slug="eva" name="Eva" />);
    const left = await screen.findByRole("region", { name: "What left this laptop" });
    expect(await within(left).findAllByText(/went to your private model host/)).toHaveLength(2);
    expect(within(left).getByText(/was stopped/)).toBeInTheDocument();
  });

  it("asks for Windows Hello when the server says the pick needs it, and says why it failed otherwise", async () => {
    const calls = serve({
      [`GET ${BASE}/folders`]: { body: { here: true, folders: [] } },
      [`POST ${BASE}/folders`]: {
        status: 422,
        body: { detail: "bridge.folder_refused" },
      },
      ...NOTHING_LEFT,
    });
    render(<FoldersPanel slug="eva" name="Eva" />);
    fireEvent.change(await screen.findByLabelText("Folder path"), {
      target: { value: "C:\\" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Connect with Windows Hello" }));
    expect(await screen.findByRole("status")).toHaveTextContent(/a whole drive/);
    const posted = calls.find((c) => c.init?.method === "POST");
    expect(JSON.parse(posted?.init?.body as string)).toEqual({
      path: "C:\\",
      setting: "local_only",
    });
  });

  it("shows a blocked file's reason and an unblock button, and a file's text as plain text", async () => {
    serve({
      [`GET ${BASE}/folders`]: { body: { here: true, folders: [FOLDER] } },
      [`GET ${FOLDER_PATH}/list?path=`]: {
        body: {
          folder: "",
          cut: false,
          entries: [
            {
              name: ".env",
              kind: "file",
              size: 20,
              refused: "bridge.blocked_name",
              why: "It looks like a key.",
            },
            {
              name: "notes.md",
              kind: "file",
              size: 40,
              refused: null,
              why: null,
            },
          ],
        },
      },
      [`GET ${FOLDER_PATH}/read?path=notes.md`]: {
        body: {
          name: "notes.md",
          text: "<img src=x onerror=alert(1)> plan",
          cut: false,
        },
      },
      ...NOTHING_LEFT,
    });
    const { container } = render(<FoldersPanel slug="eva" name="Eva" />);
    fireEvent.click(await screen.findByRole("button", { name: "Look inside" }));
    const contents = await screen.findByRole("list", {
      name: "Folder contents",
    });
    expect(within(contents).getByText("· It looks like a key.")).toBeInTheDocument();
    expect(within(contents).getByRole("button", { name: /Unblock this file/ })).toBeInTheDocument();
    expect(within(contents).queryByRole("button", { name: ".env" })).not.toBeInTheDocument();
    fireEvent.click(within(contents).getByRole("button", { name: "notes.md" }));
    expect(await screen.findByText(/<img src=x onerror=alert\(1\)> plan/)).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
  });

  it("shows the folder's setting as the pressed choice, and a change asks the server (Cloud greyed out)", async () => {
    const calls = serve({
      [`GET ${BASE}/folders`]: { body: { here: true, folders: [FOLDER] } },
      [`POST ${FOLDER_PATH}/setting`]: { body: { here: true, folders: [{ ...FOLDER, setting: "off" }] } },
      ...NOTHING_LEFT,
    });
    render(<FoldersPanel slug="eva" name="Eva" />);
    const choices = await screen.findByRole("group", { name: "Where the folder may be read" });
    expect(within(choices).getByRole("button", { name: /^Local only/ })).toHaveAttribute("aria-pressed", "true");
    expect(within(choices).getByRole("button", { name: "Set to Your model host (private) (Windows Hello)" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(within(choices).getByRole("button", { name: "Cloud (later)" })).toBeDisabled();
    fireEvent.click(within(choices).getByRole("button", { name: /^Local only/ })); // already on: nothing is asked
    expect(calls.some((c) => c.init?.method === "POST")).toBe(false);
    fireEvent.click(within(choices).getByRole("button", { name: "Set to Off" }));
    expect(await screen.findByText("Set to Off.")).toBeInTheDocument();
    const posted = calls.find((c) => c.init?.method === "POST");
    expect(posted?.path).toBe(`${FOLDER_PATH}/setting`);
    expect(JSON.parse(posted?.init?.body as string)).toMatchObject({ setting: "off" });
  });

  it("lays out what left the laptop as when, what and where to", () => {
    const sent = {
      folder_short_id: "11111111",
      kind: "passage",
      destination: "our_server",
      why: "chat.question",
      approved_by: "user:chairman",
      scan: "clean",
      at: "2026-12-04T09:00:00Z",
    };
    const parts = leftParts(sent);
    expect(parts.where).toBe("Your model host (private)");
    expect(leftWords(sent)).toBe(`${parts.when}: ${parts.what}`);
    expect(leftParts({ ...sent, scan: "blocked" }).where).toBe("Stayed on this laptop");
  });

  it("disconnects without Windows Hello", async () => {
    const calls = serve({
      [`GET ${BASE}/folders`]: { body: { here: true, folders: [FOLDER] } },
      [`DELETE ${FOLDER_PATH}`]: { body: { here: true, folders: [] } },
      ...NOTHING_LEFT,
    });
    render(<FoldersPanel slug="eva" name="Eva" />);
    fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
    expect(await screen.findByText("Folder disconnected.")).toBeInTheDocument();
    expect(calls.some((c) => c.init?.method === "DELETE" && c.path === FOLDER_PATH)).toBe(true);
  });
});
