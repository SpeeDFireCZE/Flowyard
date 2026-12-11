# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the backups go (plan 77; the owner, 11. 12. 2026: backups in the cloud too, in the one place the admin chooses):
the data folder (or a full path) as before, or one place of files: S3 and compatible ones (s3.py), Azure Blob
(azure.py), WebDAV (webdav.py: ownCloud, OpenCloud, Nextcloud). A place keeps, lists, gives and deletes files by name,
streaming them (a backup is never read whole into memory); PlaceFailed says why in words, never a secret."""
from __future__ import annotations

import secrets as random
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

from ..i18n_keys import N_

TIMEOUT = 60.0  # seconds a request may wait for an answer; a large file is sent as long as it flows
CHUNK = 1024 * 1024
KINDS = ("folder", "s3", "azure", "webdav")
REFUSED = N_("{place} answered {status}: {detail}")
UNREACHABLE = N_("{place} cannot be reached: {detail}")


class PlaceFailed(Exception):
    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message)
        self.message, self.values = message, values


@dataclass(frozen=True)
class Remote:
    name: str
    size: int
    modified: datetime | None


class Place(Protocol):
    label: str

    def put(self, path: Path, name: str) -> None: ...
    def files(self) -> list[Remote]: ...
    def get(self, name: str, into: Path) -> None: ...
    def delete(self, name: str) -> None: ...


def chunks(path: Path):
    """The file in pieces of CHUNK, for a request's body."""
    with open(path, "rb") as source:
        while piece := source.read(CHUNK):
            yield piece


def refused(place: str, status: int, text: str) -> PlaceFailed:
    """An answer of a place's server that is no success, said by its status and the start of its words."""
    return PlaceFailed(REFUSED, place=place, status=status, detail=" ".join(text.split())[:200])


def unreachable(place: str, error: Exception) -> PlaceFailed:
    return PlaceFailed(UNREACHABLE, place=place, detail=type(error).__name__)


def ask(place: str, method: str, url: str, **more: Any) -> httpx.Response:
    """One request to a place's server, its answer a success; PlaceFailed otherwise."""
    try:
        answer = httpx.request(method, url, timeout=TIMEOUT, **more)
    except httpx.HTTPError as error:
        raise unreachable(place, error) from None
    if answer.status_code >= 300:
        raise refused(place, answer.status_code, answer.text)
    return answer


def download(place: str, url: str, into: Path, **more: Any) -> None:
    """A file of a place's server streamed into `into`; PlaceFailed as `ask`."""
    try:
        with httpx.stream("GET", url, timeout=TIMEOUT, **more) as answer:
            if answer.status_code >= 300:
                raise refused(place, answer.status_code, answer.read().decode(errors="replace"))
            with open(into, "wb") as made:
                for piece in answer.iter_bytes():
                    made.write(piece)
    except httpx.HTTPError as error:
        raise unreachable(place, error) from None


def test(place: Place) -> None:
    """Whether the place takes, lists and deletes a file: a small one written and deleted again (Settings: Test)."""
    name = f"flowyard-test-{random.token_hex(4)}.txt"
    with tempfile.TemporaryDirectory(prefix="flowyard-place-") as work:
        probe = Path(work) / name
        probe.write_bytes(b"Flowyard checks that its backups may be kept here.\n")
        place.put(probe, name)
    try:
        place.files()
    finally:
        place.delete(name)
