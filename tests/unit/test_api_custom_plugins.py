"""The Plugins tab's upload routes: list, review, upload, remove; only from our own page (ADR-041 4a)."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.custom_plugins import MAX_REQUEST_BYTES
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import PluginVerdict, Refusal
from agentzaaheen.core.registry import ItemError, PluginUpload, read_upload
from agentzaaheen.core.store import CustomPluginRow, PluginApproval, StoreError, StoreErrorCode

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}


def plugin_zip(name: str = "note-tools") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(".claude-plugin/plugin.json", json.dumps({"name": name, "description": "Notes."}))
        archive.writestr("skills/tidy/SKILL.md", "---\nname: tidy\ndescription: Tidy.\n---\n<b>Steps</b>\n")
        archive.writestr(
            ".mcp.json",
            json.dumps({"mcpServers": {"w": {"url": "https://a.example"}, "c": {"command": "npx"}}}),
        )
        archive.writestr("hooks/hooks.json", "{}")
    return buffer.getvalue()


class FakePlugins:
    """Keeps uploads in memory, read with the real reader."""

    def __init__(self) -> None:
        self.rows: dict[str, CustomPluginRow] = {}
        self.broken = False
        self.uploads: list[bytes] = []

    async def plugins(self) -> list[CustomPluginRow]:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return list(self.rows.values())

    async def review(self, name: str) -> PluginUpload | None:
        row = self.rows.get(name)
        return None if row is None else PluginUpload.model_validate(row.review)

    async def upload(self, data: bytes) -> tuple[PluginVerdict, Refusal | None]:
        self.uploads.append(data)
        try:
            found = read_upload(data)
        except ItemError as exc:
            return PluginVerdict.REFUSED, Refusal(exc.code, exc.message)
        if found.name in self.rows:
            return PluginVerdict.NAME_TAKEN, None
        self.rows[found.name] = CustomPluginRow(
            id=uuid4(),
            name=found.name,
            layout=found.layout.value,
            fingerprint=found.fingerprint,
            size=found.size,
            status="requested",
            added_by="user:chairman",
            added_at=NOW,
            review=found.model_dump(mode="json"),
        )
        return PluginVerdict.DONE, None

    async def remove(self, name: str) -> PluginVerdict:
        return PluginVerdict.DONE if self.rows.pop(name, None) else PluginVerdict.UNKNOWN_PLUGIN


def client(plugins: SigningPlugins | None) -> TestClient:
    return TestClient(create_app(SamplePortfolio(NOW), custom_plugins=plugins), base_url="http://127.0.0.1")


def send(c: TestClient, data: bytes) -> httpx.Response:
    answer: httpx.Response = c.post(
        "/api/plugins/custom", json={"zip_base64": base64.b64encode(data).decode()}, headers=OURS
    )
    return answer


def test_without_a_database_the_tab_says_plugins_cannot_be_uploaded_here() -> None:
    c = client(None)
    assert c.get("/api/plugins/custom").json() == {
        "available": False,
        "max_bytes": 5 * 1024 * 1024,
        "plugins": [],
    }
    assert send(c, plugin_zip()).status_code == 503
    assert c.get("/api/plugins/custom/note-tools").status_code == 503


def test_upload_list_review_remove() -> None:
    plugins = SigningPlugins()
    c = client(plugins)
    answer = send(c, plugin_zip())
    assert answer.status_code == 200
    (listed,) = answer.json()["plugins"]
    assert {
        k: listed[k] for k in ("name", "status", "files", "skills", "mcp_web", "mcp_command", "hooks")
    } == {
        "name": "note-tools",
        "status": "requested",
        "files": 4,
        "skills": 1,
        "mcp_web": 1,
        "mcp_command": 1,
        "hooks": True,
    }
    assert "text" not in json.dumps(listed)
    review = c.get("/api/plugins/custom/note-tools").json()
    skill = next(f for f in review["files"] if f["path"] == "skills/tidy/SKILL.md")
    assert "<b>Steps</b>" in skill["text"]  # kept as plain text; the page never renders it
    assert c.post("/api/plugins/custom/note-tools/remove", json={}, headers=OURS).json()["plugins"] == []
    assert c.get("/api/plugins/custom/note-tools").status_code == 404


def test_refusals_say_why_in_our_own_words() -> None:
    c = client(SigningPlugins())
    refused = send(c, b"not a zip")
    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert (detail["code"], detail["reason"]) == ("plugin.refused", "upload.not_zip")
    assert detail["why"]
    send(c, plugin_zip())
    taken = send(c, plugin_zip())
    assert (taken.status_code, taken.json()["detail"]) == (409, "plugin.name_taken")
    gone = c.post("/api/plugins/custom/nothing-here/remove", json={}, headers=OURS)
    assert (gone.status_code, gone.json()["detail"]) == (404, "plugin.unknown_plugin")


def test_bad_base64_and_odd_names_are_refused_before_anything_runs() -> None:
    plugins = SigningPlugins()
    c = client(plugins)
    bad = c.post("/api/plugins/custom", json={"zip_base64": "!!not base64!!"}, headers=OURS)
    assert (bad.status_code, bad.json()["detail"]) == (422, "plugin.not_base64")
    # "AAA" to a lax reader: only a strict one refuses it
    loose = c.post("/api/plugins/custom", json={"zip_base64": "QUFB!!"}, headers=OURS)
    assert (loose.status_code, loose.json()["detail"]) == (422, "plugin.not_base64")
    extra = c.post("/api/plugins/custom", json={"zip_base64": "AAAA", "path": "/etc"}, headers=OURS)
    assert extra.status_code == 422
    assert c.get("/api/plugins/custom/Bad_Name").status_code == 422
    assert c.post("/api/plugins/custom/..%2Fx/remove", json={}, headers=OURS).status_code in {404, 422}
    assert plugins.uploads == []


def test_a_request_that_says_it_is_too_big_is_refused_before_it_is_read() -> None:
    plugins = SigningPlugins()
    c = client(plugins)
    big = c.post(
        "/api/plugins/custom",
        content=b"{}",
        headers={**OURS, "content-type": "application/json", "content-length": str(MAX_REQUEST_BYTES + 1)},
    )
    assert (big.status_code, big.json()["detail"]) == (413, "plugin.too_big")
    too_long = c.post("/api/plugins/custom", json={"zip_base64": "A" * (MAX_REQUEST_BYTES)}, headers=OURS)
    assert too_long.status_code in {413, 422}
    assert plugins.uploads == []


def test_only_our_own_page_may_upload_or_remove() -> None:
    plugins = SigningPlugins()
    c = client(plugins)
    body = {"zip_base64": base64.b64encode(plugin_zip()).decode()}
    assert c.post("/api/plugins/custom", json=body).status_code == 403
    assert (
        c.post(
            "/api/plugins/custom", json=body, headers={**OURS, "Origin": "https://evil.example"}
        ).status_code
        == 403
    )
    form = c.post("/api/plugins/custom", data=body, headers={REQUEST_HEADER: "1"})
    assert form.status_code == 415
    assert plugins.uploads == []
    send(c, plugin_zip())
    assert c.post("/api/plugins/custom/note-tools/remove", json={}).status_code == 403
    assert len(plugins.rows) == 1


def test_a_database_failure_is_a_503_not_a_crash() -> None:
    plugins = SigningPlugins()
    plugins.broken = True
    answer = client(plugins).get("/api/plugins/custom")
    assert (answer.status_code, answer.json()["detail"]) == (503, "plugin.store_unavailable")


class SigningPlugins(FakePlugins):
    """Adds approving (with a pretend Windows Hello) and switching off."""

    async def approve_options(self, name: str, fingerprint: str, skills: tuple[str, ...]) -> dict[str, Any]:
        if name not in self.rows:
            raise PasskeyError("plugin.unknown_plugin")
        return {"challenge": f"{name}:{','.join(sorted(skills))}"}

    async def approve(
        self, name: str, fingerprint: str, skills: tuple[str, ...], credential: dict[str, Any] | None
    ) -> PluginVerdict:
        row = self.rows.get(name)
        if row is None:
            return PluginVerdict.UNKNOWN_PLUGIN
        if row.fingerprint != fingerprint:
            return PluginVerdict.CHANGED
        if credential is None:
            return PluginVerdict.NEEDS_PASSKEY
        if credential.get("signed") != f"{name}:{','.join(sorted(skills))}":
            return PluginVerdict.PASSKEY_FAILED
        approval = PluginApproval("user:chairman", NOW, tuple((s, "f" * 64) for s in sorted(skills)))
        self.rows[name] = replace(row, status="approved", approval=approval)
        return PluginVerdict.DONE

    async def switch_off(self, name: str) -> PluginVerdict:
        row = self.rows.get(name)
        if row is None or row.status != "approved":
            return PluginVerdict.NOT_ON
        self.rows[name] = replace(row, status="requested", approval=None)
        return PluginVerdict.DONE


def test_approving_needs_the_signature_then_lists_the_approved_skills() -> None:
    plugins = SigningPlugins()
    c = client(plugins)
    send(c, plugin_zip())
    print_ = plugins.rows["note-tools"].fingerprint
    body = {"fingerprint": print_, "skills": ["tidy"]}
    path = "/api/plugins/custom/note-tools/approve"
    first = c.post(path, json=body, headers=OURS)
    assert (first.status_code, first.json()["detail"]) == (409, "plugin.needs_passkey")
    options = c.post(f"{path}/options", json=body, headers=OURS).json()["options"]
    done = c.post(path, json={**body, "credential": {"signed": options["challenge"]}}, headers=OURS)
    (listed,) = done.json()["plugins"]
    assert (listed["status"], listed["approved_skills"]) == ("approved", ["tidy"])
    assert listed["approved_at"] is not None
    off = c.post("/api/plugins/custom/note-tools/off", json={}, headers=OURS).json()["plugins"]
    assert (off[0]["status"], off[0]["approved_skills"]) == ("requested", [])
    again = c.post("/api/plugins/custom/note-tools/off", json={}, headers=OURS)
    assert (again.status_code, again.json()["detail"]) == (409, "plugin.not_on")


def test_a_wrong_signature_or_a_changed_upload_approves_nothing() -> None:
    plugins = SigningPlugins()
    c = client(plugins)
    send(c, plugin_zip())
    print_ = plugins.rows["note-tools"].fingerprint
    path = "/api/plugins/custom/note-tools/approve"
    wrong = c.post(
        path, json={"fingerprint": print_, "skills": ["tidy"], "credential": {"signed": "x"}}, headers=OURS
    )
    assert (wrong.status_code, wrong.json()["detail"]) == (409, "plugin.passkey_failed")
    stale = c.post(path, json={"fingerprint": "0" * 64, "skills": ["tidy"]}, headers=OURS)
    assert (stale.status_code, stale.json()["detail"]) == (409, "plugin.changed")
    unknown = c.post(
        "/api/plugins/custom/nothing-here/approve/options", json={"fingerprint": print_}, headers=OURS
    )
    assert (unknown.status_code, unknown.json()["detail"]) == (409, "plugin.unknown_plugin")
    assert plugins.rows["note-tools"].status == "requested"


def test_badly_shaped_approvals_are_refused_before_anything_runs() -> None:
    plugins = SigningPlugins()
    c = client(plugins)
    send(c, plugin_zip())
    path = "/api/plugins/custom/note-tools/approve"
    for body in (
        {"fingerprint": "short", "skills": ["tidy"]},
        {"fingerprint": "a" * 64, "skills": ["Bad Skill"]},
        {"fingerprint": "a" * 64, "skills": ["tidy"] * 101},
        {"fingerprint": "a" * 64, "skills": ["tidy"], "extra": 1},
    ):
        assert c.post(path, json=body, headers=OURS).status_code == 422
    assert c.post(path, json={"fingerprint": "a" * 64}).status_code == 403  # not from our page
    assert c.post("/api/plugins/custom/note-tools/off", json={}).status_code == 403
    assert plugins.rows["note-tools"].status == "requested"
