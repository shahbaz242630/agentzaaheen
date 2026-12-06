"""The ``connect:`` block in a connector's ``plugin.yaml`` (F21): strict, optional, and safe to show."""

from __future__ import annotations

import copy
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.registry.connectors import read_connect, read_connector
from agentzaaheen.core.registry.files import ItemError

PLUGINS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"

CONNECT: dict[str, object] = {
    "display_name": "Acme Billing",
    "applies_to": "any",
    "key_format": r"^rk_(live|test)_[A-Za-z0-9]{10,200}$",
    "key_label": "Restricted key",
    "settings": [
        {"name": "account", "label": "Account name", "kind": "string", "pattern": r"^[a-z0-9-]{1,40}$"},
        {"name": "site", "label": "Site address", "kind": "url", "required": False},
    ],
    "guide": {
        "steps": ["Open Developers, then API keys.", "Create a restricted key with read access only."],
        "deep_link": "https://dashboard.acme.test/apikeys/create",
    },
    "required_read_permissions": ["Products: read", "Subscriptions: read"],
    "read_probe": "GET /items",
    "write_probe": "POST /v1/products",
    "cards": ["revenue"],
    "reread": "1h",
    "recheck": "1d",
    "expiry": "default:90d",
}


def manifest(connect: object = None, **changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "acme",
        "type": "connector",
        "version": "0.1.0",
        "sdk": ">=1.5,<2",
        "permissions": ["read"],
        "egress": ["api.acme.test"],
        "endpoints": ["GET /items"],
        "credentials": [{"name": "api_key", "scope_hint": "read-only", "verify": True}],
        "data_class": "internal",
        "interface": {"display_name": "Acme", "category": "Ops", "description": "Reads items."},
        "connect": connect,
    }
    base.update(changes)
    return {key: value for key, value in base.items() if value is not None}


def connect(**changes: object) -> dict[str, object]:
    block = copy.deepcopy(CONNECT)
    block.update(changes)
    return {key: value for key, value in block.items() if value is not None}


def folder(root: Path, fields: dict[str, object]) -> Path:
    path = root / "acme"
    path.mkdir()
    (path / "plugin.yaml").write_text(yaml.safe_dump(fields), encoding="utf-8")
    return path


def refused(root: Path, fields: dict[str, object]) -> ItemError:
    with pytest.raises(ItemError) as caught:
        read_connector(folder(root, fields))
    return caught.value


# --- reading it -----------------------------------------------------------------------------------


def test_a_manifest_without_a_connect_block_loads_as_before(tmp_path: Path) -> None:
    path = folder(tmp_path, manifest())
    assert read_connector(path).key_slots == ("api_key",)
    assert read_connect(path) is None


def test_every_connector_we_ship_still_loads() -> None:
    registry = load_registry(PLUGINS)
    assert registry.problems == ()
    assert {c.id for c in registry.connectors} >= {"paddle", "github", "healthchecks", "supabase"}


def test_the_block_is_read_with_durations_and_expiry_understood(tmp_path: Path) -> None:
    spec = read_connect(folder(tmp_path, manifest(connect())))
    assert spec is not None
    assert (spec.display_name, spec.applies_to, spec.cards) == ("Acme Billing", "any", ("revenue",))
    assert (spec.reread, spec.recheck) == (timedelta(hours=1), timedelta(days=1))
    assert spec.expiry is not None
    assert (spec.expiry.kind, spec.expiry.days, spec.expiry.header) == ("default", 90, None)
    assert [s.name for s in spec.settings] == ["account", "site"]
    assert spec.settings[1].required is False


def test_recheck_defaults_to_daily(tmp_path: Path) -> None:
    spec = read_connect(folder(tmp_path, manifest(connect(recheck=None))))
    assert spec is not None
    assert spec.recheck == timedelta(days=1)


