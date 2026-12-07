# SPDX-License-Identifier: AGPL-3.0-or-later
"""The files the items of runs carry (design of runs, B12).

An item holds only a reference to a file (FileRef: id, name, type, size, SHA-256); the content
lives in a file store. FileStore is the interface, so another store (S3 and the like) can come
without changing the engine; DiskFileStore keeps them under the data folder, as
files/<run id>/<file id>. The id is random, never the file's name, which is only data.

A file is written as a stream, in chunks, to a temporary file that becomes the file only once it
is whole and within its caps; a file is never changed afterwards. Its row (RunFile) goes with its
run in the database; sweep() then takes the folders of runs that are gone off the disk (after
the commit that deleted them, so a rolled-back delete never loses a file)."""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import os
import secrets
import shutil
import time
import unicodedata
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Execution, RunFile
from ..models.runs import MAX_FILE_NAME

CHUNK = 1024 * 1024
FALLBACK_NAME = "file"
YOUNG_SECONDS = 3600  # a folder younger than this is never swept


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


def clean_name(name: str) -> str:
    """A file's name as data: no path, no control or bidi characters, at most MAX_FILE_NAME."""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf", "Zl", "Zp")).strip()
    if name in ("", ".", ".."):
        return FALLBACK_NAME
    return name[:MAX_FILE_NAME]


class FileStore(Protocol):
    def put(self, db: Session, stream: BinaryIO, *, execution_id: int, name: str, mime: str, max_bytes: int,
            run_left: int) -> FileRef: ...

    def open(self, execution_id: int, file_id: str) -> BinaryIO: ...

    def sweep(self, db: Session) -> int: ...

    def forget(self, execution_id: int) -> None: ...

    def remove(self, execution_id: int, file_id: str) -> None: ...

    def used_bytes(self, db: Session) -> int: ...


class DiskFileStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _folder(self, execution_id: int) -> Path:
        return self.root / str(int(execution_id))

    def put(self, db: Session, stream: BinaryIO, *, execution_id: int, name: str, mime: str, max_bytes: int,
            run_left: int) -> FileRef:
        """Store the stream as a file of the run (its RunFile row in `db`, flushed); FileTooLarge or
        RunFilesFull, and nothing left behind, when it is larger than `max_bytes` or `run_left`."""
        folder = self._folder(execution_id)
        folder.mkdir(parents=True, exist_ok=True)
        file_id = secrets.token_urlsafe(16)
        partial = folder / f".{file_id}.part"
        digest, size = hashlib.sha256(), 0
        try:
            with open(partial, "wb") as out:
                while chunk := stream.read(CHUNK):
                    size += len(chunk)
                    if size > max_bytes:
                        raise FileTooLarge(max_bytes)
                    if size > run_left:
                        raise RunFilesFull()
                    digest.update(chunk)
                    out.write(chunk)
            os.replace(partial, folder / file_id)
        except BaseException:
            with contextlib.suppress(OSError):
                partial.unlink()
            with contextlib.suppress(OSError):
                folder.rmdir()  # only when it is empty
            raise
        ref = FileRef(id=file_id, name=clean_name(name), mime=(mime or "application/octet-stream")[:255], size=size,
                      sha256=digest.hexdigest())
        db.add(RunFile(id=ref.id, execution_id=execution_id, name=ref.name, mime=ref.mime, size=ref.size,
                       sha256=ref.sha256))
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
        found = {int(path.name): path for path in self.root.iterdir()
                 if path.is_dir() and path.name.isdigit() and path.stat().st_mtime < oldest}
        if not found:
            return 0
        alive = set(db.scalars(select(Execution.id).where(Execution.id.in_(list(found)))))
        gone = 0
        for execution_id, path in found.items():
            if execution_id not in alive:
                shutil.rmtree(path, ignore_errors=True)
                gone += 1
        return gone

    def remove(self, execution_id: int, file_id: str) -> None:
        """One file of a run off the disk (a form's send that was not taken; plan 49): its row goes with the
        caller's rolled back transaction."""
        if file_id and "/" not in file_id and not file_id.startswith("."):
            with contextlib.suppress(OSError):
                (self._folder(execution_id) / file_id).unlink()
            with contextlib.suppress(OSError):
                self._folder(execution_id).rmdir()  # only when it is empty

    def forget(self, execution_id: int) -> None:
        """Take the files of a run that was not made off the disk at once (a webhook's call refused
        after its first files were stored; review of plan 13, I2): on SQLite the next run may get the
        same id, and its folder would hold them."""
        shutil.rmtree(self._folder(execution_id), ignore_errors=True)

    def used_bytes(self, db: Session) -> int:
        return int(db.scalar(select(func.coalesce(func.sum(RunFile.size), 0))) or 0)
