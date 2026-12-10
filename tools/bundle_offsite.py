"""Copy each bundle backup off the box, to any S3-compatible store (ADR-047 slice 4).

Run inside the ``app`` container by ``deploy/backup.sh`` / ``backup.ps1`` after a
backup is sealed, never by hand except ``set-secret`` and ``check``. A backup that
stays on the box it protects is lost with the box, so the sealed file
(``/backup-work/backup.age``) is copied to a bucket the owner chooses: Cloudflare
R2, Amazon S3, Backblaze B2, Wasabi, MinIO or any other store that speaks the S3
API. Each customer uses their own account; nothing goes to us.

**Settings live in the app data**, so a backup and a move carry them:

- ``/data/config/offsite.yaml``: ``endpoint`` (``https://...``, the store's
  address with no path), ``bucket``, ``region`` (``auto`` for R2, the default),
  ``prefix`` (the folder in the bucket, default ``agentzaaheen/``),
  ``access_key_id``, and ``prune`` (default ``true``: the 7 daily / 4 weekly /
  6 monthly rule of ``tools.bundle_retention`` runs in the bucket too, after
  each upload). No file: no off-box copy, and the backup says so.
- ``/data/config/offsite-secret.sealed``: the store's secret key, **sealed with
  the vault master key** (``core.vault``, AES-256-GCM, bound to its own slot),
  written by ``set-secret`` from standard input. So the secret is never in a
  file, a backup or a log in plain text, and never on a command line. The key
  given should be allowed to write and list (and delete, for ``prune``) only in
  that one bucket.

**How it talks to the store.** Three plain HTTPS requests (PUT an object, GET a
list, DELETE an object), signed with AWS Signature Version 4 by the ~40 lines in
:func:`sign` (stdlib ``hmac``/``hashlib``) and sent with ``httpx``, which the
app already uses. ``boto3``/``rclone`` were not added: they are large for three
requests, and every new dependency is supply-chain risk (Rulebook §4). The
signer is checked against AWS's own published examples in the tests. Only
``https`` addresses are accepted, so the key's signature and the backup never
cross a network in the clear (the backup is encrypted anyway). One object is
sent in one PUT, which stores accept up to 5 GB; a bigger backup is refused with
that reason (multipart upload is a follow-up if a backup ever gets that big).

Commands:
    set-secret   read the store's secret key (one line) on standard input and seal it
    check        list the bucket's backups with the saved settings: proves address, bucket and key
    upload NAME  copy /backup-work/backup.age to the bucket as PREFIX+NAME, then prune the bucket
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import html
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict
from urllib.parse import quote, urlsplit
from uuid import NAMESPACE_URL, uuid5

import httpx
import yaml
from pydantic import SecretStr, ValidationError

from agentzaaheen.core.vault import (
    CredentialSlot,
    Keyring,
    SealedSecret,
    VaultError,
    load_master_key,
    open_secret,
    seal,
)
from tools.bundle_retention import NAME as BACKUP_NAME
from tools.bundle_retention import to_remove

DATA = Path("/data")
WORK = Path("/backup-work")
SEALED = "backup.age"
CONFIG = Path("config") / "offsite.yaml"
SEALED_KEY_FILE = Path("config") / "offsite-secret.sealed"
VAULT_KEY = Path("keys") / "vault.key"
MAX_PUT = 5 * 1000**3  # one PUT may carry up to 5 GB on S3 and R2
CHUNK = 1 << 20
TIMEOUT = httpx.Timeout(60.0, connect=15.0)
EMPTY_HASH = hashlib.sha256(b"").hexdigest()
SLOT = CredentialSlot(
    tenant_id=uuid5(NAMESPACE_URL, "agentzaaheen:bundle"),
    project_id=uuid5(NAMESPACE_URL, "agentzaaheen:bundle:offsite-backup"),
    connector="offsite-backup",
    name="secret_access_key",
    environment="production",
)
BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
PREFIX = re.compile(r"^([A-Za-z0-9._-]+/)*$")
ACCESS_KEY = re.compile(r"^[A-Za-z0-9+/=._-]{3,128}$")
REGION = re.compile(r"^[a-z0-9-]{1,32}$")
UNRESERVED = "-_.~"


class OffsiteError(Exception):
    """The off-box copy could not be made or checked; the message says why, never with a secret."""


def tell(text: str) -> None:
    """One plain line for the owner and the backup log, on standard error."""
    print(f"offsite: {text}", file=sys.stderr)


@dataclass(frozen=True)
class Store:
    """Where the off-box copies go, and the key to put them there."""

    endpoint: str
    bucket: str
    region: str
    prefix: str
    access_key_id: str
    secret: SecretStr
    prune: bool = True

    @property
    def host(self) -> str:
        """The store's host (and port, when not 443): what the signature covers."""
        return urlsplit(self.endpoint).netloc