@pytest.mark.parametrize(
    ("expiry", "kind", "header", "days"),
    [
        ("ask", "ask", None, None),
        (
            "header:github-authentication-token-expiration",
            "header",
            "github-authentication-token-expiration",
            None,
        ),
        ("default:30d", "default", None, 30),
    ],
)
def test_the_three_ways_to_know_when_a_key_ends(
    tmp_path: Path, expiry: str, kind: str, header: str | None, days: int | None
) -> None:
    spec = read_connect(folder(tmp_path, manifest(connect(expiry=expiry))))
    assert spec is not None
    assert spec.expiry is not None
    assert (spec.expiry.kind, spec.expiry.header, spec.expiry.days) == (kind, header, days)


def test_it_may_name_the_projects_it_suits(tmp_path: Path) -> None:
    spec = read_connect(folder(tmp_path, manifest(connect(applies_to=["eva", "zaaheen"]))))
    assert spec is not None
    assert spec.applies_to == ("eva", "zaaheen")


def test_5m_is_fine_and_reads_as_five_minutes(tmp_path: Path) -> None:
    spec = read_connect(folder(tmp_path, manifest(connect(reread="5m"))))
    assert spec is not None
    assert spec.reread == timedelta(minutes=5)


# --- the key's shape and the settings ------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "fits"),
    [
        ("rk_live_" + "a" * 24, True),
        ("rk_test_" + "B1" * 12, True),
        ("sk_live_" + "a" * 24, False),  # a secret key can write: only restricted keys
        ("rk_live_short", False),
        (" rk_live_" + "a" * 24, False),
        ("rk_live_" + "a" * 24 + "\n", False),
        ("rk_live_" + "a" * 600, False),
    ],
)
def test_a_pasted_key_is_checked_against_its_format(tmp_path: Path, key: str, fits: bool) -> None:
    spec = read_connect(folder(tmp_path, manifest(connect())))
    assert spec is not None
    assert spec.key_matches(key) is fits


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("account", "acme-co", None),
        ("account", "Acme Co", "Account name is not in the expected form"),
        ("site", "https://acme.test", None),
        ("site", "http://acme.test", "Site address must be an https:// address"),
        (
            "site",
            "https://acme.test/\x00",
            "Site address is too long or holds characters that cannot be typed",
        ),
        ("nope", "x", "there is no setting called 'nope'"),
    ],
)
def test_a_setting_value_is_checked_in_plain_english(
    tmp_path: Path, name: str, value: str, problem: str | None
) -> None:
    spec = read_connect(folder(tmp_path, manifest(connect())))
    assert spec is not None
    assert spec.setting_problem(name, value) == problem


# --- what refuses it ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"surprise": 1},  # strict: unknown fields refuse the manifest
        {"display_name": ""},
        {"applies_to": []},
        {"applies_to": "some"},
        {"applies_to": ["Eva"]},
        {"applies_to": ["eva", "eva"]},
        {"key_format": "rk_live_[a-z]+"},  # not anchored
        {"key_format": "^rk_live_[a-z]+"},
        {"key_format": r"^rk_live_[a-z]+\$"},  # an escaped $ is not an anchor
        {"key_format": "^rk_(live$"},  # does not compile
        {"key_format": "^(a+)+$"},  # a repeat inside a repeat can take very long
        {"key_format": "^" + "a" * 200 + "$"},  # too long
        {"key_label": None},
        {"settings": [{"name": "api_token", "label": "Token"}]},  # a secret is not a setting
        {"settings": [{"name": "account", "label": "A"}, {"name": "account", "label": "B"}]},
        {"settings": [{"name": "account", "label": "A", "kind": "number"}]},
        {"settings": [{"name": "account", "label": "A", "pattern": "[a-z]+"}]},
        {"settings": [{"name": "Account", "label": "A"}]},
        {"guide": {"steps": ["Do it."], "deep_link": "http://dashboard.acme.test/keys"}},
        {"guide": {"steps": ["Do it."], "deep_link": "javascript:alert(1)"}},
        {"guide": {"steps": [], "deep_link": "https://dashboard.acme.test/keys"}},
        {"guide": {"steps": ["Do it."]}},
        {"required_read_permissions": []},
        {"read_probe": "GET /other"},  # must be one of the manifest's endpoints
        {"read_probe": "POST /items"},
        {"write_probe": "GET /v1/products"},
        {"write_probe": "POST /v1/products/{id}"},  # no id in the path
        {"write_probe": "POST /v1/products?name=x"},
        {"write_probe": "POST /v1/../admin"},
        {"cards": []},
        {"cards": ["revenue", "revenue"]},
        {"cards": ["Revenue"]},
        {"reread": "30s"},
        {"reread": "0m"},
        {"reread": "2d"},  # slower than daily
        {"reread": 60},
        {"reread": "1 hour"},
        {"recheck": "30m"},
        {"recheck": "8d"},
        {"expiry": "never"},
        {"expiry": "header:"},
        {"expiry": "default:90"},
        {"expiry": "default:0d"},
        {"expiry": "ask:me"},
        {"expiry": None},
    ],
)
def test_a_bad_connect_block_refuses_the_manifest(tmp_path: Path, change: dict[str, object]) -> None:
    assert refused(tmp_path, manifest(connect(**change))).code == "registry.bad_manifest"


