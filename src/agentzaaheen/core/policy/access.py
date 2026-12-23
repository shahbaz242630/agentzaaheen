"""Who may do what, from which channel (SECURITY §7, threats AU-2 and AG-7; ADR-042).

One table, :data:`ACCESS`, names for each operation the lowest role that may
do it and whether it needs a passkey step-up. Roles rank owner > admin >
member > viewer. The rule follows the *direction of risk*:
    * a member may read, ask, post, request and pull the brake (snooze, pause,
      freeze, switch off); every other risk-reducing change (reject, refuse,
      remove, add a project or an agent) and STOP ALL (the whole tenant) need
      an admin or owner; a viewer may only read;
    * operations that increase risk (approve, resume, raise a cap, connect a
      key, give a tool) need an admin or owner, the dashboard **and** that
      person's own passkey step-up no older than 15 minutes. Erasing a
      workspace and the tenant's settings are the owner's alone;
    * a person's own account (:data:`OWN_ACCOUNT_OPS`: adding, removing and
      renaming their own passkeys) is every person's, a viewer's too; adding
      and removing still need their own fresh step-up.

Telegram, voice and ntfy are the owner's only, until a later ADR binds those
channels to people. Claude (``ai-operator``) may only read, and only over MCP;
the agent auditor may only pause, from the system; the Board (ADR-051,
ADR-SEC-023) may only decide a chain result, from the system, never with a
passkey (what it may decide is narrowed again by ``policy.board_list``).
Anything not listed is denied.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

STEP_UP_MAX_AGE = timedelta(minutes=15)


class Role(StrEnum):
    """Who is asking: a person's role in the tenant, or one of the three system actors."""

    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"
    VIEWER = "viewer"
    AI_OPERATOR = "ai-operator"
    AGENT_AUDITOR = "agent-auditor"
    BOARD = "board"  # Claude via the API, deciding routine work by the code's list (ADR-051)


# People's roles, lowest first: a higher role may do everything a lower one may.
PEOPLE: tuple[Role, ...] = (Role.VIEWER, Role.MEMBER, Role.ADMIN, Role.OWNER)


class Channel(StrEnum):
    """Where the request came from. Only the dashboard is high-assurance."""

    DASHBOARD = "dashboard"
    TELEGRAM = "telegram"
    VOICE = "voice"
    NTFY = "ntfy"
    MCP = "mcp"
    SYSTEM = "system"


