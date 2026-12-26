# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the tests of the engine share: a run context without a database or a worker, and the
pieces of a definition."""
from __future__ import annotations

import io
import time
from datetime import UTC, datetime
from typing import Any

from flowyard.engine.walk import RunContext
from flowyard.files import FileRef

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


class MemoryFiles:
    """save_file / open_file of a run, kept in memory; `begun` once either was asked (a test that cancels a
    run in the middle of a transfer)."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.begun = False

    def save(self, stream, name: str, mime: str) -> FileRef:
        self.begun = True
        content = b"".join(iter(lambda: stream.read(2**20), b""))  # in pieces, as the run's store reads it
        ref = FileRef(id=f"f{len(self.files) + 1}", name=name, mime=mime, size=len(content), sha256="0" * 64)
        self.files[ref.id] = content
        return ref

    def open(self, ref: FileRef):
        self.begun = True
        if ref.id not in self.files:
            raise FileNotFoundError(ref.id)  # as the run's store says a file it no longer has
        return io.BytesIO(self.files[ref.id])


def context(*, files: MemoryFiles | None = None, **overrides: Any) -> RunContext:
    files = files or MemoryFiles()
    values: dict[str, Any] = {"execution_id": 1, "workflow_id": 7, "workflow_name": "Demo", "environment": "uat",
                              "started_at": NOW, "deadline": time.monotonic() + 60, "max_minutes": 10,
                              "cancelled": lambda: False, "store_bytes": 1024 * 1024, "allowed_hosts": [],
                              "save_file": files.save, "open_file": files.open, "sleep": lambda _seconds: None,
                              "clock": lambda: NOW}
    values.update(overrides)
    return RunContext(**values)


def node(id: str, type: str, name: str, params: dict | None = None, x: int = 0, y: int = 0,
         settings: dict | None = None) -> dict[str, Any]:
    return {"id": id, "name": name, "type": type, "type_version": 1, "position": [x, y], "params": params or {},
            "credentials": {}, "settings": settings or {}}


def edge(source: str, target: str, output: str = "main", disabled: bool = False) -> dict[str, Any]:
    made = {"from": source, "output": output, "to": target, "input": "main"}
    if disabled:
        made["disabled"] = True
    return made


def definition(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict[str, Any]:
    return {"engine_version": 1, "nodes": nodes, "edges": edges, "settings": {}}


def fields(*pairs: tuple[str, str]) -> dict[str, Any]:
    return {"fields": [{"name": name, "value": value} for name, value in pairs]}