def test_only_a_read_only_connector_can_be_connected(tmp_path: Path) -> None:
    fields = manifest(connect(), permissions=["read", "draft"], endpoints=["GET /items", "POST /drafts"])
    assert "read-only" in refused(tmp_path, fields).message


def test_a_connectable_connector_needs_a_key_slot(tmp_path: Path) -> None:
    assert "key slot" in refused(tmp_path, manifest(connect(), credentials=[])).message


def test_a_key_itself_in_the_block_is_refused_as_a_secret(tmp_path: Path) -> None:
    fields = manifest(connect(key_label="rk_live_" + "a" * 24))
    assert refused(tmp_path, fields).code == "registry.secret_in_manifest"


def test_the_reason_names_where_the_problem_is(tmp_path: Path) -> None:
    error = refused(tmp_path, manifest(connect(cards=[])))
    assert "connect.cards" in error.message


def test_a_link_with_a_login_in_it_is_refused(tmp_path: Path) -> None:
    guide = {"steps": ["Do it."], "deep_link": "https://someone@dashboard.acme.test/"}
    assert refused(tmp_path, manifest(connect(guide=guide))).code in {
        "registry.bad_manifest",
        "registry.secret_in_manifest",
    }


def test_a_github_style_block_with_token_words_in_its_guide_is_fine(tmp_path: Path) -> None:
    repo = {"name": "repo", "label": "Repository (owner/name)", "pattern": r"^[\w.-]{1,39}/[\w.-]{1,100}$"}
    block = connect(
        display_name="GitHub",
        key_format=r"^github_pat_[A-Za-z0-9_]{82}$",
        key_label="Fine-grained personal access token",
        settings=[repo],
        guide={
            "steps": [
                "Open Settings, then Developer settings, then Personal access tokens, then Fine-grained.",
                "Give it read-only access to Actions, Contents, Issues, Metadata and Pull requests.",
            ],
            "deep_link": "https://github.com/settings/personal-access-tokens/new",
        },
        required_read_permissions=["Actions: read", "Contents: read", "Metadata: read"],
        write_probe="POST /user/repos",
        cards=["code"],
        expiry="header:github-authentication-token-expiration",
    )
    spec = read_connect(folder(tmp_path, manifest(block)))
    assert spec is not None
    assert spec.key_matches("github_pat_" + "a" * 82)
    assert not spec.key_matches("ghp_" + "a" * 36)


# --- settings in a probe's route ---------------------------------------------------------------------

REPO = {"name": "repo", "label": "Repository", "pattern": r"^[a-z0-9-]{1,39}/[a-z0-9_.-]{1,100}$"}


def test_a_route_may_name_a_required_setting_with_a_pattern(tmp_path: Path) -> None:
    block = connect(settings=[REPO], write_probe="POST /repos/{repo}/git/blobs")
    spec = read_connect(folder(tmp_path, manifest(block)))
    assert spec is not None
    assert spec.probe_routes({"repo": "acme-labs/widget"}) == (
        "GET /items",
        "POST /repos/acme-labs/widget/git/blobs",
    )


@pytest.mark.parametrize("value", ["Acme/Widget", "acme", "acme/widget/x", "acme/..", "../x", "acme/wid get"])
def test_a_value_that_does_not_fit_its_pattern_is_never_placed(tmp_path: Path, value: str) -> None:
    block = connect(settings=[REPO], write_probe="POST /repos/{repo}/git/blobs")
    spec = read_connect(folder(tmp_path, manifest(block)))
    assert spec is not None
    with pytest.raises(ValueError, match="'repo'"):
        spec.probe_routes({"repo": value})