class Operation(StrEnum):
    """Things a person or operator can ask Agent Zaaheen to do."""

    VIEW = "view"
    REJECT_ACTION = "reject_action"
    SNOOZE = "snooze"
    PAUSE_AGENT = "pause_agent"
    FREEZE_PROJECT = "freeze_project"
    STOP_ALL = "stop_all"
    APPROVE_ACTION = "approve_action"
    RESUME = "resume"
    PROMOTE_KNOWLEDGE = "promote_knowledge"
    EDIT_POLICY = "edit_policy"
    GRANT_PII_ACCESS = "grant_pii_access"
    SWITCH_OFF = "switch_off"  # a registry item (ADR-030)
    REQUEST_ON = "request_on"  # ask for a registry item to be switched on
    WITHDRAW_REQUEST = "withdraw_request"
    REFUSE_REQUEST = "refuse_request"
    APPROVE_REGISTRY = "approve_registry"  # switch a registry item on (ADR-SEC-007): needs a fresh passkey
    ASSIGN_AGENT = "assign_agent"  # give a workspace an agent: it starts off, with no cap (ADR-039)
    LOWER_CAP = "lower_cap"  # a lower spending cap, for an agent or a workspace
    RAISE_CAP = "raise_cap"  # a higher (or first) spending cap: needs a fresh passkey
    # Removing a project (ADR-039). Archiving stops everything but deletes the saved keys, which cannot be
    # undone, so it needs a fresh passkey like the other two.
    ARCHIVE_WORKSPACE = "archive_workspace"
    ADD_WORKSPACE = "add_workspace"  # a new project: nothing in it is switched on and it cannot spend
    RESTORE_WORKSPACE = "restore_workspace"
    ERASE_WORKSPACE = "erase_workspace"  # delete an archived workspace's data for good
    ASK_SCOUT = "ask_scout"  # read a workspace's repository and write advice; nothing switches on
    # Give an agent a task (Agents tab, 12 Dec 2026): it runs under the agent's switches and caps, and an
    # acting tool still only proposes; it spends from the cap, so a viewer, who only reads, may not.
    GIVE_TASK = "give_task"
    # Custom MCP servers (ADR-041 slice 1): adding is only a request, a test only lists tools.
    ADD_CUSTOM_MCP = "add_custom_mcp"
    TEST_CUSTOM_MCP = "test_custom_mcp"
    REMOVE_CUSTOM_MCP = "remove_custom_mcp"
    # Slice 2: approving widens what could be used, and a key is a secret, so both need a fresh passkey;
    # switching one off only takes power away.
    APPROVE_CUSTOM_MCP = "approve_custom_mcp"
    SAVE_CUSTOM_MCP_KEY = "save_custom_mcp_key"
    SWITCH_OFF_CUSTOM_MCP = "switch_off_custom_mcp"
    # Slice 3b-1b: giving an agent a custom tool widens its reach (a passkey); taking one away does not.
    GIVE_MCP_TOOL = "give_mcp_tool"
    TAKE_MCP_TOOL = "take_mcp_tool"
    # Custom plugins (ADR-041 slice 4a): an upload is kept for review only (nothing in it runs or can be
    # used); removing takes away. Approving its skills (slice 4b) will need a passkey.
    UPLOAD_CUSTOM_PLUGIN = "upload_custom_plugin"
    REMOVE_CUSTOM_PLUGIN = "remove_custom_plugin"
    # Slice 4b: approving a plugin's skills widens what the chat reads (a passkey); switching off does not.
    APPROVE_CUSTOM_PLUGIN = "approve_custom_plugin"
    SWITCH_OFF_CUSTOM_PLUGIN = "switch_off_custom_plugin"
    # Connecting a connector from the dashboard (F21): storing a key, or a new one, gives a workspace a
    # live read, so it needs a fresh passkey; disconnecting or removing one only takes it away.
    CONNECT_CONNECTOR = "connect_connector"
    ROTATE_CONNECTOR_KEY = "rotate_connector_key"
    DISCONNECT_CONNECTOR = "disconnect_connector"
    REMOVE_CONNECTOR = "remove_connector"
    # ADR-042 slice 2: changes that used to check only the passkey now name their operation too.
    SAVE_KEY = "save_key"  # the Claude key, our server's token or its model key, into the vault
    EDIT_TENANT_SETTINGS = "edit_tenant_settings"  # the tenant's own names, time zone and briefing times
    REMOVE_FOLDER = "remove_folder"  # forget a laptop folder, or switch it off: less access
    POST_MESSAGE = "post_message"  # a person's own message on a workspace's board
    PROPOSE_AGAIN = "propose_again"  # copy a failed proposal into a new one, still to be approved
    # ADR-045 E4: letting an agent draft email replies widens what it can do (a passkey); taking it away
    # does not. Reading an email draft (the customer's email and the reply) is for the approvers only, and
    # an edit is a new proposal by that person: neither sends anything.
    GIVE_EMAIL_DRAFT = "give_email_draft"
    TAKE_EMAIL_DRAFT = "take_email_draft"
    READ_EMAIL_DRAFT = "read_email_draft"
    EDIT_EMAIL_DRAFT = "edit_email_draft"
    # ADR-SEC-002 (ADR-045 E5): a mailbox's sender connection lets approved replies leave (a passkey);
    # disconnecting it only stops sends. Sending one approved reply is that person's passkey on exactly that
    # email: an admin's or the owner's, and a severe (L4) one the owner's alone.
    CONNECT_EMAIL_SENDER = "connect_email_sender"
    DISCONNECT_EMAIL_SENDER = "disconnect_email_sender"
    SEND_EMAIL = "send_email"
    SEND_SEVERE_EMAIL = "send_severe_email"
    # ADR-042 amendment a, a workspace's email triage lists (ADR-045 E3). Reading them is a member's. A change
    # that only raises classes (a VIP added, a routine category or a language removed) is an admin's; one that
    # lowers the ladder (a routine category or a language added, a VIP removed) also needs their passkey.
    READ_EMAIL_SETTINGS = "read_email_settings"
    RAISE_EMAIL_TRIAGE = "raise_email_triage"
    LOWER_EMAIL_TRIAGE = "lower_email_triage"
    # The Email tab (0059, 12 Dec 2026): a person's own mark that an email waiting for them was dealt with
    # or was not important. It takes the email off "Needs you"; its class, alerts and record never change.
    MARK_EMAIL = "mark_email"
    # 19 Dec 2026: "Mark all as Not important" takes every email waiting for a person off the list at once,
    # old ones too, unseen one by one: an admin's or the owner's, with their passkey for exactly that press
    # (the workspace, the mark and up to when). Undo needs no passkey: it only puts emails back (MARK_EMAIL).
    MARK_EMAIL_ALL = "mark_email_all"
    # ADR-SEC-002 amendment d (19 Dec 2026): a person writes a reply to one email themselves on the Email tab.
    # It becomes the same reply draft (a proposal) agents make, checked by the same draft rules, and leaves
    # only through approve and send (SEND_EMAIL, that person's passkey on exactly that email).
    WRITE_EMAIL_REPLY = "write_email_reply"
    # ADR-SEC-020: reading an Outlook connection's shared mailboxes. Opting in when connecting, and listing a
    # shared mailbox to read, widen what is read: the owner's alone, with their passkey. Removing one is the
    # owner's too, with their passkey (the decision keeps the list in the owner's hands both ways).
    ADD_SHARED_MAILBOX = "add_shared_mailbox"
    REMOVE_SHARED_MAILBOX = "remove_shared_mailbox"
    # ADR-042 slice 3: a person's own passkeys (never anyone else's). Adding one is a new way into the
    # account, and removing one could lock its owner out or leave only a stolen device in: both need a
    # step-up with one of that person's own passkeys (removing: a *different* one). A name changes nothing.
    ADD_PASSKEY = "add_passkey"
    REMOVE_PASSKEY = "remove_passkey"
    RENAME_PASSKEY = "rename_passkey"
    # ADR-046 slice 4, Customize → Models. Adding a host gives the install a new place to send words (and
    # seals its key), and moving a job sends that job's words elsewhere: both need a fresh passkey. Only the
    # owner may say customer data may go to a host (TRUST, Decision 3). A test sends only fixed words;
    # removing a host or taking its trust away only takes power away.
    ADD_MODEL_HOST = "add_model_host"
    TEST_MODEL_HOST = "test_model_host"
    TRUST_MODEL_HOST = "trust_model_host"
    UNTRUST_MODEL_HOST = "untrust_model_host"
    ASSIGN_MODEL_JOB = "assign_model_job"
    REMOVE_MODEL_HOST = "remove_model_host"
    # White label G24, Customize -> Customer names: making the name key and filling it with fingerprints of
    # our customers' names (from Paddle, Stripe, email senders or typed). More names only make every leak
    # check stricter, so neither needs a passkey; both are an admin's, as running the place.
    TURN_ON_NAME_CHECK = "turn_on_name_check"
    FILL_NAME_CHECK = "fill_name_check"
    # Chairman, 8 Dec 2026: while the name list is empty, email replies are held as with no list. Saying "we
    # have no customer names" lets them through, so it lowers safety: the owner's alone, with their own
    # passkey. Taking that word back holds replies again: an admin's, at once.
    CONFIRM_NO_CUSTOMER_NAMES = "confirm_no_customer_names"
    WITHDRAW_NO_CUSTOMER_NAMES = "withdraw_no_customer_names"
    # 14 Dec 2026: taking a name off the list (a company that emailed us, our own people: never customers)
    # lets text holding it through to cloud models and replies, so it lowers safety: the owner's alone, with
    # their own passkey. The server's terminal does the same for whoever already holds the database.
    REMOVE_CUSTOMER_NAMES = "remove_customer_names"
    # ADR-042 slice 4, the Members page. Inviting someone, or giving a person a role (or a higher one), lets
    # one more person in: an admin's, with their passkey, for members and viewers in their own scope.
    # Taking a member's or viewer's role away, or revoking an invite, only closes doors (an admin's).
    # Disabling a person is for good (a new invite makes a new person), so it needs a passkey too.
    # Anything that gives, changes or takes away an admin's or owner's role (inviting an admin included,
    # or disabling one) is the owner's alone.
    INVITE_PERSON = "invite_person"
    REVOKE_INVITE = "revoke_invite"
    RAISE_ROLE = "raise_role"
    LOWER_ROLE = "lower_role"
    DISABLE_PERSON = "disable_person"
    CHANGE_ADMIN = "change_admin"
    # ADR-047 slice 1: a restored or rehearsal copy starts in standby (reads no mail, sends nothing, runs no
    # timed job). Going live lets it read the mailboxes and reach people, so it is the owner's alone, with
    # their own passkey: two live copies would answer the same customers twice.
    LEAVE_STANDBY = "leave_standby"
    # ADR-SEC-019 (ADR-048 step 2): the chat asks before it acts. "Always allow" lets one kind of action on
    # one exact target run again without asking, for 30 days: it raises risk, so it is an admin's, with
    # their passkey. Revoking one only takes power away: a brake, a member's. The test note is the one
    # action kind of step 2 (behind a flag): it writes an audit entry and changes nothing else.
    ALWAYS_ALLOW_CHAT_ACTION = "always_allow_chat_action"
    REVOKE_CHAT_ALLOW = "revoke_chat_allow"
    CHAT_TEST_NOTE = "chat_test_note"
    # ADR-049 slice b, agent chains: making, changing, resuming or removing a chain decides which agents
    # start one another's work, so it is an admin's, with their passkey (like ASSIGN_AGENT + RESUME). Pausing
    # one is the brake (PAUSE_AGENT); Run now is GIVE_TASK: every step still meets the switches and caps.
    # Setting when a chain, or a single agent (0077), starts by itself is this same row.
    SET_CHAIN = "set_chain"
    # ADR-049 slice d: accepting a chain run's result or setting it aside. Nothing leaves Agent Zaaheen and
    # nothing is switched on (anything that would send still waits as a proposal), so no passkey; it is still
    # running the place, so an admin's or the owner's, never a member's. The decision is audited.
    DECIDE_CHAIN_RESULT = "decide_chain_result"
    # ADR-050 slice 2: accepting a lesson worded from the Board reviewer's own words (it read outside text).
    # Once accepted, agents read it before they work: the owner's alone, with their passkey.
    ACCEPT_UNTRUSTED_LESSON = "accept_untrusted_lesson"
    # ADR-051 slice 1: a workspace's "Board approvals" switch. Switching it on, raising its daily cap, or
    # putting a kind back on its list lets a model decide for the owner: the owner's alone, with their
    # passkey. Switching it off, lowering the cap or taking a kind off only takes that away: an admin's or
    # the owner's, one click.
    BOARD_ON = "board_on"
    RAISE_BOARD_CAP = "raise_board_cap"
    BOARD_OFF = "board_off"
    LOWER_BOARD_CAP = "lower_board_cap"
    TAKE_BOARD_KIND_OFF = "take_board_kind_off"
    PUT_BOARD_KIND_BACK = "put_board_kind_back"
    # ADR-SEC-024 (F23): a project's GitHub publisher holds a key that can write to one repository. Connecting
    # it (or giving it a new key) and changing the folder it adds files to are the owner's alone, with their
    # passkey; disconnecting deletes the key at once. Publishing one accepted result (one new file in one pull
    # request, never merged) is an admin's or the owner's, with their passkey on exactly that file.
    CONNECT_PUBLISHER = "connect_publisher"
    CHANGE_PUBLISHER_FOLDER = "change_publisher_folder"
    DISCONNECT_PUBLISHER = "disconnect_publisher"
    PUBLISH_RESULT = "publish_result"
    # One whose answer was lost and can no longer be looked up is closed by a person who looked on GitHub: it
    # lets that result be published again, so it is an admin's or the owner's, with their passkey.
    CLOSE_PUBLICATION = "close_publication"


