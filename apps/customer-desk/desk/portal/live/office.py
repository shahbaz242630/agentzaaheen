"""The folder with the business's own files: its documents, and the price list for the website check."""

from __future__ import annotations

from datetime import datetime

from desk import files
from desk.portal import state
from desk.portal.live.team import made_id
from desk.scout import sample_documents
from desk.store import Tx

FOLDER = "live:folder"


def folder_id(desk_id: str) -> str:
    """The id of the desk's one folder."""
    return made_id(desk_id, "folder")


def folder_on(tx: Tx, desk_id: str) -> bool:
    """Whether the agents may read the folder. Bringing a file opens it again."""
    return bool(state.read(tx, desk_id, FOLDER) != "off" or files.all_of(tx, desk_id))


def add_list(tx: Tx, desk_id: str, now: datetime) -> bool:
    """The sample price list, when there is room beside the files the visitor brought."""
    if len(files.all_of(tx, desk_id)) >= files.MAX_FILES:
        return False
    files.add_sample(tx, desk_id, now)
    return True


def fill_folder(tx: Tx, desk_id: str, now: datetime) -> None:
    """Put the sample price list in the folder, once: the owner's files are there from the start."""
    if state.read(tx, desk_id, FOLDER) is None:
        there = any(row["source"] == "sample" for row in files.all_of(tx, desk_id))
        if there or not add_list(tx, desk_id, now):
            state.keep(tx, desk_id, FOLDER, "on")
            return
        tx.run(  # it was there from the start: not a step of the owner
            "UPDATE history SET by = 'code', text = ? WHERE desk_id = ? AND id = "
            "(SELECT MAX(id) FROM history WHERE desk_id = ?)",
            "The price list is in the folder.", desk_id, desk_id,
        )  # fmt: skip
        state.keep(tx, desk_id, FOLDER, "on")


def documents(tx: Tx, desk_id: str) -> dict[str, str]:
    """Every file in the folder by name: the business's own documents, then the files."""
    return dict([*sample_documents(tx, desk_id), *files.texts(tx, desk_id)])
