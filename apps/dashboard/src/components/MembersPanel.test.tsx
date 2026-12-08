import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, type MembersPage } from "../api";
import { MembersPanel, membersProblem, roleIn, rolesYouGive } from "./MembersPanel";

const OWNER_REF = "0f0f0f0f-0000-4000-8000-000000000001";
const MEMBER_REF = "0f0f0f0f-0000-4000-8000-000000000003";
const INVITE_REF = "0f0f0f0f-0000-4000-8000-0000000000bb";

const ownerPage: MembersPage = {
  switches: true,
  tenant_role: "owner",
  workspaces: [
    { slug: "eva", name: "Eva", role: "owner" },
    { slug: "agent-x", name: "Agent X", role: "owner" },
  ],
  people: [
    { ref: OWNER_REF, name: "Owner Person", disabled: false, you: true, roles: [{ workspace: null, workspace_name: null, role: "owner" }] },
    { ref: MEMBER_REF, name: "Member Person", disabled: false, you: false, roles: [{ workspace: "eva", workspace_name: "Eva", role: "member" }] },
  ],
  invites: [
    {
      ref: INVITE_REF,
      role: "viewer",
      workspace: "eva",
      workspace_name: "Eva",
      created_by_name: "Owner Person",
      created_at: "2026-12-08T09:00:00Z",
      expires_at: "2026-12-11T09:00:00Z",
    },
  ],
};

type Answer = [number, unknown];