REDUCES_RISK = frozenset(
    {
        Operation.VIEW,
        Operation.REJECT_ACTION,
        Operation.SNOOZE,
        Operation.PAUSE_AGENT,
        Operation.FREEZE_PROJECT,
        Operation.STOP_ALL,
        Operation.SWITCH_OFF,
        # Asking changes nothing; only approving the request does (ADR-030).
        Operation.REQUEST_ON,
        Operation.WITHDRAW_REQUEST,
        Operation.REFUSE_REQUEST,
        # A new agent is switched off and cannot spend: nothing runs until a passkey turns it on.
        Operation.ASSIGN_AGENT,
        Operation.LOWER_CAP,
        # A new workspace likewise: no agents, switched off, no cap (ADR-039 amended 24 Oct).
        Operation.ADD_WORKSPACE,
        # The scout only reads and advises: its advice switches nothing on (ADR-039, slice 5b-2).
        Operation.ASK_SCOUT,
        Operation.GIVE_TASK,
        # A custom MCP server added is a request nothing can use; a test sends none of our keys or text and
        # only lists its tools; removing takes power away (ADR-041). Approving one will need a passkey.
        Operation.ADD_CUSTOM_MCP,
        Operation.TEST_CUSTOM_MCP,
        Operation.REMOVE_CUSTOM_MCP,
        Operation.SWITCH_OFF_CUSTOM_MCP,
        Operation.TAKE_MCP_TOOL,
        Operation.UPLOAD_CUSTOM_PLUGIN,
        Operation.REMOVE_CUSTOM_PLUGIN,
        Operation.SWITCH_OFF_CUSTOM_PLUGIN,
        Operation.DISCONNECT_CONNECTOR,
        Operation.REMOVE_CONNECTOR,
        Operation.REMOVE_FOLDER,
        # A message is words on the board, after the leak check: it switches nothing on (ADR-038).
        Operation.POST_MESSAGE,
        # Proposing changes nothing: only an approval with a passkey does (ADR-SEC-011).
        Operation.PROPOSE_AGAIN,
        # ADR-045 E4: taking the email-draft tool away; reading or editing a draft (an edit is a new proposal,
        # nothing sends). All three are an admin's: members and viewers see counts only.
        Operation.TAKE_EMAIL_DRAFT,
        Operation.READ_EMAIL_DRAFT,
        Operation.EDIT_EMAIL_DRAFT,
        # ADR-SEC-002: disconnecting a sender stops sending at once; it needs no passkey.
        Operation.DISCONNECT_EMAIL_SENDER,
        # Reading the email triage lists changes nothing; a change that only raises classes gives emails
        # more care, never less (ADR-042 amendment a).
        Operation.READ_EMAIL_SETTINGS,
        Operation.RAISE_EMAIL_TRIAGE,
        # Marking an email dealt with or not important only takes it off a person's list: it sends nothing,
        # lowers no class and silences no alert. An admin's, like reading the emails it names.
        Operation.MARK_EMAIL,
        # A reply a person writes is a proposal only: nothing leaves until approve and send, with a passkey.
        # An admin's, like reading the email it answers (ADR-SEC-002 amendment d).
        Operation.WRITE_EMAIL_REPLY,
        # A passkey's name opens nothing and closes nothing.
        Operation.RENAME_PASSKEY,
        # A model host's test sends only fixed words (never customer data); removing a host or taking
        # its private trust away only closes doors (ADR-046 slice 4).
        Operation.TEST_MODEL_HOST,
        Operation.UNTRUST_MODEL_HOST,
        Operation.REMOVE_MODEL_HOST,
        # The customer-name check (G24): turning it on and adding names only hold back more text.
        Operation.TURN_ON_NAME_CHECK,
        Operation.FILL_NAME_CHECK,
        # Taking back the owner's word that there are no customer names: replies are held again.
        Operation.WITHDRAW_NO_CUSTOMER_NAMES,
        # The Members page (ADR-042 slice 4): an invite revoked or a member's role taken away lets fewer in.
        # Disabling a person lets fewer in too, but it is for good, so it is listed with the risky ones (like
        # archiving a workspace): a passkey.
        Operation.REVOKE_INVITE,
        Operation.LOWER_ROLE,
        # ADR-SEC-019: a standing "always allow" revoked closes a door at once; the test note changes nothing.
        Operation.REVOKE_CHAT_ALLOW,
        Operation.CHAT_TEST_NOTE,
        # A chain run's result accepted or set aside: words kept with it, nothing sent (ADR-049 slice d).
        Operation.DECIDE_CHAIN_RESULT,
        # The Board switched off, or allowed fewer decisions a day: results wait for a person again.
        Operation.BOARD_OFF,
        Operation.LOWER_BOARD_CAP,
        Operation.TAKE_BOARD_KIND_OFF,  # that kind of work waits for a person again
        # The publisher disconnected: its key is deleted and nothing more is published (ADR-SEC-024).
        Operation.DISCONNECT_PUBLISHER,
    }
)
INCREASES_RISK = frozenset(set(Operation) - REDUCES_RISK)


