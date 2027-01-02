"""The reviewer is told whose page each source number is (2 Jan 2027).

It read "[1]" in a text, saw no address, and sent the result back for a source that code had kept beside it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from agentzaaheen.core.runner.chain_review import SOURCE_NUMBERS, AgentWorkDone, reviewed_parts
from agentzaaheen.core.runner.tool_loop import cited
from agentzaaheen.core.sdk import DataClass, Evidence, Finding, FindingKind, Severity, Trust

ONE = UUID(int=1)


def shown(*links: str) -> str:
    finding = Finding(
        tenant_id=ONE, project_id=ONE, kind=FindingKind.INFO, severity=Severity.P3, title="Two vaults",
        body="The first costs USD 19 [1].", trust=Trust.UNTRUSTED, data_class=DataClass.INTERNAL,
        evidence=(*(Evidence(url=link) for link in links), Evidence(metric_id="tool:web.read")),
    )  # fmt: skip
    done = AgentWorkDone(ONE, "Research", "Compare two vaults.", ONE, ONE)
    return reviewed_parts(done.as_chain(datetime(2027, 1, 2, tzinfo=UTC)), [finding])[-1].text


def test_each_source_number_has_its_site_and_never_the_whole_link() -> None:
    said = shown("https://vault.example/prices?ref=secret-word", "https://www.second.example/a")
    assert "it cites 2 web links, kept beside it and shown to its reader: " in said
    assert "[1] vault.example, [2] www.second.example; tools it read: web.read" in said
    assert "secret-word" not in said


def test_a_result_with_no_link_names_no_site() -> None:
    assert "it cites 0 web links; tools it read: web.read" in shown()


def test_a_sites_name_stays_short_and_inside_the_untrusted_block() -> None:
    said = shown(f"https://{'a' * 60}.{'b' * 60}.example/")
    assert "b" * 5 not in said
    assert said.index("<chain_result") < said.index("[1] aaa")


def test_the_reviewer_is_told_that_code_asks_for_source_numbers() -> None:
    said = shown("https://vault.example/prices")
    assert said.index(SOURCE_NUMBERS) < said.index("<chain_result")  # code's own words, outside the block
    assert SOURCE_NUMBERS not in shown()


def test_a_claim_from_the_projects_brief_is_not_noted_as_without_a_source() -> None:
    body = "- It keeps papers safe [Project Brief].\n- Read at night: project brief\n- Experts agree [1]."
    assert cited(body, ("https://vault.example/a",))[2] == ()
    assert cited(f"{body}\n- Everyone uses it.", ("https://vault.example/a",))[2] == (
        "1 of 4 points name no source.",
    )