# ---- settings ---------------------------------------------------------------------------------------


def _text(settings: Mapping[str, object], key: str, default: str | None = None) -> str:
    value = settings.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise OffsiteError(f"{CONFIG.as_posix()} needs '{key}:' (text)")
    return value.strip()


class Settings(TypedDict):
    """What ``offsite.yaml`` says, checked (the secret is kept apart)."""

    endpoint: str
    bucket: str
    region: str
    prefix: str
    access_key_id: str
    prune: bool


def read_settings(data: Path = DATA) -> Settings | None:
    """The checked settings from ``offsite.yaml`` (without the secret); ``None`` when there is no file."""
    path = data / CONFIG
    if not path.is_file():
        return None
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise OffsiteError(f"{CONFIG.as_posix()} is not valid YAML; fix it") from exc
    if not isinstance(loaded, dict):
        raise OffsiteError(f"{CONFIG.as_posix()} must be a list of 'name: value' lines")
    endpoint = _text(loaded, "endpoint").rstrip("/")
    parts = urlsplit(endpoint)
    if parts.scheme != "https" or not parts.hostname or parts.path or parts.query or "@" in parts.netloc:
        raise OffsiteError(
            f"'endpoint' in {CONFIG.as_posix()} must be the store's https:// address with nothing after the"
            " host, for example https://ACCOUNT.r2.cloudflarestorage.com"
        )
    bucket = _text(loaded, "bucket")
    if not BUCKET.match(bucket):
        raise OffsiteError(f"'bucket' in {CONFIG.as_posix()} is not a bucket name (lower case, 3-63 letters)")
    prefix = _text(loaded, "prefix", "agentzaaheen/").strip("/") + "/"
    if not PREFIX.match(prefix) or ".." in prefix.split("/"):
        raise OffsiteError(f"'prefix' in {CONFIG.as_posix()} may hold only letters, digits, . _ - and /")
    access = _text(loaded, "access_key_id")
    if not ACCESS_KEY.match(access):
        raise OffsiteError(f"'access_key_id' in {CONFIG.as_posix()} does not look like an access key id")
    region = _text(loaded, "region", "auto")
    if not REGION.match(region):
        raise OffsiteError(f"'region' in {CONFIG.as_posix()} is not a region name (for R2 it is 'auto')")
    prune = loaded.get("prune", True)
    if not isinstance(prune, bool):
        raise OffsiteError(f"'prune' in {CONFIG.as_posix()} must be true or false")
    return {
        "endpoint": endpoint,
        "bucket": bucket,
        "region": region,
        "prefix": prefix,
        "access_key_id": access,
        "prune": prune,
    }


def keyring(data: Path = DATA) -> Keyring:
    """The vault master key in the app data, as a keyring."""
    try:
        key = load_master_key(data / VAULT_KEY)
    except VaultError as exc:
        raise OffsiteError(f"the vault master key could not be used ({exc.code})") from exc
    return Keyring([key], current_id=key.key_id)


def set_secret(text: str, data: Path = DATA) -> Path:
    """Seal the store's secret key with the vault master key into ``offsite-secret.sealed``."""
    secret = text.strip()
    if not secret or any(ch.isspace() for ch in secret):
        raise OffsiteError("no secret key was given (paste it as one line, then press Enter)")
    sealed = seal(SecretStr(secret), SLOT, keyring(data))
    target = data / SEALED_KEY_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".new")
    temporary.unlink(missing_ok=True)
    temporary.touch(mode=0o600)
    temporary.write_text(sealed.model_dump_json(), encoding="utf-8")
    temporary.replace(target)
    return target


def load_store(data: Path = DATA) -> Store | None:
    """The store to copy to (settings + opened secret); ``None`` when no off-box copy is set up."""
    settings = read_settings(data)
    if settings is None:
        return None
    path = data / SEALED_KEY_FILE
    if not path.is_file():
        raise OffsiteError(
            f"{CONFIG.as_posix()} is there but the secret key is not: run"
            " 'docker compose exec -T app python -m tools.bundle_offsite set-secret' and paste it"
        )
    try:
        sealed = SealedSecret.model_validate_json(path.read_text(encoding="utf-8"))
        secret = open_secret(sealed, SLOT, keyring(data))
    except (ValidationError, VaultError) as exc:
        raise OffsiteError(
            f"the sealed secret key ({SEALED_KEY_FILE.as_posix()}) could not be opened with this box's"
            " vault master key; run set-secret again"
        ) from exc
    return Store(secret=secret, **settings)