@dataclass(frozen=True)
class Rule:
    """The lowest role that may do an operation, and whether it needs that person's fresh passkey."""

    lowest: Role
    step_up: bool


# What a member may do (ADR-042 §2): read, ask, post, *request*, and pull the brake in a workspace.
# Every other risk-reducing change (adding a project or an agent, removing a connector, a server or a
# plugin, refusing a request) is an admin's: it reduces risk but it is still running the place.
MEMBER_OPS = frozenset(
    {
        Operation.SNOOZE,
        Operation.PAUSE_AGENT,
        Operation.FREEZE_PROJECT,
        Operation.SWITCH_OFF,
        Operation.REMOVE_FOLDER,  # switching a laptop folder off or forgetting it is a brake too
        Operation.REQUEST_ON,
        Operation.WITHDRAW_REQUEST,
        Operation.ASK_SCOUT,
        Operation.GIVE_TASK,
        Operation.POST_MESSAGE,
        Operation.PROPOSE_AGAIN,
        Operation.READ_EMAIL_SETTINGS,  # the VIP senders are addresses: a member's to read, not a viewer's
        Operation.REVOKE_CHAT_ALLOW,  # taking a standing "always allow" away is a brake (ADR-SEC-019)
        Operation.CHAT_TEST_NOTE,  # the chat's harmless test action: a member may allow it once
    }
)


