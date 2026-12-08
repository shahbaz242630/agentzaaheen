"""Where the dashboard may be reached: this computer's own address, and one https site address (ADR-042 §8).

Out of the box the dashboard answers only at ``localhost`` (and ``127.0.0.1``).
An owner may set one **site address** (``https://team.example.com``), served by
their own tunnel or reverse proxy. While it is set, the dashboard answers there
too: both at once. A passkey is made for the host name it was made at (its
``rp_id``), so a passkey made at localhost works only at localhost, and one
made at the site address only there.

:func:`site_address` is the one check of what an owner types: https only, a
real host name (an international name becomes its ASCII form), no path, query,
fragment or user name, the default port or one explicit port. It gives the
address in the one form a browser names that origin, so it can be compared as
text with the ``Origin`` header.

:class:`Sites` holds both, changed at once when the owner saves a new address.
Each web request is matched to one of them by its ``Host`` header (host name
equality, never a substring). While a request is handled, :func:`current_site`
says which one it came through, so a passkey check uses that host's name and
origin; outside a request (background jobs) it is ``None``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from ipaddress import ip_address
from urllib.parse import urlsplit

from agentzaaheen.core.auth.passkeys import Site

LOCAL_RP_ID = "localhost"
LOCAL_HOST_NAMES = frozenset({"localhost", "127.0.0.1"})
MAX_ADDRESS_CHARS = 300
HTTPS_PORT = 443
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$", re.ASCII)
_MAX_HOST_CHARS = 253
_TOP_LEVEL = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$", re.ASCII)  # never all digits
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".invalid", ".test", ".example", ".home.arpa")


class SiteAddressError(ValueError):
    """A site address that cannot be used. ``code`` says why (safe to log, audit and show)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


NOT_HTTPS = "site.not_https"
HAS_PATH = "site.has_path"  # a path, a query or a fragment: the address is only scheme, host and port
HAS_USER = "site.has_user"  # a user name or password before the host
BAD_HOST = "site.bad_host"
IP_ADDRESS = "site.ip_address"  # passkeys need a name, not a number
LOCAL_NAME = "site.local_name"  # localhost and names that never reach the internet
BAD_PORT = "site.bad_port"
TOO_LONG = "site.too_long"
PROBLEMS = frozenset({NOT_HTTPS, HAS_PATH, HAS_USER, BAD_HOST, IP_ADDRESS, LOCAL_NAME, BAD_PORT, TOO_LONG})


def _ascii_host(raw: str) -> str:
    """The host name in its ASCII form (an international name as ``xn--``), lowercase; else ``BAD_HOST``."""
    if not raw:
        raise SiteAddressError(BAD_HOST)
    try:
        ascii_name = raw.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise SiteAddressError(BAD_HOST) from None
    if len(ascii_name) > _MAX_HOST_CHARS:
        raise SiteAddressError(BAD_HOST)
    labels = ascii_name.split(".")
    if len(labels) < 2 or not all(_LABEL.fullmatch(label) for label in labels):  # name.tld
        raise SiteAddressError(BAD_HOST)
    if not _TOP_LEVEL.fullmatch(labels[-1]):
        raise SiteAddressError(BAD_HOST)
    return ascii_name