def test_a_read_route_with_a_setting_must_still_be_a_manifest_endpoint(tmp_path: Path) -> None:
    ref = {"name": "ref", "label": "Project ref", "pattern": r"^[a-z0-9]{8,40}$"}
    block = connect(settings=[ref], read_probe="GET /v1/projects/{ref}")
    spec = read_connect(folder(tmp_path, manifest(block, endpoints=["GET /v1/projects/{ref}"])))
    assert spec is not None
    assert spec.probe_routes({"ref": "abcdefghijklmnopqrst"})[0] == "GET /v1/projects/abcdefghijklmnopqrst"
    other = tmp_path / "other"
    other.mkdir()
    assert refused(other, manifest(block)).code == "registry.bad_manifest"  # not among the endpoints


@pytest.mark.parametrize(
    "settings",
    [
        [],  # names no setting
        [{"name": "repo", "label": "Repository"}],  # no pattern
        [{**REPO, "required": False}],  # may be left out
        [{**REPO, "kind": "list"}],  # a list cannot sit in a path
    ],
)
def test_a_placeholder_must_be_a_required_text_setting_with_a_pattern(
    tmp_path: Path, settings: list[dict[str, object]]
) -> None:
    block = connect(settings=settings, write_probe="POST /repos/{repo}/git/blobs")
    assert "placeholder" in refused(tmp_path, manifest(block)).message


# --- a vendor that allows no write probe -------------------------------------------------------------


def test_write_probe_unavailable_needs_its_reason(tmp_path: Path) -> None:
    reason = "Paddle checks a request's content before its permissions"
    spec = read_connect(
        folder(tmp_path, manifest(connect(write_probe="unavailable", unverified_reason=reason)))
    )
    assert spec is not None
    assert not spec.write_provable
    assert spec.unverified_reason == reason
    assert spec.probe_routes({}) == ("GET /items",)  # the read route only


@pytest.mark.parametrize(
    "change",
    [
        {"write_probe": "unavailable"},  # no reason
        {"unverified_reason": "no write probe"},  # a reason for a write probe that exists
        {"write_probe": "unavailable later"},
        {"write_probe": "unavailable", "unverified_reason": ""},
    ],
)
def test_an_unverified_write_is_declared_exactly(tmp_path: Path, change: dict[str, object]) -> None:
    assert refused(tmp_path, manifest(connect(**change))).code == "registry.bad_manifest"


def test_a_write_probe_that_exists_is_provable(tmp_path: Path) -> None:
    spec = read_connect(folder(tmp_path, manifest(connect())))
    assert spec is not None
    assert spec.write_provable
    assert spec.probe_routes({}) == ("GET /items", "POST /v1/products")
    assert not spec.keyless
    assert spec.expiry_kind == "default"


# --- several write probes (keys with a permission per resource) -------------------------------------------


def test_one_write_probe_is_still_one_route() -> None:
    spec = read_connect(PLUGINS / "connectors" / "healthchecks")
    assert spec is not None
    assert spec.write_routes == ("POST /api/v3/checks/",)
    assert (spec.write_probes, spec.attest, spec.needs_attestation) == ((), None, False)


def test_several_write_probes_are_every_route_after_the_read(tmp_path: Path) -> None:
    block = connect(write_probe=None, write_probes=["POST /v1/products", "POST /v1/customers"])
    spec = read_connect(folder(tmp_path, manifest(block)))
    assert spec is not None
    assert spec.write_provable
    assert spec.write_routes == ("POST /v1/products", "POST /v1/customers")
    assert spec.probe_routes({}) == ("GET /items", "POST /v1/products", "POST /v1/customers")


