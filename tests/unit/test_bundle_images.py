"""The self-host bundle's ready-made images (ADR-044 slice 2): release workflow, compose file, image check.

The workflow and compose rules are read from the files themselves, so a later edit that drops a pin,
widens a permission or publishes the model service fails here before CI runs it. The image check in
deploy/common.sh is run in bash with a pretend ``docker`` and ``cosign``: nothing is downloaded.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tools import bundle_tunnel

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
WORKFLOWS = ROOT / ".github" / "workflows"
PINNED_ACTION = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
PINNED_IMAGE = re.compile(r"^[\w./:-]+@sha256:[0-9a-f]{64}$")

# Made up here: an owner, a repository and two digests that belong to nobody.
REPO = "ghcr.io/example-owner/agentzaaheen"
DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


def load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def steps(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for job in workflow["jobs"].values() for step in job["steps"]]


def triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    # YAML 1.1 reads the key "on" as True.
    found = workflow.get("on", workflow.get(True))
    assert isinstance(found, dict)
    return found


IMAGES = load(WORKFLOWS / "images.yml")
COMPOSE = load(DEPLOY / "compose.yaml")


# ---- every workflow ----------------------------------------------------------------------------


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_every_action_is_pinned_by_full_commit_and_never_keeps_the_token(path: Path) -> None:
    workflow = load(path)
    assert "pull_request_target" not in triggers(workflow)
    for step in steps(workflow):
        uses = step.get("uses")
        if uses is None:
            continue
        assert PINNED_ACTION.match(uses), f"{path.name}: {uses} is not pinned by a full commit"
        if uses.startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_no_expression_is_pasted_into_a_shell_command(path: Path) -> None:
    for step in steps(load(path)):
        assert "${{" not in step.get("run", ""), (
            f"{path.name}: {step.get('name')} pastes an expression into run"
        )


# ---- the release workflow ------------------------------------------------------------------------


def test_the_workflow_has_no_powers_unless_a_job_asks() -> None:
    assert IMAGES["permissions"] == {}
    assert IMAGES["jobs"]["build"]["permissions"] == {"contents": "read"}


def test_only_a_release_tag_publishes_and_signs() -> None:
    on = triggers(IMAGES)
    assert set(on) == {"push", "pull_request"}
    assert on["push"] == {"tags": ["v[0-9]+.[0-9]+.[0-9]+"]}
    publish = IMAGES["jobs"]["publish"]
    assert publish["if"] == "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"
    assert publish["permissions"] == {"contents": "read", "packages": "write", "id-token": "write"}
    build = IMAGES["jobs"]["build"]
    assert build["if"] == "github.event_name == 'pull_request'"
    pushes = [
        s["with"].get("push") for s in build["steps"] if s.get("uses", "").startswith("docker/build-push")
    ]
    assert pushes == [False]


def test_a_pull_request_that_changes_the_bundle_builds_the_image() -> None:
    assert "deploy/**" in triggers(IMAGES)["pull_request"]["paths"]


def test_the_image_starts_before_it_is_pushed_then_is_signed_with_its_sbom() -> None:
    names = [s.get("name") or s["uses"].split("@")[0] for s in IMAGES["jobs"]["publish"]["steps"]]
    order = [
        "Smoke start (install.sh makes a throwaway secret; the page must answer 200)",
        "Build and push (linux/amd64 and linux/arm64)",
        "Sign the pushed digest (keyless)",
        "Software bill of materials (SPDX)",
        "Attach the SBOM as a signed attestation",
        "Check the signature and the SBOM the way install/update do",
    ]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)
    runs = {s.get("name"): s.get("run", "") for s in IMAGES["jobs"]["publish"]["steps"]}
    assert 'cosign sign --yes "${IMAGE}@${DIGEST}"' in runs["Sign the pushed digest (keyless)"]
    assert "--type spdxjson" in runs["Attach the SBOM as a signed attestation"]


def test_the_scripts_expect_the_signer_this_workflow_is() -> None:
    # The scripts check "<repo>/.github/workflows/images.yml@refs/tags/v...": renaming this file breaks them.
    assert r"\\.github/workflows/images\\.yml@refs/tags/v" in (DEPLOY / "common.sh").read_text(
        encoding="utf-8"
    )
    assert r"\.github/workflows/images\.yml@refs/tags/v" in (DEPLOY / "common.ps1").read_text(
        encoding="utf-8"
    )


def test_the_ci_smoke_start_runs_the_bundle_and_always_cleans_up() -> None:
    ci = load(WORKFLOWS / "ci.yml")
    bundle = {s.get("name"): s for s in ci["jobs"]["bundle"]["steps"]}
    smoke = bundle["Smoke start (install.sh makes a throwaway secret; the page must answer 200)"]
    assert "./deploy/install.sh" in smoke["run"]
    assert 'test "$status" = 200' in smoke["run"]
    cleanup = bundle["Remove the smoke start (containers, volumes, throwaway secret)"]
    assert cleanup["if"] == "always()"
    assert "down --volumes" in cleanup["run"]


# ---- the compose file ----------------------------------------------------------------------------


def test_every_service_image_is_pinned_except_the_apps_own_local_tag() -> None:
    services = COMPOSE["services"]
    assert services["app"]["image"] == "${COMPOSE_PROJECT_NAME:-agentzaaheen}-app:current"
    assert services["app"]["build"] == {"context": "..", "dockerfile": "deploy/Dockerfile"}
    for name in set(services) - {"app"}:
        assert PINNED_IMAGE.match(services[name]["image"]), f"{name} is not pinned by digest"


def test_the_model_service_is_off_by_default_private_and_locked_down() -> None:
    model = COMPOSE["services"]["model"]
    assert model["profiles"] == ["local-model"]
    assert "ports" not in model  # only the app reaches it, on the bundle's own network
    assert model["read_only"] is True
    assert model["cap_drop"] == ["ALL"]
    assert model["security_opt"] == ["no-new-privileges:true"]
    assert model["user"] == "10001:10001"
    assert model["volumes"] == ["./models:/models:ro"]
    for name, service in COMPOSE["services"].items():
        if name not in {"model", "tunnel"}:
            assert "profiles" not in service, f"{name} must start without a profile"


def test_the_model_keeps_a_slot_for_the_chat_apart_from_triage() -> None:
    command = COMPOSE["services"]["model"]["command"]
    assert command[command.index("--parallel") + 1] == "2"  # one slot for the chat, one for the rest
    assert "--kv-unified" in command  # each slot may use the whole context
    assert "--no-cache-idle-slots" in command  # the chat's slot is kept while the other one works
    assert float(command[command.index("--slot-prompt-similarity") + 1]) < 0.1  # each goes to its own slot


def test_the_tunnel_is_off_by_default_locked_down_and_reads_its_token_from_memory_only() -> None:
    tunnel = COMPOSE["services"]["tunnel"]
    assert tunnel["profiles"] == ["tunnel"]
    assert tunnel["image"].startswith("cloudflare/cloudflared:")  # Cloudflare's own image, pinned (above)
    assert "ports" not in tunnel  # it only dials out
    assert tunnel["read_only"] is True
    assert tunnel["cap_drop"] == ["ALL"]
    assert tunnel["security_opt"] == ["no-new-privileges:true"]
    assert tunnel["user"] == "10001:10001"  # the app's user: only it may read the handed token
    assert "mem_limit" in tunnel
    assert "pids_limit" in tunnel
    # The token is never on the command line or in the environment: a file, in the in-memory volume.
    assert tunnel["command"] == ["tunnel", "--no-autoupdate", "run", "--token-file", "/run/tunnel/connector"]
    assert "environment" not in tunnel
    assert tunnel["volumes"] == ["tunnel-run:/run/tunnel:ro"]  # not the app data: no vault key here
    assert tunnel["depends_on"] == {"app": {"condition": "service_healthy"}}
    assert "tunnel-run:/run/tunnel" in " ".join(COMPOSE["services"]["app"]["volumes"])
    opts = COMPOSE["volumes"]["tunnel-run"]["driver_opts"]
    assert opts["type"] == "tmpfs"  # never on disk, never in a backup
    assert "uid=10001" in opts["o"]
    assert "mode=0700" in opts["o"]


def test_the_handed_token_file_is_the_one_the_app_writes() -> None:
    tunnel = COMPOSE["services"]["tunnel"]
    assert tunnel["command"][-1] == str(bundle_tunnel.RUN / bundle_tunnel.HANDED_NAME).replace("\\", "/")


# ---- the image check in deploy/common.sh ---------------------------------------------------------

BASH = os.environ.get("AGENTZAAHEEN_TEST_BASH") or (None if sys.platform == "win32" else shutil.which("bash"))
needs_bash = pytest.mark.skipif(BASH is None, reason="needs bash (set AGENTZAAHEEN_TEST_BASH on Windows)")

FAKE_DOCKER = """#!/bin/sh
echo "docker $*" >> "$CALLS"
case "$1 $2" in
"pull "*) exit "${PULL_EXIT:-0}" ;;
"image inspect") printf '%s\\n' "$REPO_DIGESTS" ;;
"image tag") exit 0 ;;
esac
"""
FAKE_COSIGN = """#!/bin/sh
echo "cosign $*" >> "$CALLS"
echo "pretend cosign says no" >&2
exit "${COSIGN_EXIT:-0}"
"""


def write_tool(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    """A copy of common.sh with a pretend docker (and cosign) first on PATH."""
    shutil.copy(DEPLOY / "common.sh", tmp_path / "common.sh")
    (tmp_path / "bin").mkdir()
    write_tool(tmp_path / "bin" / "docker", FAKE_DOCKER)
    write_tool(tmp_path / "bin" / "cosign", FAKE_COSIGN)
    (tmp_path / ".env").write_text("COMPOSE_PROJECT_NAME=agentzaaheen\n", encoding="utf-8", newline="\n")
    return tmp_path


def run_sh(
    bundle: Path, call: str, *args: str, env: dict[str, str] | None = None
) -> tuple[int, str, list[str]]:
    assert BASH is not None
    script = f'PATH="$PWD/bin:/usr/bin:/bin"; CALLS="$PWD/calls"; export CALLS; . ./common.sh; {call} "$@"'
    done = subprocess.run(  # noqa: S603  # a fixed bash, a fixed script; the args are made up here
        [BASH, "-c", script, "test", *args],
        cwd=bundle,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )
    calls_file = bundle / "calls"
    calls = calls_file.read_text(encoding="utf-8").splitlines() if calls_file.exists() else []
    return done.returncode, done.stdout + done.stderr, calls


@needs_bash
@pytest.mark.parametrize(
    ("ref", "repo"),
    [
        (f"{REPO}:1.2.3", REPO),
        (f"{REPO}@{DIGEST}", REPO),
        (f"{REPO}:1.2.3@{DIGEST}", REPO),
        ("localhost:5000/team/agentzaaheen:9", "localhost:5000/team/agentzaaheen"),
        ("localhost:5000/agentzaaheen", "localhost:5000/agentzaaheen"),
    ],
)
def test_the_repository_part_drops_the_tag_and_digest_only(bundle: Path, ref: str, repo: str) -> None:
    code, out, _ = run_sh(bundle, "image_repo", ref)
    assert (code, out) == (0, repo)


@needs_bash
def test_the_signer_is_the_release_workflow_of_the_repository_the_image_is_named_after(bundle: Path) -> None:
    code, out, _ = run_sh(bundle, "image_signer", "ghcr.io/example-owner/agent.zaaheen")
    assert code == 0
    assert out == (
        r"(?i)^https://github\.com/example-owner/agent\.zaaheen/\.github/workflows/images\.yml@refs/tags/v[0-9]"
    )


@needs_bash
@pytest.mark.parametrize("repo", ["registry.example/owner/agentzaaheen", "ghcr.io/owner/group/agentzaaheen"])
def test_no_signer_is_guessed_outside_ghcr_owner_name(bundle: Path, repo: str) -> None:
    assert run_sh(bundle, "image_signer", repo)[0] == 1


@needs_bash
def test_the_owner_may_name_the_signer(bundle: Path) -> None:
    with (bundle / ".env").open("a", encoding="utf-8", newline="\n") as env:
        env.write("AGENTZAAHEEN_IMAGE_SIGNER=^https://example\\.org/signer$\n")
    assert run_sh(bundle, "image_signer", "registry.example/owner/agentzaaheen")[:2] == (
        0,
        r"^https://example\.org/signer$",
    )


@needs_bash
def test_a_good_signature_is_checked_on_the_digest_then_tagged(bundle: Path) -> None:
    env = {"REPO_DIGESTS": f"other.example/x@{OTHER}\n{REPO}@{DIGEST}"}
    code, out, calls = run_sh(
        bundle, "use_release_image", f"{REPO}:1.2.3", "agentzaaheen-app:current", env=env
    )
    assert code == 0, out
    assert calls[0] == f"docker pull --quiet {REPO}:1.2.3"
    verify = next(c for c in calls if c.startswith("cosign verify"))
    assert verify.endswith(f"{REPO}@{DIGEST}")  # the digest, never the tag that could move
    assert "--certificate-oidc-issuer https://token.actions.githubusercontent.com" in verify
    assert calls[-1] == f"docker image tag {REPO}@{DIGEST} agentzaaheen-app:current"
    assert "the signature is good" in out
    assert "pinned by its digest" in out


@needs_bash
def test_a_digest_in_the_name_is_used_as_it_is(bundle: Path) -> None:
    code, _, calls = run_sh(bundle, "use_release_image", f"{REPO}@{DIGEST}", "t:current")
    assert code == 0
    assert not any(c.startswith("docker image inspect") for c in calls)
    assert calls[-1] == f"docker image tag {REPO}@{DIGEST} t:current"


@needs_bash
def test_a_bad_signature_stops_before_anything_is_tagged(bundle: Path) -> None:
    env = {"REPO_DIGESTS": f"{REPO}@{DIGEST}", "COSIGN_EXIT": "1"}
    code, out, calls = run_sh(bundle, "use_release_image", f"{REPO}:1.2.3", "t:current", env=env)
    assert code == 1
    assert not any(c.startswith("docker image tag") for c in calls)
    assert "did NOT check out" in out
    assert "pretend cosign says no" in out  # cosign's own words, for whoever supports the owner


@needs_bash
def test_a_failed_download_changes_nothing(bundle: Path) -> None:
    code, out, calls = run_sh(
        bundle, "use_release_image", f"{REPO}:1.2.3", "t:current", env={"PULL_EXIT": "1"}
    )
    assert code == 1
    assert calls == [f"docker pull --quiet {REPO}:1.2.3"]
    assert "could not download" in out


@needs_bash
def test_no_digest_from_docker_changes_nothing(bundle: Path) -> None:
    code, out, calls = run_sh(
        bundle, "use_release_image", f"{REPO}:1.2.3", "t:current", env={"REPO_DIGESTS": ""}
    )
    assert code == 1
    assert not any(c.startswith(("cosign", "docker image tag")) for c in calls)
    assert "cannot be pinned" in out


@needs_bash
def test_without_cosign_it_says_the_signature_was_not_checked(bundle: Path) -> None:
    (bundle / "bin" / "cosign").unlink()
    code, out, calls = run_sh(
        bundle, "use_release_image", f"{REPO}:1.2.3", "t:current", env={"REPO_DIGESTS": f"{REPO}@{DIGEST}"}
    )
    assert code == 0
    assert "signature was NOT checked" in out
    assert calls[-1] == f"docker image tag {REPO}@{DIGEST} t:current"


@needs_bash
def test_without_cosign_a_required_signature_refuses(bundle: Path) -> None:
    (bundle / "bin" / "cosign").unlink()
    with (bundle / ".env").open("a", encoding="utf-8", newline="\n") as env:
        env.write("AGENTZAAHEEN_REQUIRE_SIGNATURE=1\n")
    code, out, calls = run_sh(
        bundle, "use_release_image", f"{REPO}:1.2.3", "t:current", env={"REPO_DIGESTS": f"{REPO}@{DIGEST}"}
    )
    assert code == 1
    assert "cosign is not installed" in out
    assert not any(c.startswith("docker image tag") for c in calls)


@needs_bash
@pytest.mark.parametrize(("required", "code"), [("0", 0), ("1", 1)])
def test_an_image_with_no_known_signer_is_not_checked_unless_required(
    bundle: Path, required: str, code: int
) -> None:
    other = "registry.example/owner/agentzaaheen"
    with (bundle / ".env").open("a", encoding="utf-8", newline="\n") as env:
        env.write(f"AGENTZAAHEEN_REQUIRE_SIGNATURE={required}\n")
    got, out, calls = run_sh(
        bundle, "use_release_image", f"{other}:1", "t:current", env={"REPO_DIGESTS": f"{other}@{DIGEST}"}
    )
    assert got == code
    assert not any(c.startswith("cosign") for c in calls)
    assert any(c.startswith("docker image tag") for c in calls) is (code == 0)
    assert ("NOT checked" if code == 0 else "nobody is named") in out