def _is_ip(host: str) -> bool:
    try:
        ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def site_address(text: str) -> str:
    """The site address ``text`` names, as a browser names that origin (``https://host[:port]``).

    Raises :class:`SiteAddressError` with one ``site.*`` code when it cannot be used.
    """
    address = text.strip()
    if len(address) > MAX_ADDRESS_CHARS:
        raise SiteAddressError(TOO_LONG)
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in address):
        raise SiteAddressError(BAD_HOST)
    if not address.lower().startswith("https://"):
        raise SiteAddressError(NOT_HTTPS)
    try:
        parts = urlsplit(address)
    except ValueError:
        raise SiteAddressError(BAD_HOST) from None
    if "?" in address or "#" in address or parts.path not in {"", "/"}:
        raise SiteAddressError(HAS_PATH)
    if "@" in parts.netloc:
        raise SiteAddressError(HAS_USER)
    netloc = parts.netloc
    if netloc.startswith("["):
        raise SiteAddressError(IP_ADDRESS)
    host, colon, port_text = netloc.rpartition(":") if ":" in netloc else (netloc, "", "")
    port = HTTPS_PORT
    if colon:
        if not port_text.isascii() or not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
            raise SiteAddressError(BAD_PORT)
        port = int(port_text)
    if _is_ip(host):
        raise SiteAddressError(IP_ADDRESS)
    if host.lower() == LOCAL_RP_ID:
        raise SiteAddressError(LOCAL_NAME)
    name = _ascii_host(host)
    if name == LOCAL_RP_ID or name.endswith(_LOCAL_SUFFIXES) or _is_ip(name):
        raise SiteAddressError(LOCAL_NAME)
    return f"https://{name}" if port == HTTPS_PORT else f"https://{name}:{port}"


def site_of(address: str) -> Site:
    """The passkey site of a checked site address: its host name is the ``rp_id``, the address the origin."""
    checked = site_address(address)
    host = urlsplit(checked).hostname
    if host is None:  # pragma: no cover  # site_address always gives a host
        raise SiteAddressError(BAD_HOST)
    return Site(rp_id=host, origin=checked)


def is_local(site: Site) -> bool:
    """Whether ``site`` is this computer's own address (``localhost``)."""
    return site.rp_id == LOCAL_RP_ID


def _host_and_port(host_header: str) -> tuple[str, int | None] | None:
    """The host name and port a ``Host`` header names, or ``None`` when it names none that could be ours."""
    if not host_header or len(host_header) > MAX_ADDRESS_CHARS or "@" in host_header or "/" in host_header:
        return None
    try:
        parts = urlsplit(f"//{host_header}")
        port = parts.port
    except ValueError:
        return None
    if parts.hostname is None:
        return None
    return parts.hostname.rstrip("."), port


class Sites:
    """This computer's own address and the site address, as now set; what each request came through."""

    def __init__(self, local: Site, remote: Site | None = None) -> None:
        """``local`` is the dashboard at localhost; ``remote`` the owner's site address, if set."""
        self._local = local
        self._remote = remote

    @property
    def local(self) -> Site:
        """This computer's own address (``http://localhost:<port>``)."""
        return self._local

    @property
    def remote(self) -> Site | None:
        """The site address, or ``None`` while none is set."""
        return self._remote

    def set_remote(self, address: str | None) -> None:
        """Use ``address`` (a checked site address) from now on, or none; answered at once, no restart."""
        self._remote = None if address is None else site_of(address)

    def for_host(self, host_header: str) -> Site | None:
        """The site a request with this ``Host`` header came through, or ``None`` (refused).

        Local names (``localhost``, ``127.0.0.1``, any port: the server listens on this computer only)
        give the local site. The site address's exact host name, with its port or none, gives it.
        """
        found = _host_and_port(host_header)
        if found is None:
            return None
        host, port = found
        if host in LOCAL_HOST_NAMES:
            return self._local
        remote = self._remote
        if remote is None or host != remote.rp_id:
            return None
        wanted = urlsplit(remote.origin).port or HTTPS_PORT
        return remote if port is None or port == wanted else None


_CURRENT: ContextVar[Site | None] = ContextVar("agentzaaheen_site", default=None)


def current_site() -> Site | None:
    """The site the request being handled came through; ``None`` outside a web request."""
    return _CURRENT.get()


@contextmanager
def through(site: Site) -> Iterator[None]:
    """While the block runs, :func:`current_site` is ``site`` (set by the web door for one request)."""
    token = _CURRENT.set(site)
    try:
        yield
    finally:
        _CURRENT.reset(token)
