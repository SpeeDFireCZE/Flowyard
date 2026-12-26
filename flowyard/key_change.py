# SPDX-License-Identifier: AGPL-3.0-or-later
"""The instance's encryption key changed for a new one (plan 83; manage.py change-encryption-key), as when somebody else may
have seen it.

The key before stays beside the one in use, as encryption_key.<its id>. What it still wrote is written with the new one by
the command, and at every start (instance_settings.check_encryption_key): a change that broke off goes on there, a backup
made with that key is read once it is restored, and so is what a server nobody had stopped kept meanwhile."""
from __future__ import annotations

import contextlib
import os
import re
import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import Column, ColumnElement, and_, func, select
from sqlalchemy.orm import Session

from . import encrypted
from .config import valid_encryption_key
from .secret_box import SecretBox, SecretBoxError

KEPT = re.compile(r"encryption_key\.([0-9a-f]{8})")
HEAD = len("v1:01234567:")  # letters of a stored value that tell which key wrote it


def kept_keys(data_dir: Path) -> dict[str, str]:
    """{its id: the key} of those kept beside the one in use; a file that does not hold the key it names is none."""
    found = {}
    for path in data_dir.glob("encryption_key.*"):
        named = KEPT.fullmatch(path.name)
        if named is None:
            continue
        with contextlib.suppress(OSError, ValueError):  # a folder, somebody else's file, no text, no key
            key = valid_encryption_key(path.read_text(encoding="utf-8").strip(), path.name)
            if SecretBox.key_id(key) == named[1]:
                found[named[1]] = key
    return found


def put_in_its_file(key_file: Path, new: str, old: str) -> None:
    """The new key in its file, once the one before is kept beside it. Both are on the disk when this returns: only then is
    anything written with the new key."""
    kept = key_file.with_name(f"{key_file.name}.{SecretBox.key_id(old)}")
    _write(kept, old, key_file)
    _write(key_file, new, key_file)
    on_the_disk(key_file.parent)


def on_the_disk(folder: Path) -> None:
    """The folder on the disk for sure, with the names its files were just given (log_rotation.py asks for it too)."""
    with contextlib.suppress(OSError):  # not every system opens a folder
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _write(path: Path, key: str, like: Path) -> None:
    """Whole or not at all, for its owner only: the one of the file `like`, for the command may run as root."""
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # mode 600
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(key)
            handle.flush()
            os.fsync(handle.fileno())
        with contextlib.suppress(OSError, AttributeError):
            os.chown(name, like.stat().st_uid, like.stat().st_gid)
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


def _text(stored: Any) -> str:
    """The stored value as a text; what no text can be is read by no key either."""
    return bytes(stored).decode("utf-8", "replace") if isinstance(stored, (bytes, memoryview)) else stored


def _written_by(db: Session, older: Mapping[str, SecretBox]) -> Iterator[tuple[Column[Any], ColumnElement[bool], str]]:
    """(its column, its row, the id of the key) of each value that one of the `older` keys wrote, in every place there is
    (encrypted.PLACES)."""
    for place in encrypted.present(db):
        table = place.model.__table__
        keys = list(table.primary_key)
        for column in (table.c[one.key] for one in place.columns):
            # the first letters alone: what a waiting run resumes from may have megabytes
            heads = db.execute(select(*keys, func.substr(column, 1, HEAD)).where(place.rows, column.is_not(None))).all()
            for *row, head in heads:
                wrote = SecretBox.written_by(_text(head))
                if wrote in older:
                    yield column, and_(*(one == value for one, value in zip(keys, row, strict=True))), wrote


def encrypt_anew(db: Session, kept: Mapping[str, str], key: str) -> tuple[dict[str, int], int]:
    """What the kept keys wrote, written with `key`: ({the id of such a key: how many values}, how many nobody can read,
    which stay as they are). One that somebody changes or deletes in the meantime is theirs."""
    box = SecretBox(key)
    older = {key_id: SecretBox(one) for key_id, one in kept.items() if key_id != SecretBox.key_id(key)}
    done: Counter[str] = Counter()
    unread = 0
    for column, here, wrote in _written_by(db, older) if older else ():
        if (stored := db.scalar(select(column).where(here))) is None:
            continue
        try:
            anew = box.encrypt(older[wrote].decrypt(_text(stored)))
        except SecretBoxError:
            unread += 1
            continue
        table = column.table
        values = {column: anew.encode() if isinstance(stored, bytes) else anew}
        if "updated_at" in table.c:  # nobody changed it
            values[table.c.updated_at] = table.c.updated_at
        done[wrote] += db.execute(table.update().where(here, column == stored).values(values)).rowcount
    return dict(done), unread