@pytest.mark.parametrize(
    "change",
    [
        {"write_probes": ["POST /v1/customers"]},  # both forms at once
        {"write_probe": None, "write_probes": ["POST /v1/a", "POST /v1/a"]},  # the same route twice
        {"write_probe": None, "write_probes": ["GET /v1/a"]},  # a write probe is a POST
        {"write_probe": None, "write_probes": ["POST /v1/a/../b"]},
        {"write_probe": None, "write_probes": [f"POST /v1/r{n}" for n in range(17)]},  # too many
        {"write_probe": None, "write_probes": []},  # none at all
    ],
)
def test_write_probes_are_declared_exactly(tmp_path: Path, change: dict[str, object]) -> None:
    block = connect(**{k: v for k, v in change.items() if v is not None})
    if change.get("write_probe", "keep") is None:
        block.pop("write_probe", None)
    assert refused(tmp_path, manifest(block)).code == "registry.bad_manifest"


def test_probes_plus_the_owners_word(tmp_path: Path) -> None:
    spec = read_connect(folder(tmp_path, manifest(connect(attest="required"))))
    assert spec is not None
    assert (spec.write_provable, spec.needs_attestation) == (True, True)


@pytest.mark.parametrize(
    "change",
    [
        {"attest": "maybe"},
        {"attest": "required", "write_probe": "unavailable", "unverified_reason": "no probe"},  # no probes
    ],
)
def test_attest_is_declared_exactly(tmp_path: Path, change: dict[str, object]) -> None:
    assert refused(tmp_path, manifest(connect(**change))).code == "registry.bad_manifest"


def test_a_connector_with_no_key_has_no_write_probes(tmp_path: Path) -> None:
    block = keyless(write_probes=["POST /v1/a"])
    assert refused(tmp_path, manifest(block, credentials=[])).code == "registry.bad_manifest"


# --- kinds of key refused in their own words -------------------------------------------------------------


def test_a_kind_of_key_can_be_refused_with_its_own_words(tmp_path: Path) -> None:
    says = "this is a full-power key: make a read-only one"
    block = connect(key_refusals=[{"pattern": r"^sk_[A-Za-z0-9_]{1,250}$", "says": says}])
    spec = read_connect(folder(tmp_path, manifest(block)))
    assert spec is not None
    assert spec.key_refused("sk_" + "x" * 20) == says
    assert spec.key_refused("rk_" + "live_" + "x" * 20) is None


@pytest.mark.parametrize(
    "refusal",
    [
        {"pattern": "sk_", "says": "unanchored"},
        {"pattern": r"^sk_.*$", "says": ""},
        {"pattern": r"^sk_.*$", "says": "x", "extra": True},
    ],
)
def test_a_key_refusal_is_strict(tmp_path: Path, refusal: dict[str, object]) -> None:
    assert refused(tmp_path, manifest(connect(key_refusals=[refusal]))).code == "registry.bad_manifest"


# --- a connector with no key (key_format: none) -----------------------------------------------------------

ADDRESSES = {
    "name": "addresses",
    "label": "Addresses to watch",
    "kind": "list",
    "public": True,
    "pattern": r"^https://[a-z0-9.-]+(/[A-Za-z0-9._~/-]*)?$",
}


def keyless(**changes: object) -> dict[str, object]:
    block: dict[str, object] = {
        "display_name": "Watch",
        "applies_to": "any",
        "key_format": "none",
        "settings": [ADDRESSES],
        "guide": {"steps": ["Type the addresses to watch."]},
        "cards": ["uptime"],
        "reread": "5m",
    }
    block.update(changes)
    return {key: value for key, value in block.items() if value is not None}


def test_a_connector_with_no_key_needs_only_settings(tmp_path: Path) -> None:
    spec = read_connect(folder(tmp_path, manifest(keyless(), credentials=[])))
    assert spec is not None
    assert spec.keyless
    assert (spec.key_label, spec.expiry, spec.expiry_kind, spec.guide.deep_link) == (None, None, "none", None)
    assert spec.probe_routes({}) == ()
    assert not spec.write_provable
    assert not spec.key_matches("anything-at-all")
    assert spec.setting_problem("addresses", "https://shop.example.com") is None
    assert spec.setting_problem("addresses", "http://shop.example.com") is not None


