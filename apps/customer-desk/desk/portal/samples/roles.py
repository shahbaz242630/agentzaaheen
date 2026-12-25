"""The role library: the platform's own starter roles, and three job cards written for the samples.

Those in ``SHARED`` say the same as ``src/agentzaaheen/plugins/roles`` (a test compares them). The others
show what an owner can add: a role is a job card in plain words, so any business can write its own.
"""

from __future__ import annotations

from typing import Any


def _role(  # noqa: PLR0913, PLR0917  # one field each
    role_id: str, title: str, permission: str, starts: str, tools: tuple[str, ...], mission: str
) -> dict[str, Any]:
    return {
        "id": role_id, "title": title, "mission": mission, "permission": permission,
        "tools": sorted(tools), "starts": starts,
    }  # fmt: skip


ROLES: tuple[dict[str, Any], ...] = (
    _role(
        "analytics",
        "Analytics",
        "read",
        "daily",
        ("findings.read", "github.read", "revenue.read", "supabase.read"),
        "Turn the business's numbers into a few clear trends (growth, usage, delivery pace) so "
        "the team knows what is working.",
    ),
    _role(
        "code-reviewer",
        "Code Reviewer",
        "draft",
        "daily",
        ("github.read",),
        "Read every proposed change before it ships and point out bugs, security holes and "
        "missing tests, so problems are caught before customers see them.",
    ),
    _role(
        "content-writer",
        "Content Writer",
        "draft",
        "daily",
        ("folder.search", "web.read", "web.search"),
        "Draft clear, honest posts, articles and announcements about the product, for a person to "
        "edit and publish.",
    ),
    _role(
        "cost-watcher",
        "Cost Watcher",
        "read",
        "daily",
        ("findings.read", "folder.search", "supabase.read"),
        "Spot rising running costs early (hosting, databases, paid services) and say which "
        "service is growing and why.",
    ),
    _role(
        "developer",
        "Developer",
        "draft",
        "asked",
        ("folder.search", "github.read"),
        "Turn a clear bug report or small task into a proposed fix the owner can review, "
        "explained in plain words.",
    ),
    _role(
        "head-of-operations",
        "Head of Operations",
        "draft",
        "last",
        ("findings.read", "folder.search"),
        "Check the team's findings are true and complete, and give the owner one short daily "
        "picture: what is working, what is broken, and the few things worth deciding today.",
    ),
    _role(
        "monitoring",
        "Monitoring",
        "read",
        "daily",
        ("certs.read", "domains.read", "healthchecks.read", "supabase.read", "targets.read", "uptime.read"),
        "Know within a minute when any site, service or scheduled job is down, slow or failing, "
        "and write it down with the evidence.",
    ),
    _role(
        "research-competitors",
        "Research & Competitors",
        "read",
        "daily",
        ("web.read", "web.search"),
        "Find what competitors and the market are doing (launches, prices, complaints, trends) "
        "and report it with sources, so decisions rest on evidence.",
    ),
    _role(
        "revenue-tracker",
        "Revenue Tracker",
        "read",
        "daily",
        ("findings.read", "revenue.read"),
        "Know every day how much recurring revenue the business has, how many paying subscribers, "
        "and what changed since yesterday.",
    ),
    _role(
        "support-triage",
        "Support Triage",
        "draft",
        "daily",
        ("email.draft", "email.read", "folder.search"),
        "Sort incoming customer messages by urgency and topic, and draft a helpful reply for each "
        "from the help documents, for a person to check and send.",
    ),
    # Written for the samples, as an owner would write one.
    _role(
        "app-feedback",
        "App Feedback",
        "read",
        "daily",
        ("web.read", "findings.read"),
        "Read what people say in the app stores, group it by subject and say what comes up most, "
        "with the exact words behind it.",
    ),
    _role(
        "compliance-checker",
        "Compliance Checker",
        "read",
        "daily",
        ("folder.search", "web.read", "findings.read"),
        "Check the business's own records against its own rules and dates, and say early what is "
        "missing, late or out of line.",
    ),
    _role(
        "stock-watcher",
        "Stock Watcher",
        "read",
        "daily",
        ("folder.search", "findings.read"),
        "Read each branch's stock list, find what will run out or expire first, and say which "
        "branch can help which.",
    ),
)

SHARED = tuple(role["id"] for role in ROLES[:10])  # those that are the platform's own
