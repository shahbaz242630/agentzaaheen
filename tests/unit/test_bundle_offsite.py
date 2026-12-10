"""The off-box copy of each backup (ADR-047 slice 4): any S3-compatible store, signed with SigV4.

Nothing here talks to a real store: a pretend one (httpx.MockTransport) keeps objects in a dict.
Every address, bucket and key below is made up.
"""

from __future__ import annotations

import hashlib
import io
import os
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.vault import MasterKey
from tools import bundle_offsite
from tools.bundle_offsite import OffsiteError, Store, load_store, read_settings, set_secret, sign, upload

NOW = datetime(2026, 1, 20, 3, 30, tzinfo=UTC)
SEALED_KEY_FILE = "made-up-secret-key-for-tests-0123456789"  # nosec B105  # made up here
SETTINGS = """\
endpoint: https://store.example.test
bucket: made-up-bucket
region: auto
prefix: agentzaaheen/
access_key_id: MADEUPACCESSKEY01
"""


def backup_name(day: int) -> str:
    return f"agentzaaheen-backup-2026-01-{day:02d}-033000.age"


@pytest.fixture
def world(tmp_path: Path) -> tuple[Path, Path]:
    """The app data (a vault master key, offsite.yaml, the sealed secret) and a sealed backup in work."""
    data, work = tmp_path / "data", tmp_path / "work"
    (data / "keys").mkdir(parents=True)
    (data / "config").mkdir()
    key_file = data / "keys" / "vault.key"
    key_file.write_text(MasterKey.generate("vault-1").to_file_text(), encoding="ascii")
    if os.name == "posix":
        key_file.chmod(0o600)
    (data / "config" / "offsite.yaml").write_text(SETTINGS, encoding="utf-8")
    set_secret(SEALED_KEY_FILE + "\n", data)
    work.mkdir()
    (work / "backup.age").write_bytes(b"age-encryption.org/v1 made up " * 100)
    return data, work


class FakeStore:
    """A pretend S3: PUT, list (two keys a page, to test paging) and DELETE, with every request kept."""

    def __init__(self, objects: dict[str, bytes] | None = None, *, fail: int | None = None) -> None:
        self.objects = dict(objects or {})
        self.fail = fail
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=MADEUPACCESSKEY01/")
        assert request.headers["host"] == "store.example.test"
        if self.fail:
            return httpx.Response(self.fail, text="<Error><Code>AccessDenied</Code></Error>")
        path = unquote(request.url.path)
        bucket, _, key = path.lstrip("/").partition("/")
        assert bucket == "made-up-bucket"
        if request.method == "PUT":
            body = request.read()
            assert request.headers["x-amz-content-sha256"] == hashlib.sha256(body).hexdigest()
            assert int(request.headers["content-length"]) == len(body)
            self.objects[key] = body
            return httpx.Response(200)
        if request.method == "DELETE":
            self.objects.pop(key, None)
            return httpx.Response(204)
        query = dict(parse_qsl(urlsplit(str(request.url)).query))
        keys = sorted(k for k in self.objects if k.startswith(query["prefix"]))
        start = int(query.get("continuation-token", "0"))
        page, more = keys[start : start + 2], start + 2 < len(keys)
        contents = "".join(f"<Contents><Key>{k}</Key></Contents>" for k in page)
        token = f"<NextContinuationToken>{start + 2}</NextContinuationToken>" if more else ""
        truncated = f"<IsTruncated>{str(more).lower()}</IsTruncated>"
        listing = f"<ListBucketResult>{truncated}{contents}{token}</ListBucketResult>"
        return httpx.Response(200, text=listing)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))


def no_secret_in(requests: list[httpx.Request]) -> None:
    for request in requests:
        assert SEALED_KEY_FILE not in str(request.url)
        assert all(SEALED_KEY_FILE not in value for value in request.headers.values())


# ---- the signature: AWS's own published examples ---------------------------------------------------