# ---- AWS Signature Version 4 ------------------------------------------------------------------------


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def canonical_query(query: Sequence[tuple[str, str]]) -> str:
    """The query as SigV4 wants it: each name and value encoded, sorted by name then value."""
    encoded = sorted((quote(k, safe=UNRESERVED), quote(v, safe=UNRESERVED)) for k, v in query)
    return "&".join(f"{k}={v}" for k, v in encoded)


def sign(  # noqa: PLR0913  # the request's parts and the key: what SigV4 signs
    method: str,
    path: str,
    *,
    query: Sequence[tuple[str, str]],
    headers: Mapping[str, str],
    payload_hash: str,
    store: Store,
    now: datetime,
) -> str:
    """The ``Authorization`` header for one request (AWS Signature Version 4, service ``s3``).

    ``headers`` are every header signed (lower-case names), ``host`` and ``x-amz-*`` included.
    """
    day, stamp = now.strftime("%Y%m%d"), now.strftime("%Y%m%dT%H%M%SZ")
    names = sorted(headers)
    canonical = "\n".join(
        [
            method,
            quote(path, safe="/" + UNRESERVED),
            canonical_query(query),
            *(f"{name}:{headers[name].strip()}" for name in names),
            "",
            ";".join(names),
            payload_hash,
        ]
    )
    scope = f"{day}/{store.region}/s3/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()]
    )
    key = ("AWS4" + store.secret.get_secret_value()).encode("utf-8")
    for part in (day, store.region, "s3", "aws4_request"):
        key = _hmac(key, part)
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return (
        f"AWS4-HMAC-SHA256 Credential={store.access_key_id}/{scope}, "
        f"SignedHeaders={';'.join(names)}, Signature={signature}"
    )


# ---- the three requests -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Call:
    """One request to sign: its method, path (``/bucket/key``), query and payload hash."""

    method: str
    path: str
    query: Sequence[tuple[str, str]] = ()
    payload_hash: str = EMPTY_HASH


def _signed(store: Store, call: Call, now: datetime) -> dict[str, str]:
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    headers = {"host": store.host, "x-amz-content-sha256": call.payload_hash, "x-amz-date": stamp}
    authorization = sign(
        call.method,
        call.path,
        query=call.query,
        headers=headers,
        payload_hash=call.payload_hash,
        store=store,
        now=now,
    )
    return {**headers, "authorization": authorization}


def _error(what: str, response: httpx.Response) -> OffsiteError:
    code = re.search(r"<Code>([^<]{1,64})</Code>", response.text)
    said = f" ({html.unescape(code.group(1))})" if code else ""
    return OffsiteError(f"{what}: the store answered {response.status_code}{said}")


def _send(client: httpx.Client, what: str, request: httpx.Request) -> httpx.Response:
    try:
        response = client.send(request)
    except httpx.HTTPError as exc:
        raise OffsiteError(f"{what}: the store could not be reached ({type(exc).__name__})") from exc
    if not response.is_success:
        raise _error(what, response)
    return response


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def _chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as handle:
        while block := handle.read(CHUNK):
            yield block


def put(client: httpx.Client, store: Store, name: str, source: Path, now: datetime) -> int:
    """Copy ``source`` to the bucket as ``prefix + name``; its size in bytes."""
    size = source.stat().st_size
    if size > MAX_PUT:
        raise OffsiteError(
            f"the backup is {size / 1000**3:.1f} GB; one upload may carry up to 5 GB, so it was not copied"
        )
    path = f"/{store.bucket}/{store.prefix}{name}"
    payload = _file_hash(source)
    headers = {**_signed(store, Call("PUT", path, payload_hash=payload), now), "content-length": str(size)}
    url = store.endpoint + quote(path, safe="/" + UNRESERVED)
    request = client.build_request("PUT", url, headers=headers, content=_chunks(source))
    _send(client, f"copying {name}", request)
    return size