function serve(routes: Record<string, Answer | Answer[]>) {
  const queues = new Map(
    Object.entries(routes).map(([key, value]) => [
      key,
      Array.isArray(value[0]) ? [...(value as Answer[])] : [value as Answer],
    ]),
  );
  const fetch = vi.fn((path: string, init?: RequestInit) => {
    const queue = queues.get(`${init?.method ?? "GET"} ${path}`) ?? [];
    const [status, body] = (queue.length > 1 ? queue.shift() : queue[0]) ?? [404, { detail: "missing" }];
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

class FakeCredential {
  constructor(readonly id: string) {}
  toJSON() {
    return { id: this.id };
  }
}

function windowsHello() {
  vi.stubGlobal("PublicKeyCredential", Object.assign(FakeCredential, {
    parseCreationOptionsFromJSON: (o: unknown) => o,
    parseRequestOptionsFromJSON: (o: unknown) => o,
  }));
  const get = vi.fn(() => Promise.resolve(new FakeCredential("c2lnbmVk")));
  vi.stubGlobal("navigator", { credentials: { get, create: vi.fn() }, clipboard: { writeText: vi.fn(() => Promise.resolve()) } });
  vi.stubGlobal("location", { hostname: "localhost", port: "8765" });
  return { get };
}

function bodyOf(fetch: ReturnType<typeof serve>, path: string, nth = 0): unknown {
  const sent = fetch.mock.calls.filter(([p, init]) => p === path && init?.method === "POST")[nth];
  return JSON.parse(sent?.[1]?.body as string);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("MembersPanel", () => {
  it("lists people by name with their role per place, and the invites waiting", async () => {
    serve({ "GET /api/members": [200, ownerPage] });
    render(<MembersPanel />);
    const people = await screen.findByRole("list", { name: "People" });
    expect(within(people).getByText("Owner Person")).toBeInTheDocument();
    expect(within(people).getByText("You")).toBeInTheDocument();
    const member = within(people).getByRole("listitem", { name: "Member Person" });
    expect(within(member).getByRole("combobox", { name: "Role in Eva" })).toHaveValue("member");
    const waiting = screen.getByRole("list", { name: "Invites waiting" });
    expect(within(waiting).getByText("Viewer · Eva")).toBeInTheDocument();
  });

  it("makes an invite with Windows Hello and shows its link once", async () => {
    const hello = windowsHello();
    const link = `http://localhost:8765/invite#${"A".repeat(43)}`;
    const fetch = serve({
      "GET /api/members": [200, ownerPage],
      "POST /api/members/invites": [
        [409, { detail: "members.needs_passkey" }],
        [200, { link, expires_at: "2026-12-11T09:00:00Z", page: ownerPage }],
      ],
      "POST /api/members/invites/options": [200, { options: { challenge: "c" } }],
    });
    render(<MembersPanel />);
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByRole("combobox", { name: "Where" }), "eva");
    await user.selectOptions(screen.getByRole("combobox", { name: "Role" }), "admin");
    await user.click(screen.getByRole("button", { name: "Make an invite link" }));
    expect(await screen.findByRole("textbox", { name: "Invite link" })).toHaveValue(link);
    expect(hello.get).toHaveBeenCalledOnce();
    expect(bodyOf(fetch, "/api/members/invites", 1)).toEqual({ role: "admin", workspace: "eva", credential: { id: "c2lnbmVk" } });
  });

  it("an admin is offered member and viewer roles only, and never the owner's people", async () => {
    const adminPage: MembersPage = {
      ...ownerPage,
      tenant_role: null,
      workspaces: [{ slug: "eva", name: "Eva", role: "admin" }],
    };
    serve({ "GET /api/members": [200, adminPage] });
    render(<MembersPanel />);
    const role = await screen.findByRole("combobox", { name: "Role" });
    expect(within(role).getAllByRole("option").map((o) => o.textContent)).toEqual(["Viewer", "Member"]);
    expect(within(screen.getByRole("combobox", { name: "Where" })).getAllByRole("option").map((o) => o.textContent)).toEqual(["Eva"]);
    const owner = screen.getByRole("listitem", { name: "Owner Person" });
    expect(within(owner).queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Disable" })).not.toBeInTheDocument(); // a whole-team change
  });

  it("revokes an invite without Windows Hello and says why the last owner stays", async () => {
    const fetch = serve({
      "GET /api/members": [200, ownerPage],
      [`POST /api/members/invites/${INVITE_REF}/revoke`]: [200, { ...ownerPage, invites: [] }],
      [`POST /api/members/${OWNER_REF}/role`]: [409, { detail: "members.last_owner" }],
    });
    render(<MembersPanel />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Revoke" }));
    expect(screen.queryByRole("list", { name: "Invites waiting" })).not.toBeInTheDocument();
    const owner = screen.getByRole("listitem", { name: "Owner Person" });
    await user.selectOptions(within(owner).getByRole("combobox", { name: "Role in the whole team" }), "admin");
    expect(await screen.findByRole("alert")).toHaveTextContent("at least one owner");
    expect(bodyOf(fetch, `/api/members/${OWNER_REF}/role`)).toEqual({ workspace: null, role: "admin" });
  });

  it("shows nothing without the laptop database", async () => {
    serve({ "GET /api/members": [200, { ...ownerPage, switches: false, people: [], invites: [] }] });
    const { container } = render(<MembersPanel />);
    await vi.waitFor(() => {
      expect(container).toBeEmptyDOMElement();
    });
  });
});

describe("the role rules the page uses", () => {
  it("takes the higher of the whole-team role and the project role", () => {
    const page: MembersPage = { ...ownerPage, tenant_role: "viewer", workspaces: [{ slug: "eva", name: "Eva", role: "admin" }] };
    expect(roleIn(page, "eva")).toBe("admin");
    expect(roleIn(page, null)).toBe("viewer");
    expect(rolesYouGive(page, "eva")).toEqual(["viewer", "member"]);
    expect(rolesYouGive(page, null)).toEqual([]);
    expect(rolesYouGive(ownerPage, null)).toContain("owner");
    expect(rolesYouGive(ownerPage, "eva")).not.toContain("owner");
  });

  it("explains each refusal in plain words", () => {
    expect(membersProblem(new ApiError("/x", 403, "members.not_allowed"))).toContain("Only an owner");
    expect(membersProblem(new ApiError("/x", 409, "members.not_yourself"))).toContain("your own account");
    expect(membersProblem(new Error("boom"))).toBe("That did not work. Please try again.");
  });
});