AWS_EXAMPLE = Store(
    endpoint="https://examplebucket.s3.amazonaws.com",
    bucket="examplebucket",
    region="us-east-1",
    prefix="",
    access_key_id="AKIAIOSFODNN7EXAMPLE",  # AWS's documented example key, not a real one
    secret=SecretStr("wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),  # AWS's documented example secret
)
AWS_DAY = datetime(2013, 5, 24, tzinfo=UTC)
EMPTY = hashlib.sha256(b"").hexdigest()


def aws_headers(**extra: str) -> dict[str, str]:
    return {
        "host": "examplebucket.s3.amazonaws.com",
        "x-amz-content-sha256": EMPTY,
        "x-amz-date": "20130524T000000Z",
        **extra,
    }


def test_the_signature_matches_aws_example_get_object() -> None:
    got = sign(
        "GET",
        "/test.txt",
        query=[],
        headers=aws_headers(range="bytes=0-9"),
        payload_hash=EMPTY,
        store=AWS_EXAMPLE,
        now=AWS_DAY,
    )
    assert got == (
        "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


def test_the_signature_matches_aws_example_list_objects() -> None:
    got = sign(
        "GET",
        "/",
        query=[("prefix", "J"), ("max-keys", "2")],  # sorted by the signer
        headers=aws_headers(),
        payload_hash=EMPTY,
        store=AWS_EXAMPLE,
        now=AWS_DAY,
    )
    assert got.endswith("Signature=34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7")


# ---- settings and the sealed secret -----------------------------------------------------------------


def test_the_settings_are_read_with_their_defaults(world: tuple[Path, Path]) -> None:
    data, _ = world
    (data / "config" / "offsite.yaml").write_text(
        "endpoint: https://store.example.test/\nbucket: made-up-bucket\naccess_key_id: MADEUPACCESSKEY01\n",
        encoding="utf-8",
    )
    assert read_settings(data) == {
        "endpoint": "https://store.example.test",
        "bucket": "made-up-bucket",
        "region": "auto",
        "prefix": "agentzaaheen/",
        "access_key_id": "MADEUPACCESSKEY01",
        "prune": True,
    }


def test_no_settings_file_means_no_off_box_copy(tmp_path: Path) -> None:
    assert read_settings(tmp_path) is None
    assert load_store(tmp_path) is None


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ("endpoint: http://store.example.test", "https://"),
        ("endpoint: https://store.example.test/some/path", "nothing after the host"),
        ("endpoint: https://user@store.example.test", "nothing after the host"),
        ("endpoint: ''", "needs 'endpoint:'"),
        ("bucket: Not_A_Bucket", "not a bucket name"),
        ("prefix: ../elsewhere", "may hold only"),
        ("prefix: 'has space/'", "may hold only"),
        ("access_key_id: 'has space'", "does not look like an access key id"),
        ("region: Not A Region", "not a region name"),
        ("prune: sometimes", "true or false"),
    ],
)
def test_settings_that_cannot_be_used_say_what_to_fix(
    world: tuple[Path, Path], change: str, why: str
) -> None:
    data, _ = world
    key = change.split(":", 1)[0]
    kept = [line for line in SETTINGS.splitlines() if not line.startswith(f"{key}:")]
    (data / "config" / "offsite.yaml").write_text("\n".join([*kept, change]) + "\n", encoding="utf-8")
    with pytest.raises(OffsiteError, match=why):
        read_settings(data)


@pytest.mark.parametrize(("text", "why"), [("endpoint: [", "not valid YAML"), ("- a list\n", "name: value")])
def test_a_settings_file_that_is_not_a_mapping_is_refused(tmp_path: Path, text: str, why: str) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "offsite.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(OffsiteError, match=why):
        read_settings(tmp_path)


def test_the_secret_is_sealed_never_kept_in_plain_text_and_opens_again(world: tuple[Path, Path]) -> None:
    data, _ = world
    sealed = data / "config" / "offsite-secret.sealed"
    assert SEALED_KEY_FILE.encode() not in sealed.read_bytes()
    if os.name == "posix":
        assert sealed.stat().st_mode & 0o777 == 0o600
    store = load_store(data)
    assert store is not None
    assert store.secret.get_secret_value() == SEALED_KEY_FILE
    assert SEALED_KEY_FILE not in repr(store)
    assert store.host == "store.example.test"