def listed(client: httpx.Client, store: Store, now: datetime) -> list[str]:
    """The backup names under the prefix in the bucket (only names this bundle makes)."""
    names: list[str] = []
    after = ""
    while True:
        query = [("list-type", "2"), ("prefix", store.prefix)]
        if after:
            query.append(("continuation-token", after))
        path = f"/{store.bucket}"
        url = f"{store.endpoint}{path}?{canonical_query(query)}"
        headers = _signed(store, Call("GET", path, query), now)
        body = _send(client, "listing the bucket", client.build_request("GET", url, headers=headers)).text
        for key in re.findall(r"<Key>([^<]*)</Key>", body):
            name = html.unescape(key).removeprefix(store.prefix)
            if BACKUP_NAME.match(name):
                names.append(name)
        more = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", body)
        if "<IsTruncated>true</IsTruncated>" not in body or not more:
            return names
        after = html.unescape(more.group(1))


def delete(client: httpx.Client, store: Store, name: str, now: datetime) -> None:
    """Remove ``prefix + name`` from the bucket."""
    path = f"/{store.bucket}/{store.prefix}{name}"
    headers = _signed(store, Call("DELETE", path), now)
    url = store.endpoint + quote(path, safe="/" + UNRESERVED)
    _send(client, f"removing the old copy {name}", client.build_request("DELETE", url, headers=headers))


def prune(client: httpx.Client, store: Store, now: datetime) -> list[str]:
    """Remove the copies in the bucket that the keep rule lets go; their names."""
    gone = to_remove(listed(client, store, now))
    for name in gone:
        delete(client, store, name, now)
    return gone


# ---- the commands -----------------------------------------------------------------------------------


def new_client() -> httpx.Client:
    """The HTTP client for the store: time limits, no redirects (a signed request goes only where asked)."""
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False)


def upload(
    name: str,
    data: Path = DATA,
    work: Path = WORK,
    *,
    client: httpx.Client | None = None,
    now: datetime | None = None,
) -> bool:
    """Copy the sealed backup off the box and prune the bucket; ``False`` when no copy is set up."""
    if not BACKUP_NAME.match(name):
        raise OffsiteError(f"'{name}' is not a backup's name")
    store = load_store(data)
    if store is None:
        return False
    source = work / SEALED
    if not source.is_file():
        raise OffsiteError("there is no sealed backup to copy")
    when = now or datetime.now(UTC)
    with client or new_client() as http:
        size = put(http, store, name, source, when)
        where = read_settings(data)  # the plain settings, never the store that holds the opened secret
        place = (
            f"{where['bucket']}/{where['prefix']} at {urlsplit(where['endpoint']).netloc}"
            if where
            else "the bucket"
        )
        tell(f"copied {name} ({size / (1 << 20):.1f} MB) off this box to {place}.")
        if store.prune:
            gone = prune(http, store, when)
            if gone:
                tell(
                    f"pruned {len(gone)} old copies from the bucket (the rule keeps 7 daily, 4 weekly and 6"
                    f" monthly): {', '.join(gone)}."
                )
    return True


def check(
    data: Path = DATA, *, client: httpx.Client | None = None, now: datetime | None = None
) -> int | None:
    """List the bucket with the saved settings; how many backups are there (``None``: not set up)."""
    store = load_store(data)
    if store is None:
        return None
    with client or new_client() as http:
        return len(listed(http, store, now or datetime.now(UTC)))


def main(argv: Sequence[str] | None = None, *, data: Path = DATA, work: Path = WORK) -> int:
    """Run one command; 0 when it worked (or nothing is set up), 1 (after saying why) when it did not."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["set-secret", "check", "upload"])
    parser.add_argument("name", nargs="?", help="with upload: the backup's file name")
    ns = parser.parse_args(argv)
    off = (
        f"no off-box copy is set up ({CONFIG.as_posix()} is not there), so this backup stays on this box"
        " only. Next: set one up (README, 'Nightly backups') so a lost box does not lose its backups."
    )
    try:
        if ns.command == "set-secret":
            set_secret(sys.stdin.readline(), data)
            tell(f"saved the secret key, sealed with the vault master key, in {SEALED_KEY_FILE.as_posix()}.")
            tell("(the key itself is not shown or kept in plain text.)")
        elif ns.command == "check":
            found = check(data)
            if found is None:
                tell(off)
            else:
                tell(f"the store answered: {found} backups there. The settings and the key work.")
        elif not upload(ns.name or "", data, work):
            tell(off)
    except (OffsiteError, OSError) as exc:
        tell(f"off-box copy FAILED: {exc}. The backup on this box is not affected.")
        tell(
            f"Next: check {CONFIG.as_posix()} and the key (python -m tools.bundle_offsite check), then make"
            " a backup again."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
