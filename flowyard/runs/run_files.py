# SPDX-License-Identifier: AGPL-3.0-or-later
"""The files of a run's items given to another run: what a sub-workflow is sent and gives back (plan 20), and the data a
run to a step takes from the last one (plan 19). A file belongs to its run (its folder, its page's links, its upkeep), so
the other run gets one of its own (files.DiskFileStore.give)."""
from __future__ import annotations

import itertools
from collections.abc import Iterator
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Execution, RunFile


def ids_of(*given: Any) -> set[str]:
    """The ids of the files the items in `given` carry (lists of items, or {output: items}): the items' own `binary`
    only, never a field of that name in their data (audit of 24. 12.)."""
    found: set[str] = set()
    for one in given:
        for items in (one.values() if isinstance(one, dict) else [one]):
            for item in items if isinstance(items, list) else []:
                for ref in ((item.get("binary") if isinstance(item, dict) else None) or {}).values():
                    if isinstance(ref, dict) and isinstance(ref.get("id"), str):
                        found.add(ref["id"])
    return found


ASKED_AT_ONCE = 1000  # ids in one question: a database takes some ten thousand of them, a step's items may name more


def held(db: Session, ids: set[str], where: Any) -> Iterator[RunFile]:
    """The files `ids` of the runs `where` allows."""
    for asked in itertools.batched(sorted(ids), ASKED_AT_ONCE):
        yield from db.scalars(select(RunFile).join(Execution, Execution.id == RunFile.execution_id)
                              .where(RunFile.id.in_(asked), where))


def size_of(db: Session, execution_id: int) -> int:
    """The bytes of the run's files so far."""
    return int(db.scalar(select(func.coalesce(func.sum(RunFile.size), 0)).where(RunFile.execution_id == execution_id)) or 0)


def given(db: Session, files: Any, ids: set[str], *, into: int, where: Any, file_max: int,
          left: int) -> tuple[dict[str, dict[str, Any]], int]:
    """The files `ids`, of the runs `where` allows, given to the run `into`: {id: its new reference}, and their bytes.
    FileNotFoundError, FileTooLarge or RunFilesFull when one cannot come."""
    found: dict[str, dict[str, Any]] = {}
    size = 0
    for row in held(db, ids, where):
        ref = files.give(db, row, execution_id=into, max_bytes=file_max, run_left=left - size)
        size += ref.size
        found[row.id] = ref.to_json()
    if set(found) != ids:
        raise FileNotFoundError("a file to give")
    return found, size


def with_files(items: list[Any], new: dict[str, dict[str, Any]]) -> list[Any]:
    """`items` with the references of the files in `new` ({id: the new one}) swapped for them."""
    return [{**one, "binary": {name: new.get(ref.get("id"), ref) if isinstance(ref, dict) else ref
                               for name, ref in one["binary"].items()}}
            if isinstance(one, dict) and isinstance(one.get("binary"), dict) else one for one in items]
