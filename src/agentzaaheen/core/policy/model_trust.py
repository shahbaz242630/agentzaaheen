"""When a model host may be trusted with customer data, and what an approval was given for (ADR-046 slice 4).

Decision 3: only the **owner** marks a host ``private``, and only when its test
passed, it is not on the **known-cloud list** below, the owner ticked the
attestation, and their passkey signed exactly that host (its id, its address's
SHA-256 and its model's name: :func:`trust_purpose`). Everything here is pure:
the checks the policy layer (``core.policy.model_host_control``) asks.

- :func:`is_known_cloud` compares the host name label by label: a listed name,
  or any name under it, or under a listed suffix. Never a substring.
- :func:`url_hash` is the address's SHA-256, kept on a folder's approval
  (migration 0045) and bound into the trust passkey.
- :func:`tie_of` / :func:`tied`: a folder set to "Your model host (private)"
  names the host it was approved for; when the chat's host is another one,
  the folder pauses until it is approved again.
- :func:`probe_trust` picks which address rules the Test's probe applies: a
  known cloud must be a public name on https 443 (``cloud``); any other host
  gets the wider rules for a customer's own machine (``private``: plain http
  only on a private network, never metadata or the SSH/Postgres/Redis ports).
  These are *network* rules only: whether customer data may go there is the
  row's trust and ``data_allowed`` alone.
"""

from __future__ import annotations

import hashlib
from typing import Literal
from urllib.parse import urlsplit

from agentzaaheen.core.policy.model_routes import CLOUD_DOORS, ModelHost
from agentzaaheen.core.store import HostTie

ProbeTrust = Literal["private", "cloud"]

ATTESTATION = "I run or control this machine and its logs; customer data may be sent to it"
"""What the owner ticks before a host is marked private (Decision 3c), shown on the page word for word."""

# Public model APIs: never "private", whoever asks. A listed name matches itself and any name under it.
KNOWN_CLOUD_HOSTS: tuple[str, ...] = (
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "openrouter.ai",
    "api.groq.com",
    "api.together.xyz",
    "api.mistral.ai",
    "api.deepseek.com",
    "api.fireworks.ai",
    "api.x.ai",
    "api.cerebras.ai",
)
# Clouds that give each customer their own name under theirs: only names *under* these match.
KNOWN_CLOUD_SUFFIXES: tuple[str, ...] = ("openai.azure.com", "huggingface.cloud")
# AWS Bedrock: ``bedrock-runtime.<region>.amazonaws.com`` (and its FIPS twin).
_BEDROCK_FIRST = frozenset({"bedrock-runtime", "bedrock-runtime-fips"})
_AMAZON = ("amazonaws", "com")
_BEDROCK_LABELS = 4  # bedrock-runtime . region . amazonaws . com


def _labels(host: str) -> tuple[str, ...]:
    return tuple(host.lower().rstrip(".").split("."))


def _under(labels: tuple[str, ...], name: str, *, itself: bool) -> bool:
    """Whether ``labels`` is ``name`` (when ``itself``) or a name under it, compared label by label."""
    want = _labels(name)
    if len(labels) < len(want) or (not itself and len(labels) == len(want)):
        return False
    return labels[len(labels) - len(want) :] == want


def is_known_cloud(host: str) -> bool:
    """Whether ``host`` (a host name, as ``urlsplit().hostname`` gives it) is a public model API."""
    labels = _labels(host)
    if not host or not all(labels):
        return False
    if any(_under(labels, name, itself=True) for name in KNOWN_CLOUD_HOSTS):
        return True
    if any(_under(labels, name, itself=False) for name in KNOWN_CLOUD_SUFFIXES):
        return True
    return len(labels) >= _BEDROCK_LABELS and labels[0] in _BEDROCK_FIRST and labels[-2:] == _AMAZON


def host_is_known_cloud(host: ModelHost) -> bool:
    """A cloud door (Anthropic, OpenAI) or a host on the known-cloud list: never marked private."""
    return host.kind in CLOUD_DOORS or is_known_cloud(urlsplit(host.base_url).hostname or "")


def url_hash(base_url: str) -> str:
    """The SHA-256 (hex) of a host's address, as it is stored (scheme, host and port)."""
    return hashlib.sha256(base_url.encode("utf-8")).hexdigest()


def short_hash(text: str) -> str:
    """The first 16 hex characters of the text's SHA-256: names a value in a purpose without showing it."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def trust_purpose(host_id: object, base_url: str, upstream_model: str) -> str:
    """The passkey purpose for marking exactly this host private: its id, address hash and model name."""
    return f"step:model-host-trust:{host_id}:{url_hash(base_url)}:{short_hash(upstream_model)}"


def tie_of(host: ModelHost | None) -> HostTie | None:
    """The tie a folder approved now records for ``host``: only a stored, private host has one."""
    if host is None or host.host_id is None or host.trust != "private":
        return None
    return HostTie(host.host_id, url_hash(host.base_url))


def tied(approved: HostTie | None, host: ModelHost | None) -> bool:
    """Whether a folder approved for ``approved`` may send to ``host`` now: the very same host, unchanged."""
    now = tie_of(host)
    return approved is not None and now is not None and approved == now


def probe_trust(host: ModelHost) -> ProbeTrust:
    """The address rules the Test's probe applies to ``host``: strict for a known cloud, else a customer's."""
    return "cloud" if host_is_known_cloud(host) else "private"
