"""Who is acting, without a database (ADR-042 slices 2 and 4): a principal's roles per scope.

- A person's roles come from their active memberships only: revoked ones and other people's count for
  nothing; the highest tenant-wide role wins, and in each workspace the highest role there.
- Someone with no active membership is nobody; someone with workspace roles only has no tenant role
  and is the lowest role (viewer) outside their workspaces.
- A principal that could never exist is refused when made: a system actor with memberships, a person
  without an id, an owner of one workspace.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.principal import is_person, principal_from
from agentzaaheen.core.store import MembershipRow

PERSON = UUID("0f0f0f0f-0000-4000-8000-0000000000aa")
SOMEONE_ELSE = UUID("0f0f0f0f-0000-4000-8000-0000000000ab")
EVA = UUID("00000000-0000-4000-8000-00000000e0a1")
OTHER = UUID("00000000-0000-4000-8000-00000000e0a2")
AT = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def held(project: UUID | None, role: str, *, who: UUID = PERSON, revoked: bool = False) -> MembershipRow:
    return MembershipRow(who, project, role, "user:" + str(SOMEONE_ELSE), AT, AT if revoked else None)  # type: ignore[arg-type]


def test_the_highest_active_role_counts_in_each_scope() -> None:
    found = principal_from(
        PERSON,
        [
            held(None, "viewer"),
            held(None, "admin"),
            held(None, "owner", revoked=True),  # revoked: counts for nothing
            held(EVA, "viewer"),
            held(EVA, "member"),
            held(OTHER, "admin", who=SOMEONE_ELSE),  # someone else's
        ],
    )
    assert found is not None
    assert (found.role, found.tenant_role, found.workspace_roles) == (
        Role.ADMIN,
        Role.ADMIN,
        ((EVA, Role.MEMBER),),
    )
    assert found.role_in(EVA) is Role.ADMIN  # the tenant role is higher there
    assert found.role_in(OTHER) is Role.ADMIN  # a tenant role reaches every workspace


def test_workspace_roles_only_make_a_viewer_outside_with_no_tenant_role() -> None:
    found = principal_from(PERSON, [held(OTHER, "admin"), held(EVA, "member")])
    assert found is not None
    assert (found.role, found.tenant_role) == (Role.VIEWER, None)
    assert found.workspace_roles == tuple(
        sorted(((EVA, Role.MEMBER), (OTHER, Role.ADMIN)), key=lambda p: str(p[0]))
    )
    assert found.in_workspace(OTHER).role is Role.ADMIN


def test_no_active_membership_is_nobody() -> None:
    assert principal_from(PERSON, []) is None
    assert (
        principal_from(PERSON, [held(None, "owner", revoked=True), held(EVA, "admin", revoked=True)]) is None
    )
    assert principal_from(PERSON, [held(None, "owner", who=SOMEONE_ELSE)]) is None


@pytest.mark.parametrize(
    ("made", "why"),
    [
        ({"role": Role.AI_OPERATOR, "tenant_role": Role.VIEWER}, "no memberships"),
        ({"role": Role.AGENT_AUDITOR, "workspace_roles": ((EVA, Role.VIEWER),)}, "no memberships"),
        ({"role": Role.MEMBER}, "user id"),  # a person always has an id
        ({"role": Role.MEMBER, "user_id": PERSON, "tenant_role": Role.AI_OPERATOR}, "person's role"),
        (
            {"role": Role.VIEWER, "user_id": PERSON, "workspace_roles": ((EVA, Role.OWNER),)},
            "admin, member or viewer",
        ),
        (
            {"role": Role.VIEWER, "user_id": PERSON, "workspace_roles": ((EVA, Role.AI_OPERATOR),)},
            "admin, member",
        ),
    ],
)
def test_a_principal_that_could_never_exist_is_refused(made: dict[str, object], why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        Principal.model_validate(made)


def test_how_rows_and_audit_entries_name_each_principal() -> None:
    assert Principal(role=Role.MEMBER, user_id=PERSON).actor == f"user:{PERSON}"
    assert Principal.system(Role.AI_OPERATOR).actor == "system:ai-operator"
    assert Principal.system(Role.AGENT_AUDITOR).actor == "system:agent-auditor"
    assert is_person(f"user:{PERSON}")
    assert not is_person("user:chairman")  # read in old rows, never written
    assert not is_person("system:identity")


def test_a_system_actors_name_is_never_a_persons_role() -> None:
    """ADR-051: "board" names the Board; a membership row saying it gives a person nothing."""
    assert principal_from(PERSON, [held(None, "board")]) is None
    found = principal_from(PERSON, [held(None, "board"), held(EVA, "member")])
    assert found is not None
    assert found.tenant_role is None