# A person's own account (ADR-042 §6): every person, a viewer too, manages their own passkeys, and only
# their own (the policy code acts on the signed-in person's passkeys and no one else's). The risky ones
# keep the step-up; owners revoke another person's passkeys only through recovery, at the host.
OWN_ACCOUNT_OPS = frozenset({Operation.ADD_PASSKEY, Operation.REMOVE_PASSKEY, Operation.RENAME_PASSKEY})


def _rules() -> dict[Operation, Rule]:
    """The table: members ask and brake, admins run and approve (with a step-up to raise risk) (ADR-042)."""
    rules = {op: Rule(Role.ADMIN, step_up=False) for op in REDUCES_RISK}
    rules |= {op: Rule(Role.MEMBER, step_up=False) for op in MEMBER_OPS}
    rules |= {op: Rule(Role.ADMIN, step_up=True) for op in INCREASES_RISK}
    rules |= {op: Rule(Role.VIEWER, step_up=op in INCREASES_RISK) for op in OWN_ACCOUNT_OPS}
    rules[Operation.VIEW] = Rule(Role.VIEWER, step_up=False)
    rules[Operation.STOP_ALL] = Rule(Role.ADMIN, step_up=False)  # the whole tenant stops
    # The owner's alone (ADR-042 §2): what cannot be undone, and how the tenant itself is run.
    # Saying customer data may go to a model host is the owner's alone too (ADR-046 Decision 1, threat T1).
    for op in (
        Operation.ERASE_WORKSPACE,
        Operation.EDIT_TENANT_SETTINGS,
        Operation.EDIT_POLICY,
        Operation.TRUST_MODEL_HOST,
        Operation.SEND_SEVERE_EMAIL,  # a severe (L4) reply leaves on the owner's own word (ADR-SEC-002)
        Operation.CONFIRM_NO_CUSTOMER_NAMES,  # an empty name list lets replies through (8 Dec 2026)
        Operation.REMOVE_CUSTOMER_NAMES,  # a name off the list lets text holding it through (14 Dec 2026)
        Operation.LEAVE_STANDBY,  # a standby copy goes live: it reads mail and sends (ADR-047)
        Operation.ADD_SHARED_MAILBOX,  # one more mailbox read (ADR-SEC-020)
        Operation.REMOVE_SHARED_MAILBOX,  # the owner keeps the list (ADR-SEC-020)
        Operation.ACCEPT_UNTRUSTED_LESSON,  # a reviewer's words become advice agents read (ADR-050 slice 2)
        Operation.BOARD_ON,  # a model may decide for the owner (ADR-051)
        Operation.RAISE_BOARD_CAP,  # more decisions a day by the Board (ADR-051)
        Operation.PUT_BOARD_KIND_BACK,  # the Board decides a kind of work again (ADR-051)
        Operation.CONNECT_PUBLISHER,  # a key that can write to a repository (ADR-SEC-024)
        Operation.CHANGE_PUBLISHER_FOLDER,  # where published files go (ADR-SEC-024)
    ):
        rules[op] = Rule(Role.OWNER, step_up=True)
    # Who is an admin or owner is the owner's to say (ADR-042 §2), with their passkey either way.
    rules[Operation.CHANGE_ADMIN] = Rule(Role.OWNER, step_up=True)
    return rules


