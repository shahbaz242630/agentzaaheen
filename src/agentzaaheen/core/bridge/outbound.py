"""The only shape that may leave the laptop about a folder in Local only: its status (ADR-SEC-012).

:class:`FolderStatus` holds fixed words and counts, nothing else: no file
name, folder name, path, text, search hit or error text can fit in it. The
caller still runs it through the leak check before it leaves (slice 1b).

The folder's setting is one of four (ADR-040); **Off**, **Local only** and
**Our server** (slice 3a) are built. *Cloud* is refused here, in code, not just
greyed out on the page. With Our server, short passages of matching files may
also leave, to our own server's model only (``core/api/folder_passages.py``).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.bridge.codes import BridgeCode, Refusal
from agentzaaheen.core.bridge.limits import MAX_FILES
from agentzaaheen.core.bridge.tools import WalkTally


class FolderSetting(StrEnum):
    """Where the thinking about a folder happens (ADR-040)."""

    OFF = "off"
    LOCAL_ONLY = "local_only"
    OUR_SERVER = "our_server"
    CLOUD = "cloud"


BUILT_SETTINGS = frozenset({FolderSetting.OFF, FolderSetting.LOCAL_ONLY, FolderSetting.OUR_SERVER})


def setting_refusal(setting: FolderSetting) -> Refusal | None:
    """``None`` if ``setting`` is built; otherwise why it cannot be chosen yet."""
    return None if setting in BUILT_SETTINGS else Refusal(BridgeCode.MODE_NOT_BUILT)


class FolderState(StrEnum):
    """How a folder is, in fixed words."""

    OFF = "off"
    READY = "ready"
    NOT_READY = "not_ready"
    WAITING_FOR_LAPTOP = "waiting_for_laptop"


_COUNT = Field(default=0, ge=0, le=MAX_FILES)


class FolderStatus(BaseModel):
    """A folder's status and counts: the only thing about a folder that may leave the laptop."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: FolderState
    setting: FolderSetting
    indexed: int = _COUNT
    blocked: int = _COUNT
    too_big: int = _COUNT
    binary: int = _COUNT
    online_only: int = _COUNT
    unreadable: int = _COUNT
    links_not_followed: int = _COUNT
    too_deep: int = _COUNT
    cut: bool = False

    @classmethod
    def from_tally(cls, setting: FolderSetting, tally: WalkTally) -> FolderStatus:
        """The status after a walk: ready when the setting is on, off otherwise."""
        state = FolderState.OFF if setting is FolderSetting.OFF else FolderState.READY
        return cls(
            state=state,
            setting=setting,
            indexed=tally.indexed,
            blocked=tally.blocked,
            too_big=tally.too_big,
            binary=tally.binary,
            online_only=tally.online_only,
            unreadable=tally.unreadable,
            links_not_followed=tally.links_not_followed,
            too_deep=tally.too_deep,
            cut=tally.cut,
        )