@pytest.mark.parametrize("text", ["", "\n", "two words\n"])
def test_an_empty_or_broken_secret_is_refused(world: tuple[Path, Path], text: str) -> None:
    data, _ = world
    with pytest.raises(OffsiteError, match="no secret key was given"):
        set_secret(text, data)


def test_settings_without_the_secret_say_how_to_give_it(world: tuple[Path, Path]) -> None:
    data, _ = world
    (data / "config" / "offsite-secret.sealed").unlink()
    with pytest.raises(OffsiteError, match="set-secret"):
        load_store(data)


def test_a_secret_sealed_by_another_box_or_changed_is_refused(world: tuple[Path, Path]) -> None:
    data, _ = world
    (data / "keys" / "vault.key").write_text(MasterKey.generate("vault-1").to_file_text(), encoding="ascii")
    with pytest.raises(OffsiteError, match="could not be opened with this box's vault master key"):
        load_store(data)
    (data / "config" / "offsite-secret.sealed").write_text("{not json", encoding="utf-8")
    with pytest.raises(OffsiteError, match="could not be opened"):
        load_store(data)


def test_no_vault_key_is_said(world: tuple[Path, Path]) -> None:
    data, _ = world
    (data / "keys" / "vault.key").unlink()
    with pytest.raises(OffsiteError, match="vault master key could not be used"):
        set_secret(SEALED_KEY_FILE, data)


# ---- the copy, and the keep rule in the bucket -----------------------------------------------------


def test_the_backup_is_copied_under_the_prefix_and_old_copies_are_pruned(world: tuple[Path, Path]) -> None:
    data, work = world
    old = {f"agentzaaheen/{backup_name(day)}": b"old" for day in range(1, 19)}
    mine = {"agentzaaheen/notes.txt": b"x", "other/agentzaaheen-backup-2026-01-01-033000.age": b"x"}
    store = FakeStore({**old, **mine})
    assert upload(backup_name(20), data, work, client=store.client(), now=NOW) is True
    assert store.objects[f"agentzaaheen/{backup_name(20)}"] == (work / "backup.age").read_bytes()
    kept = sorted(k for k in store.objects if k.startswith("agentzaaheen/agentzaaheen-backup-"))
    # The 7 newest nights that have one (13-18 and 20), and the newest of each ISO week (4, 11, 18, 20).
    assert kept == [f"agentzaaheen/{backup_name(day)}" for day in (4, 11, 13, 14, 15, 16, 17, 18, 20)]
    for name, body in mine.items():  # never removed: not a backup's name, or not under the prefix
        assert store.objects[name] == body
    no_secret_in(store.requests)


def test_pruning_in_the_bucket_can_be_turned_off(world: tuple[Path, Path]) -> None:
    data, work = world
    with (data / "config" / "offsite.yaml").open("a", encoding="utf-8") as settings:
        settings.write("prune: false\n")
    old = {f"agentzaaheen/{backup_name(day)}": b"old" for day in range(1, 19)}
    store = FakeStore(old)
    upload(backup_name(20), data, work, client=store.client(), now=NOW)
    assert len(store.objects) == len(old) + 1
    assert {r.method for r in store.requests} == {"PUT"}


def test_nothing_set_up_means_nothing_sent(tmp_path: Path) -> None:
    store = FakeStore()
    assert upload(backup_name(20), tmp_path, tmp_path, client=store.client(), now=NOW) is False
    assert store.requests == []


def test_a_name_that_is_not_a_backup_is_refused(world: tuple[Path, Path]) -> None:
    data, work = world
    with pytest.raises(OffsiteError, match="is not a backup's name"):
        upload("../escape.age", data, work, client=FakeStore().client(), now=NOW)


def test_no_sealed_backup_is_said(world: tuple[Path, Path]) -> None:
    data, work = world
    (work / "backup.age").unlink()
    with pytest.raises(OffsiteError, match="no sealed backup"):
        upload(backup_name(20), data, work, client=FakeStore().client(), now=NOW)