@pytest.mark.parametrize(
    "change",
    [
        {"key_label": "A key"},
        {"read_probe": "GET /items"},
        {"write_probe": "POST /v1/products"},
        {"required_read_permissions": ["Items: read"]},
        {"expiry": "default:90d"},
        {"key_refusals": [{"pattern": r"^sk_.*$", "says": "no"}]},
        {"settings": []},  # nothing to read
        {"settings": [{**ADDRESSES, "required": False}]},  # no required setting
        {"settings": [{"name": "site", "label": "Site", "kind": "string", "public": True}]},  # public text
    ],
)
def test_a_connector_with_no_key_may_not_pretend_to_have_one(
    tmp_path: Path, change: dict[str, object]
) -> None:
    assert refused(tmp_path, manifest(keyless(**change), credentials=[])).code == "registry.bad_manifest"


def test_a_connector_with_no_key_lists_no_credentials(tmp_path: Path) -> None:
    assert "credentials" in refused(tmp_path, manifest(keyless())).message


@pytest.mark.parametrize(
    "missing", ["key_label", "read_probe", "write_probe", "required_read_permissions", "expiry"]
)
def test_a_connector_with_a_key_still_needs_every_key_field(tmp_path: Path, missing: str) -> None:
    block = connect()
    block.pop(missing)
    assert missing in refused(tmp_path, manifest(block)).message


def test_a_connector_with_a_key_still_needs_a_deep_link(tmp_path: Path) -> None:
    block = connect(guide={"steps": ["Make a key."]})
    assert "deep_link" in refused(tmp_path, manifest(block)).message


def test_the_uptime_and_stripe_connectors_we_ship_can_be_connected() -> None:
    uptime = read_connect(PLUGINS / "connectors" / "uptime")
    stripe = read_connect(PLUGINS / "connectors" / "stripe")
    assert uptime is not None
    assert uptime.keyless
    assert [(s.name, s.kind, s.required, s.public) for s in uptime.settings] == [
        ("addresses", "list", True, True),
        ("api_addresses", "list", False, True),
    ]
    assert stripe is not None
    assert not stripe.keyless
    assert stripe.key_refused("sk_" + "live_" + "x" * 24) is not None


# --- a sign-in connector (key_format: oauth, ADR-045) ------------------------------------------------

READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
OAUTH_CREDENTIALS = [
    {"name": "oauth_reader", "scope_hint": "refresh token", "verify": True},
    {"name": "oauth_client_secret", "scope_hint": "client secret", "verify": True},
]


def signin(**changes: object) -> dict[str, object]:
    block: dict[str, object] = {
        "display_name": "Mail",
        "applies_to": "any",
        "key_format": "oauth",
        "oauth": {"provider": "google", "reader_scopes": [READ_SCOPE]},
        "guide": {"steps": ["Make an OAuth app."], "deep_link": "https://console.example.com/credentials"},
        "cards": ["email"],
        "reread": "5m",
    }
    block.update(changes)
    return {key: value for key, value in block.items() if value is not None}


def mail_manifest(block: dict[str, object], **changes: object) -> dict[str, object]:
    fields = {
        "egress": ["gmail.googleapis.com"],
        "credentials": OAUTH_CREDENTIALS,
        "endpoints": ["GET /gmail/v1/users/me/profile"],
        "data_class": "customer-pii",
        **changes,
    }
    return manifest(block, **fields)


def test_a_sign_in_connector_proves_itself_by_its_scopes(tmp_path: Path) -> None:
    spec = read_connect(folder(tmp_path, mail_manifest(signin())))
    assert spec is not None
    assert spec.uses_oauth
    assert spec.oauth is not None
    assert spec.oauth.scopes == {READ_SCOPE}
    assert not spec.needs_attestation
    assert not spec.key_matches("oauth")
    assert spec.expiry_kind == "none"


