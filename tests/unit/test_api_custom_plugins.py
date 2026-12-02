"""The Plugins tab's upload routes: list, review, upload, remove; only from our own page (ADR-041 4a)."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.custom_plugins import MAX_REQUEST_BYTES
from agentzaaheen.core.policy import PluginVerdict, Refusal
from agentzaaheen.core.registry import ItemError, PluginUpload, read_upload
from agentzaaheen.core.store import CustomPluginRow, StoreError, StoreErrorCode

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


def client(plugins: FakePlugins | None) -> TestClient:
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
    plugins = FakePlugins()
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
    c = client(FakePlugins())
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
    plugins = FakePlugins()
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
    plugins = FakePlugins()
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
    plugins = FakePlugins()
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
    plugins = FakePlugins()
    plugins.broken = True
    answer = client(plugins).get("/api/plugins/custom")
    assert (answer.status_code, answer.json()["detail"]) == (503, "plugin.store_unavailable")
