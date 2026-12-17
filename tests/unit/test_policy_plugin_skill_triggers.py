"""An approved plugin skill's trigger phrases come from its reviewed SKILL.md text (F20 slice 4b)."""

from __future__ import annotations

from agentzaaheen.core.policy.custom_plugins import _triggers

PRINT = "0" * 64
HEADER = "---\nname: tidy\ndescription: Tidy the notes.\nmetadata:\n  triggers: {}\n---\nSort them.\n"


def test_the_reviewed_text_gives_the_triggers() -> None:
    assert _triggers(HEADER.format("tidy up, clean notes"), "skills/tidy", PRINT) == (
        "tidy up",
        "clean notes",
    )


def test_triggers_the_rules_refuse_mean_none_not_an_unusable_skill() -> None:
    assert _triggers(HEADER.format("Tidy Up"), "skills/tidy", PRINT) == ()
