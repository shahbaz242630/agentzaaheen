"""Only a door opens a handle for one workspace (ADR-039, F17 slice 2a).

The database walls stop a query that forgets its workspace; this stops code
that names the wrong one. A handle for one workspace (``db.scoped(tenant,
workspace)`` or ``handle.within(workspace)``) may be made only where the
workspace is chosen once: the places listed here. Everything further in is
given a handle and cannot pick another. A new place that opens one must be
added here on purpose, in review.
"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "agentzaaheen"

# Where a workspace handle may be opened, and why.
DOORS = {
    # Tenant-wide reads go through every workspace of the tenant, one at a time.
    "src/agentzaaheen/core/store/sealed.py",
    # A shared account's assignments (0071): the tenant-wide read and a move go through the tenant's own
    # workspace list, one at a time; the policy finds the chosen workspace in that same list by its slug.
    "src/agentzaaheen/core/store/assignments.py",
    # The daily key check is a tenant-wide job (the Board's), one workspace at a time.
    "src/agentzaaheen/core/scheduler/keys.py",
    # Agents: the workspace comes from the API door's address or the job's own saved record (may_run).
    "src/agentzaaheen/core/policy/agents.py",
    # Removing a project: the workspace comes from the API door's address (archive) or the archived list.
    # Adding one: the new workspace's id is made right there; its repository list, one workspace at a time.
    "src/agentzaaheen/core/policy/workspaces.py",
    # The scout: the workspace comes from the API door's address; its runs are saved behind its wall.
    "src/agentzaaheen/core/policy/scout.py",
    # Daily summaries: the workspace comes from the server's own list (the morning job) or the API door.
    "src/agentzaaheen/core/policy/summaries.py",
    # The timeline (V1 review 5): the workspace comes from the server's own list (the timeline job) or the
    # API door; each change is kept and read behind that workspace's wall.
    "src/agentzaaheen/core/policy/timeline.py",
    # Fact sheets (0082): the workspace comes from the server's own list (the hourly job) or a task's own
    # saved record (a run); each sheet is kept, read and removed only behind that workspace's wall.
    "src/agentzaaheen/core/policy/fact_sheets.py",
    # Laptop folders (F18): the workspace comes from the API door or the index job's own list.
    "src/agentzaaheen/core/policy/folders.py",
    # Name fingerprints: the customer-data check reads every workspace's, one at a time (tenant-wide).
    "src/agentzaaheen/core/store/name_prints.py",
    # Saving name fingerprints: the workspace is the one the Chairman names on the command line.
    "tools/name_prints.py",
    # Lessons (ADR-050 slice 1): the workspace comes from the API door's address, or the daily round's own
    # list of the server's workspaces, one at a time; every lesson is read and changed behind that wall.
    "src/agentzaaheen/core/policy/lessons.py",
    # The chat's lessons for email replies (ADR-050 slice 2): the workspace comes from the chat's own project
    # (the API door's address, which the chat was asked in), found in the server's own list by its slug; only
    # that project's active lessons are read, behind its wall.
    "src/agentzaaheen/core/policy/lesson_advice.py",
    # The customer-name check from the dashboard (G24): the workspace comes from the API door's address,
    # the server's own list (turn-on and the daily fill) or the mailbox reader's connection row.
    "src/agentzaaheen/core/policy/name_check.py",
    # Its connected sources: the connections of the one workspace the check is filling.
    "tools/dashboard_names.py",
    # GitHub keys (G25): the workspace's own GitHub connection, for the one workspace a read is for (from
    # the server's own list for product documents and the repository list, or the API door's address for
    # "Built with"). Also each other active workspace's, one at a time from the server's own list, to find the
    # key that covers a new project's repository: only for the owner's signed connect (S1a).
    "tools/dashboard_github_keys.py",
    # The runner: the workspace comes from the job's own saved record (with may_run), never from the run.
    "src/agentzaaheen/core/runner/run.py",
    # Custom MCP tools given to agents: the workspace comes from the API door's address or the runner's
    # own (from the job's saved record).
    "src/agentzaaheen/core/policy/agent_mcp_tools.py",
    # Built-in tool grants (ADR-045 E4: email.draft): the API door's address, or the runner's own.
    "src/agentzaaheen/core/policy/tool_grants.py",
    # Email drafts (ADR-045 E4): the workspace comes from the API door's address; a draft, its email and
    # an edit are read and kept only behind that workspace's wall.
    "src/agentzaaheen/core/api/email_drafts.py",
    # Home's emails waiting for a person (V1 review, item 2): the workspace comes from the API door's
    # address; only counts are read, behind that workspace's wall.
    "src/agentzaaheen/core/api/emails_waiting.py",
    # The Email tab's "Needs you" list and marks (0059): the workspace comes from the API door's address;
    # the list (and the Marked and Recent emails lists, 19 Dec) is read and a mark kept only behind that
    # workspace's wall.
    "src/agentzaaheen/core/api/email_needs_you.py",
    # Mark all as Not important (19 Dec 2026): the workspace comes from the API door's address; every waiting
    # email is marked, and one press taken back, only behind that workspace's wall.
    "src/agentzaaheen/core/api/email_mark_all.py",
    # The chat's email.mark (ADR-SEC-021 amended): the Needs you list of one project from the server's own
    # list, after the chat's offer judged the person's walls and role there; marks go through the desk above.
    "tools/dashboard_chat_setup.py",
    # Agents' work notes on the Messages board (ADR-049 slice a): the workspace is the task's own, from the
    # agent_tasks row the task worker already read behind that workspace's wall; the note is kept there.
    "src/agentzaaheen/core/runner/work_posts.py",
    # Agent chains (ADR-049 slice b): the workspace comes from the API door's address; a chain, its steps'
    # agents and its runs' tasks are read and kept only behind that workspace's wall.
    "src/agentzaaheen/core/policy/chains.py",
    # A single agent's own schedule (0077): the workspace comes from the API door's address; a schedule
    # and the agent it is for are read and kept only behind that workspace's wall.
    "src/agentzaaheen/core/policy/agent_schedules.py",
    # A project's approved setup (0078): the workspace comes from the API door's address; the approved brief
    # and documents are kept, and read for that same workspace's agents and knowledge, behind its wall.
    # What a new setup keeps clear of (S9) goes through the server's own list, one workspace at a time: only
    # free times leave the walls, and the taken ones only to someone who may see every project they are from.
    "src/agentzaaheen/core/policy/project_setup.py",
    "tools/dashboard_setup.py",
    # Chain results and their Board reviews (ADR-049 slice d): the workspace comes from the API door's
    # address; a review, its chain, task and answers are read, and a decision kept, only behind that wall.
    "src/agentzaaheen/core/policy/chain_results.py",
    # A project's GitHub publisher and what it published (ADR-SEC-024): the workspace comes from the API
    # door's address, or, for a look at an unclear publication, from the server's own list; each row, key and
    # result is read and kept only behind that workspace's wall.
    "src/agentzaaheen/core/policy/publisher.py",
    "src/agentzaaheen/core/policy/publishing.py",
    # Its key opened for one call: the workspace of the vault slot the policy above names.
    "tools/dashboard_publishing.py",
    # The Claude key's slot: always the fixed Agent Zaaheen workspace (Chairman, 25 Oct 2026), never chosen.
    "tools/vault_key.py",
    # Our model's key, sealed by the server's one-time import (--model-key): that same fixed Agent Zaaheen
    # workspace (vault_key.CLAUDE_WORKSPACE), handed in by the tool, never chosen by a caller.
    "src/agentzaaheen/core/policy/model_local_key.py",
    # The service and alert keys, sealed by the server's one-time import (--service-keys, ADR-SEC-018 §5):
    # the install's own fixed workspace, handed in by the tool, never chosen by a caller.
    "src/agentzaaheen/core/policy/service_key_import.py",
    # Chat records: the workspace comes from the API door's address, or is Agent Zaaheen's for the Board's
    # chat; the daily clean-up goes through the server's own list, one workspace at a time.
    "src/agentzaaheen/core/policy/chats.py",
    # Product documents (F12): the workspace comes from the API door's address (the chat's search) or the
    # server's own list (the 6-hourly update job), one workspace at a time.
    "tools/dashboard_switches.py",
    # Proposals (F20 3b-2a): the workspace comes from the API door's address; a proposal is found, decided
    # and sent only behind that workspace's wall.
    "src/agentzaaheen/core/policy/proposals.py",
    # The knowledge test set: the install's own workspaces (from its database), by the project each local
    # test question names; it only searches.
    "tools/knowledge_check.py",
    # The Chairman's own board messages (F14 slice 2b): the workspace comes from the API door's address;
    # an answer is looked up and kept only behind that workspace's wall.
    "src/agentzaaheen/core/runner/chairman_board.py",
    # Connector connections (F21): the live list for the connector manager is tenant-wide, one active
    # workspace at a time (slice 2).
    "src/agentzaaheen/core/store/connections.py",
    # Connecting a connector (F21 slice 4): the workspace comes from the API door's address; a key is
    # sealed and a connection kept only behind that workspace's wall.
    "src/agentzaaheen/core/policy/connections.py",
    # The connector manager (F21 slice 5): each write goes to the workspace of the connection row it
    # read from the tenant-wide live list, and only behind that workspace's wall.
    "src/agentzaaheen/core/runner/connections.py",
    # Connected services on the dashboard (F21 slice 7): which keys are in the vault is a tenant-wide read,
    # one workspace of the database's own list at a time; a key is opened only for the workspace of the
    # connection row the manager read. An agent's revenue.read asks how the connections of its own workspace
    # stand: the workspace is the run's own (the job's saved record), and only their status is read.
    "tools/dashboard_connections.py",
    # Connecting a mailbox (ADR-045 E1): the workspace comes from the API door's address, or (on the way back
    # from Google) from the sign-in this server keeps, which the policy checks again against its own.
    "src/agentzaaheen/core/policy/email_connect.py",
    # Email bodies blanked after 30 days: a tenant-wide job, one workspace of the database's own list at a
    # time (archived ones too).
    "src/agentzaaheen/core/store/email.py",
    # The mailbox reader: each write goes to the workspace of the connection row it read from the
    # tenant-wide live list, and only behind that workspace's wall.
    "src/agentzaaheen/core/runner/email_poll.py",
    # A mailbox's tokens opened for one round: the workspace of the vault slot the reader or the control
    # names (itself from a connection row or the API door).
    "tools/dashboard_email.py",
    # Email triage (ADR-045 E3): each class is kept in the workspace of the connection row the reader read
    # from the tenant-wide live list, and only behind that workspace's wall.
    "src/agentzaaheen/core/runner/email_triage.py",
    # An asked agent's email.read: the workspace the runner gives the run (from the job's saved record).
    "src/agentzaaheen/core/api/email_reads.py",
    # An asked agent's findings.read (agent quality #4): the workspace the runner gives the run (from the
    # job's saved record), never a tool argument; only that workspace's findings are read, behind its wall.
    "src/agentzaaheen/core/api/findings_reads.py",
    # A workspace's email triage lists (0047): the workspace comes from the API door's address; the lists
    # are read and kept only behind that workspace's wall.
    "src/agentzaaheen/core/policy/email_settings.py",
    # The Board approvals switch (ADR-051, 0074): the workspace comes from the API door's address (the
    # dashboard), or from the chain run the Board reviewer just reviewed; read and changed behind its wall.
    "src/agentzaaheen/core/policy/board_approvals.py",
    "tools/dashboard_board.py",
    # The chat's "Always allow" grants (ADR-SEC-019, 0060): the workspace comes from the API door's address
    # (a project's chat; the Board's is always Agent Zaaheen's own), or, for the Access list and a revoke,
    # from the server's own list of the projects the person sees; each grant is kept behind that wall.
    "src/agentzaaheen/core/policy/chat_allow.py",
    # Approve and send (ADR-SEC-002): the workspace comes from the API door's address (a send) or from the
    # connection row the reader read (settling a maybe, the sender's daily check); each send, sender and
    # stored email is read and kept only behind that workspace's wall.
    "src/agentzaaheen/core/policy/email_send.py",
    # An Outlook connection's shared mailboxes (ADR-SEC-020): the workspace comes from the API door's address;
    # the list, its connection and its proof read are kept and audited only behind that workspace's wall.
    "src/agentzaaheen/core/policy/email_shared.py",
    # The morning email report: the workspace comes from the server's own list (the morning job); each
    # report reads only that workspace's mailboxes and is written only on that workspace's own board.
    "src/agentzaaheen/core/api/email_morning.py",
    # Re-triage (0056): an ask's workspace comes from the API door's address; the terminal command's from
    # the slug it is given, looked up in the tenant's own list. Marks are kept only behind that wall.
    "src/agentzaaheen/core/policy/email_retriage.py",
    "tools/email_retriage.py",
    # The demo seed (championship video): the workspace is the one this tool made itself (its own new id, or
    # the one its demo_seed audit entry names, by the address the Chairman gives); a real one is refused.
    "tools/demo_seed.py",
    # The agent exam: the demo project named on the command line, only once the demo seed's own audit entry
    # says it made it; a real one is refused.
    "tools/agent_exam_run.py",
    # The project scorecard: the projects named on the command line, looked up in the tenant's own list, one
    # at a time; each is only read, behind its own wall and over a connection that cannot write.
    "tools/project_scorecard.py",
}


def _opens_a_workspace(call: ast.Call) -> bool:
    if not isinstance(call.func, ast.Attribute):
        return False
    if call.func.attr == "within":
        return True
    named = {k.arg for k in call.keywords}
    return call.func.attr == "scoped" and (len(call.args) >= 2 or "workspace_id" in named)


@cache  # reading all our code takes seconds
def _openers() -> dict[str, int]:
    found: dict[str, int] = {}
    for path in [*SRC.rglob("*.py"), *(ROOT / "tools").rglob("*.py")]:
        rel = path.relative_to(ROOT).as_posix()
        if rel == "src/agentzaaheen/core/store/db.py":  # the handle itself
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        count = sum(1 for n in ast.walk(tree) if isinstance(n, ast.Call) and _opens_a_workspace(n))
        if count:
            found[rel] = count
    return found


def test_only_the_doors_open_a_handle_for_one_workspace() -> None:
    assert set(_openers()) - DOORS == set()


def test_each_door_still_opens_one() -> None:
    """A door that no longer opens a handle should come off the list (and the check stays meaningful)."""
    assert set(_openers()) == DOORS