def test_a_store_that_says_no_is_named_with_its_code_never_the_secret(world: tuple[Path, Path]) -> None:
    data, work = world
    store = FakeStore(fail=403)
    with pytest.raises(OffsiteError, match=r"answered 403 \(AccessDenied\)") as caught:
        upload(backup_name(20), data, work, client=store.client(), now=NOW)
    assert SEALED_KEY_FILE not in str(caught.value)


def test_a_store_that_cannot_be_reached_is_named(world: tuple[Path, Path]) -> None:
    data, work = world

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("made up: no route", request=request)

    client = httpx.Client(transport=httpx.MockTransport(down))
    with pytest.raises(OffsiteError, match=r"could not be reached \(ConnectError\)"):
        upload(backup_name(20), data, work, client=client, now=NOW)


def test_a_backup_too_big_for_one_upload_is_refused(
    world: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = world
    monkeypatch.setattr(bundle_offsite, "MAX_PUT", 10)
    store = FakeStore()
    with pytest.raises(OffsiteError, match="up to 5 GB"):
        upload(backup_name(20), data, work, client=store.client(), now=NOW)
    assert store.requests == []


def test_the_bucket_is_listed_page_by_page(world: tuple[Path, Path]) -> None:
    data, _ = world
    store = FakeStore({f"agentzaaheen/{backup_name(day)}": b"x" for day in range(1, 6)})
    assert bundle_offsite.check(data, client=store.client(), now=NOW) == 5
    assert len(store.requests) == 3  # two keys a page


# ---- the command line -------------------------------------------------------------------------------


def run_main(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], data: Path, work: Path, store: FakeStore | None = None
) -> int:
    if store is not None:
        monkeypatch.setattr(bundle_offsite, "new_client", store.client)
    return bundle_offsite.main(argv, data=data, work=work)


def test_set_secret_reads_one_line_and_never_shows_it(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = world
    monkeypatch.setattr("sys.stdin", io.StringIO("another-made-up-secret\n"))
    assert run_main(monkeypatch, ["set-secret"], data, work) == 0
    said = capsys.readouterr().err
    assert "sealed with the vault master key" in said
    assert "another-made-up-secret" not in said
    store = load_store(data)
    assert store is not None
    assert store.secret.get_secret_value() == "another-made-up-secret"


def test_check_says_what_it_found(
    world: tuple[Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data, work = world
    store = FakeStore({f"agentzaaheen/{backup_name(1)}": b"x"})
    assert run_main(monkeypatch, ["check"], data, work, store) == 0
    assert "1 backups there" in capsys.readouterr().err
    assert run_main(monkeypatch, ["check"], tmp_path / "nothing", work, store) == 0
    assert "no off-box copy is set up" in capsys.readouterr().err


def test_upload_says_what_it_did_and_what_it_pruned(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = world
    store = FakeStore({f"agentzaaheen/{backup_name(day)}": b"x" for day in range(1, 19)})
    assert run_main(monkeypatch, ["upload", backup_name(20)], data, work, store) == 0
    said = capsys.readouterr().err
    assert f"copied {backup_name(20)}" in said
    assert "off this box to made-up-bucket/agentzaaheen/ at store.example.test" in said
    assert "pruned" in said
    assert "keeps 7 daily, 4 weekly and 6 monthly" in said


def test_upload_when_nothing_is_set_up_says_so_and_is_not_a_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run_main(monkeypatch, ["upload", backup_name(20)], tmp_path, tmp_path) == 0
    said = capsys.readouterr().err
    assert "no off-box copy is set up" in said
    assert "Next:" in said


def test_a_failed_upload_says_failed_why_and_next(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = world
    assert run_main(monkeypatch, ["upload", backup_name(20)], data, work, FakeStore(fail=403)) == 1
    said = capsys.readouterr().err
    assert "off-box copy FAILED" in said
    assert "AccessDenied" in said
    assert "The backup on this box is not affected" in said
    assert "Next:" in said
    assert SEALED_KEY_FILE not in said


def test_upload_needs_the_name(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = world
    assert run_main(monkeypatch, ["upload"], data, work, FakeStore()) == 1
    assert "is not a backup's name" in capsys.readouterr().err
