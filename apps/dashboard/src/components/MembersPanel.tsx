// Members (ADR-042 slice 4) on the Customize page: who is in, with their role for the whole team or for one
// project, the invites still waiting, and making a new invite. Owners and admins manage people in the
// places they run: an admin gives and takes member and viewer roles; only an owner makes or changes admins
// and owners. Inviting, giving a higher role and disabling someone ask for your own Windows Hello; lowering
// a role and revoking an invite do not. The server checks every change again; the page only offers what
// your role allows. An invite's link is shown once: send it to the person yourself (we send no email).
import { Check, Copy, Link2, ShieldCheck, TriangleAlert, UserMinus, UserPlus, Users, X } from "lucide-react";
import { useEffect, useState } from "react";

import { ApiError, api, type MemberPerson, type MembersPage, type RoleName } from "../api";
import { ago, formatWhen } from "../format";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import { useSettings } from "../settings";
import { BUTTON, BUTTON_DANGER, BUTTON_GHOST, BUTTON_PRIMARY, FIELD, LABEL, NOTE_PLAIN } from "./ui/controlStyles";
import { KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";
import { StateTag } from "./ui/StateTag";

const RANK: Record<RoleName, number> = { viewer: 0, member: 1, admin: 2, owner: 3 };
const ROLE_LABEL: Record<RoleName, string> = { owner: "Owner", admin: "Admin", member: "Member", viewer: "Viewer" };
const WHOLE_TEAM = "";

const PROBLEM: Record<string, string> = {
  "members.needs_passkey": "This needs Windows Hello again. Please try again.",
  "members.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "members.not_allowed": "Your role can't make that change. Only an owner changes admins and owners.",
  "members.unknown": "That person or invite is no longer there. Reload the page.",
  "members.bad_role": "That role can't be given there. An owner is always for the whole team.",
  "members.last_owner": "Agent Zaaheen must always keep at least one owner. Make someone else an owner first.",
  "members.not_yourself": "You can't disable your own account.",
  "members.read_only": "Members need the database. Start the dashboard with --switches.",
  "members.store_unavailable": "The database did not answer. Is it running?",
  "workspace.not_found": "That project is not one of yours.",
};

export function membersProblem(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  return (code && PROBLEM[code]) ?? notDone(code);
}

// Your role in one place: the higher of your whole-team role and your role in that project.
export function roleIn(page: MembersPage, workspace: string | null): RoleName | null {
  const team = page.tenant_role;
  const there = workspace === null ? null : (page.workspaces.find((w) => w.slug === workspace)?.role ?? null);
  if (team === null) return there;
  if (there === null) return team;
  return RANK[team] >= RANK[there] ? team : there;
}

// The roles you may give in one place (an owner is whole-team only).
export function rolesYouGive(page: MembersPage, workspace: string | null): RoleName[] {
  const mine = roleIn(page, workspace);
  if (mine === "owner") return workspace === null ? ["viewer", "member", "admin", "owner"] : ["viewer", "member", "admin"];
  if (mine === "admin") return ["viewer", "member"];
  return [];
}

// Whether you may change a role that is `current` now (an admin's or owner's is the owner's alone).
function mayChange(page: MembersPage, workspace: string | null, current: RoleName): boolean {
  const mine = roleIn(page, workspace);
  return mine === "owner" || (mine === "admin" && RANK[current] < RANK.admin);
}

export function MembersPanel() {
  const [page, setPage] = useState<MembersPage | "failed" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [link, setLink] = useState<{ url: string; expires: string } | null>(null);

  useEffect(() => {
    let live = true;
    api.members().then(
      (found) => {
        if (live) setPage(found);
      },
      () => {
        if (live) setPage("failed");
      },
    );
    return () => {
      live = false;
    };
  }, []);

  if (page === null) return null;
  if (page === "failed") {
    return <p className="text-[13px] text-muted">Members could not be loaded. Reload the page to try again.</p>;
  }
  if (!page.switches) return null;
  const current = page;

  function change(work: Promise<MembersPage>) {
    setBusy(true);
    setError(null);
    work.then(
      (next) => {
        setPage(next);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(membersProblem(failure));
        setBusy(false);
      },
    );
  }

  function invite(role: string, workspace: string | null) {
    setBusy(true);
    setError(null);
    setLink(null);
    withPasskeyIfNeeded(
      () => api.invite(role, workspace),
      () => api.inviteOptions(role, workspace),
      (credential) => api.invite(role, workspace, credential),
    ).then(
      (made) => {
        setPage(made.page);
        setLink({ url: made.link, expires: made.expires_at });
        setBusy(false);
      },
      (failure: unknown) => {
        setError(membersProblem(failure));
        setBusy(false);
      },
    );
  }

  function setRole(person: MemberPerson, workspace: string | null, role: string | null) {
    change(
      withPasskeyIfNeeded(
        () => api.changeRole(person.ref, workspace, role),
        () => api.roleOptions(person.ref, workspace, role),
        (credential) => api.changeRole(person.ref, workspace, role, credential),
      ),
    );
  }

  function disable(person: MemberPerson) {
    change(
      withPasskeyIfNeeded(
        () => api.disableMember(person.ref),
        () => api.disableOptions(person.ref),
        (credential) => api.disableMember(person.ref, credential),
      ),
    );
  }

  const places: { value: string; label: string }[] = [
    ...(rolesYouGive(current, null).length > 0 ? [{ value: WHOLE_TEAM, label: "The whole team" }] : []),
    ...current.workspaces
      .filter((w) => rolesYouGive(current, w.slug).length > 0)
      .map((w) => ({ value: w.slug, label: w.name })),
  ];
  const manages = places.length > 0;
  const active = current.people.filter((p) => !p.disabled);

  return (
    <div className="flex flex-col gap-3">
      <Panel
        title={<KeyTitle icon={Users}>Members</KeyTitle>}
        meta={`${String(active.length)} ${active.length === 1 ? "person" : "people"}`}
        bodyClassName="flex flex-col gap-3 p-4"
      >
        <p className="text-[13px] text-body">
          Owners run everything. Admins approve and change things in their projects. Members read, ask and request.
          Viewers only read. A role for the whole team counts in every project.
        </p>
        {error !== null && (
          <p role="alert" className="flex items-start gap-1.5 text-[13px] text-alert">
            <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
            {error}
          </p>
        )}
        <ul className="flex flex-col divide-y divide-line" aria-label="People">
          {current.people.map((person) => (
            <PersonRow
              key={person.ref}
              page={current}
              person={person}
              busy={busy}
              onRole={(workspace, role) => {
                setRole(person, workspace, role);
              }}
              onDisable={() => {
                disable(person);
              }}
            />
          ))}
        </ul>
      </Panel>

      {manages && (
        <Panel title={<KeyTitle icon={UserPlus}>Invite someone</KeyTitle>} bodyClassName="flex flex-col gap-3 p-4">
          <InviteForm page={current} places={places} busy={busy} onInvite={invite} />
          {link !== null && <InviteLinkNote url={link.url} expires={link.expires} />}
          {current.invites.length > 0 && (
            <div>
              <h3 className="mb-1.5 text-xs text-muted">Waiting to be used</h3>
              <ul className="flex flex-col divide-y divide-line" aria-label="Invites waiting">
                {current.invites.map((invite) => (
                  <li key={invite.ref} className="flex flex-wrap items-center gap-3 py-2 first:pt-0 last:pb-0">
                    <Link2 className="size-4 shrink-0 text-muted" aria-hidden="true" />
                    <div className="min-w-0 flex-1">
                      <p className="text-[13.5px] text-ink">
                        {ROLE_LABEL[invite.role]} · {invite.workspace_name ?? "The whole team"}
                      </p>
                      <p className="text-[12.5px] text-muted">
                        Made by {invite.created_by_name || "someone"} {ago(invite.created_at)}
                      </p>
                    </div>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        change(api.revokeInvite(invite.ref));
                      }}
                      className={BUTTON_GHOST}
                    >
                      <X className="size-3.5" aria-hidden="true" />
                      Revoke
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Panel>
      )}
    </div>
  );
}

interface PersonProps {
  page: MembersPage;
  person: MemberPerson;
  busy: boolean;
  onRole: (workspace: string | null, role: string | null) => void;
  onDisable: () => void;
}

function PersonRow({ page, person, busy, onRole, onDisable }: PersonProps) {
  const highest = person.roles.reduce<RoleName>((top, r) => (RANK[r.role] > RANK[top] ? r.role : top), "viewer");
  const mayDisable =
    !person.you && !person.disabled && (page.tenant_role === "owner" || (page.tenant_role === "admin" && RANK[highest] < RANK.admin));
  return (
    <li aria-label={person.name} className="flex flex-col gap-2 py-2.5 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[13.5px] font-medium text-ink">{person.name}</span>
        {person.you && (
          <StateTag tone="ok" icon={Check}>
            You
          </StateTag>
        )}
        {person.disabled && (
          <StateTag tone="alert" icon={UserMinus}>
            Disabled
          </StateTag>
        )}
        {mayDisable && (
          <button type="button" disabled={busy} onClick={onDisable} className={`${BUTTON_DANGER} ml-auto`}>
            <UserMinus className="size-3.5" aria-hidden="true" />
            Disable
          </button>
        )}
      </div>
      {!person.disabled && (
        <ul className="flex flex-col gap-1.5" aria-label={`${person.name}'s roles`}>
          {person.roles.map((r) => {
            const may = mayChange(page, r.workspace, r.role);
            const choices = rolesYouGive(page, r.workspace);
            return (
              <li key={r.workspace ?? WHOLE_TEAM} className="flex flex-wrap items-center gap-2 text-[13px] text-body">
                <ShieldCheck className="size-3.5 shrink-0 text-muted" aria-hidden="true" />
                <span className="min-w-[9rem]">{r.workspace_name ?? "The whole team"}</span>
                {may ? (
                  <>
                    <select
                      aria-label={`Role in ${r.workspace_name ?? "the whole team"}`}
                      value={r.role}
                      disabled={busy}
                      onChange={(event) => {
                        onRole(r.workspace, event.target.value);
                      }}
                      className={`${FIELD} w-auto py-1`}
                    >
                      {(choices.includes(r.role) ? choices : [r.role, ...choices]).map((role) => (
                        <option key={role} value={role}>
                          {ROLE_LABEL[role]}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        onRole(r.workspace, null);
                      }}
                      className={BUTTON_GHOST}
                    >
                      Take away
                    </button>
                  </>
                ) : (
                  <span className="font-medium text-ink">{ROLE_LABEL[r.role]}</span>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </li>
  );
}

interface InviteProps {
  page: MembersPage;
  places: { value: string; label: string }[];
  busy: boolean;
  onInvite: (role: string, workspace: string | null) => void;
}

function InviteForm({ page, places, busy, onInvite }: InviteProps) {
  const [place, setPlace] = useState(places[0]?.value ?? WHOLE_TEAM);
  const workspace = place === WHOLE_TEAM ? null : place;
  // An owner is never invited: one is made from someone already in.
  const roles: string[] = rolesYouGive(page, workspace).filter((r) => r !== "owner");
  const [role, setRole] = useState("member");
  const chosen = roles.includes(role) ? role : (roles[0] ?? "viewer");
  return (
    <form
      className="flex flex-wrap items-end gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        onInvite(chosen, workspace);
      }}
    >
      <label>
        <span className={LABEL}>Where</span>
        <select
          value={place}
          onChange={(event) => {
            setPlace(event.target.value);
          }}
          className={`${FIELD} w-auto`}
        >
          {places.map((p) => (
            <option key={p.value} value={p.value}>
              {p.label}
            </option>
          ))}
        </select>
      </label>
      <label>
        <span className={LABEL}>Role</span>
        <select
          value={chosen}
          onChange={(event) => {
            setRole(event.target.value);
          }}
          className={`${FIELD} w-auto`}
        >
          {roles.map((r) => (
            <option key={r} value={r}>
              {ROLE_LABEL[r as RoleName]}
            </option>
          ))}
        </select>
      </label>
      <button type="submit" disabled={busy || roles.length === 0} className={BUTTON_PRIMARY}>
        <UserPlus className="size-4" aria-hidden="true" />
        Make an invite link
      </button>
    </form>
  );
}

function InviteLinkNote({ url, expires }: { url: string; expires: string }) {
  const [copied, setCopied] = useState(false);
  const zone = useSettings().time_zone;
  return (
    <div role="status" className={`flex flex-col gap-2 ${NOTE_PLAIN}`}>
      <p>
        Send this link to the person yourself. It works once, until{" "}
        <time dateTime={expires}>{formatWhen(expires, zone)}</time>, and is shown only
        now.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <input readOnly aria-label="Invite link" value={url} className={`${FIELD} min-w-0 flex-1 font-mono text-xs`} />
        <button
          type="button"
          onClick={() => {
            void navigator.clipboard.writeText(url).then(() => {
              setCopied(true);
            });
          }}
          className={BUTTON}
        >
          {copied ? <Check className="size-3.5" aria-hidden="true" /> : <Copy className="size-3.5" aria-hidden="true" />}
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
    </div>
  );
}
