"""The demo stays apart: nobody's product code imports it, no customer's image holds it."""

from __future__ import annotations

import ast
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from agentzaaheen.core.sdk.email_triage import MailFacts, rule_verdict
from desk import rules, seed
from desk.actions import shop_today
from desk.config import Settings, load_settings
from desk.log import EVENTS
from desk.words import SHOP_ZONE, day_text
from tests.customer_desk.world import NOON
from tests.fixtures import customer_desk

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "customer-desk"


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {name.name.split(".")[0] for name in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
    return found


@pytest.mark.parametrize("folder", ["src", "tools"])
def test_the_platform_never_imports_the_demo(folder: str) -> None:
    files = list((ROOT / folder).rglob("*.py"))
    assert files
    assert [f for f in files if "desk" in imports(f)] == []


def test_the_demo_never_imports_tests_or_tools() -> None:
    for file in (APP / "desk").glob("*.py"):
        assert not imports(file) & {"tests", "tools"}, file


def test_no_file_of_the_demo_is_named_like_a_part_of_python() -> None:
    # A tool started as a file has its own folder first on the path, so such a file would stand in for
    # Python's own. "site" is loaded before any of that.
    names = {file.stem for file in (APP / "desk").glob("*.py")}
    assert names & set(sys.stdlib_module_names) == {"site"}


def test_the_customers_image_never_holds_the_demo() -> None:
    for name in ("Dockerfile", "Dockerfile.dockerignore"):
        text = (ROOT / "deploy" / name).read_text(encoding="utf-8")
        assert "customer-desk" not in text
        assert not re.search(r"^!apps/?\*?\s*$", text, re.MULTILINE)
    assert "COPY . " not in (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert (ROOT / "deploy" / "Dockerfile.dockerignore").read_text(encoding="utf-8").count("\n*\n") == 1


def test_the_demo_image_holds_only_what_it_needs() -> None:
    lines = (APP / "deploy" / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
    rules = [line for line in lines if line and not line.startswith("#")]
    assert rules[0] == "*"
    assert [r for r in rules if r.startswith("!")] == [
        "!pyproject.toml", "!uv.lock", "!.python-version", "!src/", "!apps/customer-desk/desk/",
        "!apps/customer-desk/ui/", "!apps/dashboard/package.json", "!apps/dashboard/package-lock.json",
        "!apps/dashboard/.npmrc", "!apps/dashboard/tsconfig.json", "!apps/dashboard/public/",
        "!apps/dashboard/src/",
    ]  # fmt: skip
    assert "apps/customer-desk/desk/evaluate.py" in rules
    dockerfile = (APP / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "USER 10002:10002" in dockerfile
    assert "npm ci --ignore-scripts" in dockerfile
    ours = re.findall(r"^FROM .*node:\S+", dockerfile, re.MULTILINE)
    assert len(ours) == 1
    assert ours[0] in (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")  # the same pinned node
    final = dockerfile[dockerfile.index(" AS app") :]
    assert re.findall(r"^COPY (?:--from=\w+ )?(\S+)", final, re.MULTILINE) == [
        "/app/.venv", "/app/src", "apps/customer-desk/desk/", "/ui/apps/customer-desk/web-dist",
    ]  # fmt: skip
    for line in dockerfile.splitlines():
        if line.startswith("FROM"):
            assert re.search(r"@sha256:[0-9a-f]{64} AS", line)


def test_the_containers_are_closed_down_and_no_port_is_published() -> None:
    compose = yaml.safe_load((APP / "deploy" / "compose.yaml").read_text(encoding="utf-8"))
    assert set(compose["services"]) == {"app", "tunnel"}
    for service in compose["services"].values():
        assert "ports" not in service
        assert service["read_only"] is True
        assert service["cap_drop"] == ["ALL"]
        assert service["security_opt"] == ["no-new-privileges:true"]
    assert compose["networks"]["inside"] == {"internal": True}
    assert "environment" not in compose["services"]["app"]
    # A read-only container takes its settings only from a file; Compose refuses text written in place.
    assert compose["configs"] == {"desk": {"file": "./desk.yaml"}}
    settings = load_settings(APP / "deploy" / "desk.yaml")
    assert settings.site == "https://desk.agentzaaheen.com"
    assert settings.behind_tunnel is True
    assert str(settings.key_file).replace("\\", "/") == "/run/secrets/desk_claude_key"
    limits = ("desk_usd", "day_usd", "month_usd", "desk_calls", "typed_emails")
    assert all(getattr(settings, name) == getattr(Settings(), name) for name in limits)


def test_the_shop_is_the_same_one_the_test_set_was_written_for() -> None:
    assert (seed.SHOP, rules.SHOP_ADDRESS) == (customer_desk.SHOP, customer_desk.SHOP_ADDRESS)
    assert f"{seed.SHOP_NAME} (demo)" == seed.SHOP
    assert rules.TRIAGE.languages == customer_desk.SHOP_LANGUAGES
    assert rules.TRIAGE.routine_categories == customer_desk.SHOP_ROUTINE
    policy = " ".join(seed.POLICY.values())

    def plain(text: str) -> set[str]:
        return set(re.findall(r"[a-z0-9:]+", text.lower()))

    for fact in customer_desk.SHOP_FACTS:
        assert plain(fact) <= plain(policy), fact


@pytest.mark.parametrize("days", range(7))
def test_on_every_weekday_the_sample_days_are_working_days(days: int) -> None:
    today = shop_today(NOON) + timedelta(days=days)
    orders = seed._orders(today)
    assert len(orders) == 8
    assert all(isinstance(o[6], date) and (o[6].weekday() != 6 or o[0] == "DR-1022") for o in orders)
    assert len(seed._emails(NOON + timedelta(days=days))) == 10


def test_every_log_line_has_its_sentences() -> None:
    said = set()
    for file in (APP / "desk").glob("*.py"):
        said |= set(re.findall(r'\bnote\(\s*"(\w+)"', file.read_text(encoding="utf-8")))
    assert said == set(EVENTS)


@pytest.mark.parametrize("hours", [0, 5, 13, 17, 23])
def test_the_urgent_enquiry_is_high_by_the_real_rules_and_its_days_fit(hours: int) -> None:
    now = NOON + timedelta(hours=hours)
    mail = seed._bulk_enquiry(now)
    came = (now - timedelta(hours=mail.hours)).astimezone(SHOP_ZONE)
    assert (came.hour, came.minute) == (2, 40)
    assert 0 <= mail.hours < 24
    closes = now.astimezone(SHOP_ZONE) + timedelta(hours=10)
    assert f"closes at {closes.hour:02}:00 on {day_text(closes.date())}" in mail.body
    verdict = rule_verdict(MailFacts(mail.sender, mail.subject, mail.body), rules.TRIAGE)
    assert verdict.rule_ids == ("high.urgent",)