@pytest.mark.parametrize(
    "change",
    [
        {"oauth": None},  # key_format: oauth needs its block
        {"key_format": r"^rk_[a-z]{8,40}$"},  # a block without key_format: oauth
        {"key_label": "A key"},
        {"read_probe": "GET /items"},
        {"write_probe": "POST /v1/products"},
        {"expiry": "default:90d"},
        {"settings": [{"name": "label", "label": "Label"}]},
        {"guide": {"steps": ["Make an app."]}},  # no deep link
        {"oauth": {"provider": "google", "reader_scopes": ["https://mail.google.com/"]}},
        {
            "oauth": {
                "provider": "google",
                "reader_scopes": [READ_SCOPE, "https://www.googleapis.com/auth/gmail.send"],
            }
        },
        {"oauth": {"provider": "google", "reader_scopes": [READ_SCOPE, READ_SCOPE]}},
        {"oauth": {"provider": "microsoft", "reader_scopes": ["Mail.Read"]}},
    ],
)
def test_a_sign_in_connector_is_declared_exactly(tmp_path: Path, change: dict[str, object]) -> None:
    assert refused(tmp_path, mail_manifest(signin(**change))).code == "registry.bad_manifest"


def test_a_sign_in_connector_names_exactly_its_two_vault_slots(tmp_path: Path) -> None:
    error = refused(tmp_path, mail_manifest(signin(), credentials=OAUTH_CREDENTIALS[:1]))
    assert "oauth_reader" in error.message


def test_a_sign_in_connector_reads_only_from_its_providers_host(tmp_path: Path) -> None:
    error = refused(tmp_path, mail_manifest(signin(), egress=["gmail.googleapis.com", "evil.example.com"]))
    assert "egress" in error.message


def test_the_gmail_connector_we_ship_asks_for_read_only_and_nothing_else() -> None:
    gmail = read_connect(PLUGINS / "connectors" / "gmail")
    assert gmail is not None
    assert gmail.oauth is not None
    assert gmail.oauth.provider == "google"
    assert gmail.oauth.scopes == {READ_SCOPE}
    assert read_connector(PLUGINS / "connectors" / "gmail").hosts == ("gmail.googleapis.com",)


# --- an Outlook sign-in connector (provider microsoft, ADR-045 E2) ----------------------------------------

GRAPH_READ = [
    "https://graph.microsoft.com/Mail.Read",
    "https://graph.microsoft.com/User.Read",
    "offline_access",
]


def outlook_manifest(scopes: list[str], **changes: object) -> dict[str, object]:
    block = signin(oauth={"provider": "microsoft", "reader_scopes": scopes})
    return mail_manifest(
        block, **{"egress": ["graph.microsoft.com"], "endpoints": ["GET /v1.0/me"], **changes}
    )


def test_a_microsoft_reader_asks_for_graphs_read_scopes(tmp_path: Path) -> None:
    spec = read_connect(folder(tmp_path, outlook_manifest(GRAPH_READ)))
    assert spec is not None
    assert spec.oauth is not None
    assert spec.oauth.provider == "microsoft"
    assert spec.oauth.scopes == set(GRAPH_READ)


@pytest.mark.parametrize(
    "scopes",
    [
        [*GRAPH_READ, "https://graph.microsoft.com/Mail.ReadWrite"],
        [*GRAPH_READ, "https://graph.microsoft.com/Mail.Send"],
        [*GRAPH_READ, "https://graph.microsoft.com/Mail.Read.Shared"],
        ["https://graph.microsoft.com/.default"],
        ["Mail.Read"],  # a short name is not how a manifest writes it
    ],
)
def test_a_microsoft_reader_may_not_ask_for_more(tmp_path: Path, scopes: list[str]) -> None:
    assert refused(tmp_path, outlook_manifest(scopes)).code == "registry.bad_manifest"


def test_a_microsoft_reader_reads_only_from_graph(tmp_path: Path) -> None:
    error = refused(
        tmp_path, outlook_manifest(GRAPH_READ, egress=["graph.microsoft.com", "evil.example.com"])
    )
    assert error.code == "registry.bad_manifest"
    assert error.message.endswith("a microsoft reader's egress is ['graph.microsoft.com']")


def test_the_outlook_connector_we_ship_asks_for_read_only_and_nothing_else() -> None:
    outlook = read_connect(PLUGINS / "connectors" / "outlook")
    assert outlook is not None
    assert outlook.oauth is not None
    assert outlook.oauth.provider == "microsoft"
    assert outlook.oauth.scopes == set(GRAPH_READ)
    assert read_connector(PLUGINS / "connectors" / "outlook").hosts == ("graph.microsoft.com",)