ACCESS: Mapping[Operation, Rule] = _rules()

# The Board's closed list of operations (ADR-051 decision 1): deciding a chain result, from the system only.
# Which decision, on which kind, is narrowed again in code (``policy.board_list``: slice 1 accepts only).
BOARD_OPS = frozenset({Operation.DECIDE_CHAIN_RESULT})

# Where people may ask from. Only the dashboard is high-assurance; the others are the owner's only.
_PEOPLE_CHANNELS = frozenset({Channel.DASHBOARD, Channel.TELEGRAM, Channel.VOICE, Channel.NTFY})


class AccessDecision(BaseModel):
    """Yes or no, with a reason code that is safe to log and show."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed: bool
    reason: str


def _deny(reason: str) -> AccessDecision:
    return AccessDecision(allowed=False, reason=f"access.{reason}")


def _step_up_fresh(step_up_at: datetime | None, now: datetime) -> bool:
    if step_up_at is None or step_up_at.tzinfo is None or now.tzinfo is None:
        return False
    age = now - step_up_at
    return timedelta(0) <= age <= STEP_UP_MAX_AGE


def _rank(role: Role) -> int:
    return PEOPLE.index(role)


def authorize(  # noqa: PLR0911  # one return per actor, read top to bottom
    role: Role,
    operation: Operation,
    channel: Channel,
    *,
    step_up_at: datetime | None,
    now: datetime,
) -> AccessDecision:
    """Decide whether ``role`` may perform ``operation`` arriving on ``channel``.

    A raw value that is not a :class:`Role` (from a database or a token) fails closed.
    """
    if not isinstance(role, Role):
        return _deny("unknown_role")
    if role is Role.AI_OPERATOR:
        if operation is Operation.VIEW and channel is Channel.MCP:
            return AccessDecision(allowed=True, reason="access.ai_operator_read")
        return _deny("ai_operator_read_only")
    if role is Role.AGENT_AUDITOR:
        if operation is Operation.PAUSE_AGENT and channel is Channel.SYSTEM:
            return AccessDecision(allowed=True, reason="access.auditor_pause")
        return _deny("auditor_pause_only")
    if role is Role.BOARD:
        if operation in BOARD_OPS and channel is Channel.SYSTEM:
            return AccessDecision(allowed=True, reason="access.board_decides")
        return _deny("board_decides_only")
    return _authorize_person(role, operation, channel, step_up_at, now)


def _authorize_person(  # noqa: PLR0911  # one return per rule, read top to bottom
    role: Role, operation: Operation, channel: Channel, step_up_at: datetime | None, now: datetime
) -> AccessDecision:
    if channel not in _PEOPLE_CHANNELS:
        return _deny("channel_not_for_people")
    rule = ACCESS.get(operation)
    if rule is None:
        return _deny("not_listed")
    if channel is not Channel.DASHBOARD and role is not Role.OWNER:
        return _deny("channel_owner_only")
    if _rank(role) < _rank(rule.lowest):
        return _deny("viewer_read_only" if role is Role.VIEWER else f"needs_{rule.lowest.value}")
    if not rule.step_up:
        return AccessDecision(allowed=True, reason="access.reduces_risk")
    if channel is not Channel.DASHBOARD:
        return _deny("needs_dashboard")
    if not _step_up_fresh(step_up_at, now):
        return _deny("needs_fresh_passkey")
    return AccessDecision(allowed=True, reason="access.step_up_ok")
