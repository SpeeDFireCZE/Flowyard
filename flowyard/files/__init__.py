# SPDX-License-Identifier: AGPL-3.0-or-later
"""The files the items of runs carry (design of runs, B12).

An item holds only a reference to a file (FileRef: id, name, type, size, SHA-256); DiskFileStore keeps the
content under the data folder, as files/<run id>/<file id>. The id is random, never the file's name, which is
only data.

One deleted before its run (plan 90: runs/file_cleaning.py) leaves its row, which says when.

A file is written as a stream, in chunks, to a temporary file that becomes the file only once it
is whole and within its caps; a file is never changed afterwards. Its row (RunFile) goes with its
run in the database; sweep() then takes the folders of runs that are gone off the disk (after
the commit that deleted them, so a rolled-back delete never loses a file)."""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import itertools
import logging
import os
import re
import secrets
import shutil
import time
import unicodedata
from collections.abc import Container, Iterator
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Execution, RunFile
from ..models.runs import MAX_FILE_NAME

log = logging.getLogger("flowyard.runs")
CHUNK = 1024 * 1024
FALLBACK_NAME = "file"
FALLBACK_MIME = "application/octet-stream"
MIME = re.compile(r"[\x20-\x7e]{1,255}")  # a type with its parameters, as a header can carry it
YOUNG_SECONDS = 3600  # a folder younger than this is never swept
SWEPT_AT_ONCE = 1000  # runs asked for in one statement, which PostgreSQL takes 65 535 parameters of


class FileTooLarge(Exception):
    """The file is larger than one file may be (`limit` bytes)."""

    def __init__(self, limit: int) -> None:
        super().__init__(limit)
        self.limit = limit


class RunFilesFull(Exception):
    """The run's files together would be larger than they may be."""


@dataclasses.dataclass(frozen=True)
class FileRef:
    id: str
    name: str
    mime: str
    size: int
    sha256: str

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> FileRef:
        return cls(id=str(data["id"]), name=str(data["name"]), mime=str(data["mime"]), size=int(data["size"]),
                   sha256=str(data["sha256"]))


def row_of(ref: FileRef, execution_id: int) -> RunFile:
    return RunFile(execution_id=execution_id, **ref.to_json())


@contextlib.contextmanager
def _no_path() -> Iterator[None]:
    """The disk's own error without the path of the data folder: it may reach a run's page (review of plan 19). The log
    has it."""
    try:
        yield
    except OSError as error:
        if error.filename is None:  # not the disk's: the stream that is read
            raise
        log.error("a file of a run could not be kept: %s", error)
        raise OSError(error.errno, error.strerror) from None


def clean_name(name: str) -> str:
    """A file's name as data: no path, no control or bidi characters, no half of one, at most MAX_FILE_NAME."""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Zl", "Zp")).strip()
    if name in ("", ".", ".."):
        return FALLBACK_NAME
    return name[:MAX_FILE_NAME]


def free_name(name: str, taken: Container[str]) -> str:
    """`name`, or the first of name_2, name_3... (before its extension) that `taken` does not have."""
    if name not in taken:
        return name
    stem, dot, extension = name.rpartition(".")
    stem, extension = (stem, f".{extension}") if dot else (name, "")
    number = 2
    while f"{stem}_{number}{extension}" in taken:
        number += 1
    return f"{stem}_{number}{extension}"


class DiskFileStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _folder(self, execution_id: int) -> Path:
        return self.root / str(int(execution_id))

    def put(self, db: Session, stream: BinaryIO, *, execution_id: int, **more: Any) -> FileRef:
        """keep(), and the file's row in `db`, flushed."""
        ref = self.keep(stream, execution_id=execution_id, **more)
        db.add(row_of(ref, execution_id))
        db.flush()
        return ref

    def keep(self, stream: BinaryIO, *, execution_id: int, name: str, mime: str, max_bytes: int, run_left: int) -> FileRef:
        """The stream on the disk as a file of the run, whose row (row_of) the caller writes; FileTooLarge or RunFilesFull,
        and nothing left behind, when it is larger than `max_bytes` or `run_left`."""
        folder = self._folder(execution_id)
        with _no_path():
            folder.mkdir(parents=True, exist_ok=True)
        file_id = secrets.token_urlsafe(16)
        partial = folder / f".{file_id}.part"
        digest, size = hashlib.sha256(), 0
        try:
            with _no_path(), open(partial, "wb") as out:
                while chunk := stream.read(CHUNK):
                    size += len(chunk)
                    if size > max_bytes:
                        raise FileTooLarge(max_bytes)
                    if size > run_left:
                        raise RunFilesFull()
                    digest.update(chunk)
                    out.write(chunk)
            with _no_path():
                os.replace(partial, folder / file_id)
        except BaseException:
            with contextlib.suppress(OSError):
                partial.unlink()
            with contextlib.suppress(OSError):
                folder.rmdir()  # only when it is empty
            raise
        return FileRef(id=file_id, name=clean_name(name), mime=mime if MIME.fullmatch(mime or "") else FALLBACK_MIME,
                       size=size, sha256=digest.hexdigest())

    def give(self, db: Session, row: RunFile, *, execution_id: int, max_bytes: int, run_left: int) -> FileRef:
        """The file `row` of another run as a file of this one: the same bytes on the disk (a hard link: a file never
        changes, and goes with its run's folder), copied only where the disk has no links. So the caller's transaction,
        SQLite's write lock with it, is not held while a gigabyte is copied (audit of 24. 12. 2026)."""
        if row.size > max_bytes:
            raise FileTooLarge(max_bytes)
        if row.size > run_left:
            raise RunFilesFull()
        ref = FileRef(id=secrets.token_urlsafe(16), name=row.name, mime=row.mime, size=row.size, sha256=row.sha256)
        self._folder(execution_id).mkdir(parents=True, exist_ok=True)
        try:
            os.link(self._folder(row.execution_id) / row.id, self._folder(execution_id) / ref.id)
        except OSError:
            with self.open(row.execution_id, row.id) as stream:  # FileNotFoundError when it is gone
                return self.put(db, stream, execution_id=execution_id, name=row.name, mime=row.mime,
                                max_bytes=max_bytes, run_left=run_left)
        db.add(row_of(ref, execution_id))
        db.flush()
        return ref

    def open(self, execution_id: int, file_id: str) -> BinaryIO:
        if not file_id or "/" in file_id or file_id.startswith("."):
            raise FileNotFoundError(file_id)
        try:
            return open(self._folder(execution_id) / file_id, "rb")
        except FileNotFoundError:  # never the path: the message may reach a run's page (review of plan 19)
            raise FileNotFoundError(f"no file {file_id}") from None

    def sweep(self, db: Session, now: float | None = None) -> int:
        """Take the folders of runs that no longer exist off the disk; how many it took. Only folders
        older than YOUNG_SECONDS: a webhook stores the files of its call while it makes the run, so a
        new folder may come before its run's row is committed (review of plan 12, M8). The folders
        are listed before the runs are asked for."""
        if not self.root.is_dir():
            return 0
        oldest = (time.time() if now is None else now) - YOUNG_SECONDS
        found = []
        for path in self.root.iterdir():
            with contextlib.suppress(FileNotFoundError):  # gone since it was listed
                if path.is_dir() and path.name.isdigit() and path.stat().st_mtime < oldest:
                    found.append(int(path.name))
        gone = 0
        for asked in itertools.batched(found, SWEPT_AT_ONCE):
            alive = set(db.scalars(select(Execution.id).where(Execution.id.in_(asked))))
            for execution_id in alive.symmetric_difference(asked):
                self.forget(execution_id)
                gone += 1
        return gone

    def remove(self, execution_id: int, file_id: str) -> None:
        """One file of a run off the disk (a form's send that was not taken; plan 49): its row goes with the
        caller's rolled back transaction."""
        with contextlib.suppress(OSError):
            self.take_off(execution_id, file_id)

    def take_off(self, execution_id: int, file_id: str) -> None:
        """One file of a run off the disk; OSError when the disk does not let it go, nothing when it is not there."""
        if file_id and "/" not in file_id and not file_id.startswith("."):
            (self._folder(execution_id) / file_id).unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                self._folder(execution_id).rmdir()  # only when it is empty

    def forget(self, execution_id: int) -> None:
        """Take the files of a run that was not made off the disk at once (a webhook's call refused
        after its first files were stored; review of plan 13, I2): on SQLite the next run may get the
        same id, and its folder would hold them."""
        shutil.rmtree(self._folder(execution_id), ignore_errors=True)

    def used_bytes(self, db: Session) -> int:
        return int(db.scalar(select(func.coalesce(func.sum(RunFile.size), 0)).where(RunFile.deleted_at.is_(None))) or 0)
