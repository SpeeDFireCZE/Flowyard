# SPDX-License-Identifier: AGPL-3.0-or-later
"""A custom step's protocol blocks (plan 61): SMB, FTP or SFTP, SSH, SQL and email, carried out by the built-in steps'
own code (their guards: the run's allowed internal hosts, the time left, their size limits), with the custom step's
credential, only when the credential's host is one the step lists for that protocol.

The block's expressions are worked out once, in the step's own names (`params`, `json`, `answer`, `page`); the
built-in step gets the values as they came out (never worked out again: text from an item that looks like an
expression stays text). A file read is kept in memory (at most READ_BYTES) and is the answer's content: text, or
base64 when it is no UTF-8; a file written comes from the block's `content`."""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import io
from typing import Any

from ..credentials.runtime import secrets_of
from ..engine import StepFailed
from ..files import FileRef, FileTooLarge
from ..net import client as http
from ..nodes.base import StepContext
from .format import BLOCK_PROTOCOL, host_fits
from .runtime import NOT_LISTED, _credential, _shown, _worked_out

READ_BYTES = http.MAX_ANSWER_BYTES  # a file read at most, as HTTP Request's answer
PROTOCOL_OF = BLOCK_PROTOCOL  # the protocol of a block's hosts, as the format names it
SLOT = {"smb": "share", "ftp": "server", "ssh": "server", "sql": "database", "email": "smtp"}
FILE_STEP_OPERATION = {"list": "list", "read": "download", "write": "upload", "rename": "rename", "delete": "delete"}
MEMORY = "memory"  # the id of a file kept in memory


class _Given(StepContext):
    """The built-in step's context: its parameters are the block's values as they came out, never worked out again."""

    given: dict[str, Any] | None = None

    def param(self, name: str, index: int = 0) -> Any:
        return (self.given or {}).get(name)


def _built_in(use: str, kind: str) -> Any:
    from .. import nodes

    if use == "sql":
        return nodes.REGISTRY["mysql" if kind == "mysql" else "postgres"]
    return nodes.REGISTRY[{"email": "sendEmail"}.get(use, use)]


def _values(block: dict[str, Any], worked_out: Any) -> dict[str, Any]:
    """The built-in step's parameters from the block's keys, worked out."""
    use = block["use"]
    if use in ("smb", "ftp"):
        return {"operation": FILE_STEP_OPERATION[block["operation"]], "path": worked_out(block.get("path", "")),
                "new_path": worked_out(block.get("new_path", "")), "file": "data", "into": "data"}
    if use == "ssh":
        return {"command": worked_out(block["command"]), "fail_on_error": False}
    if use == "sql":
        return {"query": worked_out(block["query"]), "parameters": worked_out(block.get("parameters", []))}
    return {key: worked_out(block.get(key, "")) for key in ("to", "cc", "bcc", "subject", "text", "html")} | {
        "attachments": ""}


def _content(value: Any) -> bytes:
    if isinstance(value, bytes):
        return value
    return (value if isinstance(value, str) else "" if value is None else str(value)).encode("utf-8")


def _kept_run(run: Any, kept: dict[str, bytes], writing: bytes | None) -> Any:
    """The run, its files kept in memory for this block: what the built-in step reads or writes."""
    def save(stream: Any, name: str, mime: str) -> FileRef:
        data = stream.read(READ_BYTES + 1)
        if len(data) > READ_BYTES:
            raise FileTooLarge(READ_BYTES)
        kept["data"] = data
        kept["name"] = name.encode()
        return FileRef(id=MEMORY, name=name, mime=mime, size=len(data), sha256=hashlib.sha256(data).hexdigest())

    def open_file(_ref: FileRef) -> Any:
        return io.BytesIO(writing or b"")

    return dataclasses.replace(run, save_file=save, open_file=open_file)


def _answer(use: str, block: dict[str, Any], values: dict[str, Any], made: list[Any], kept: dict[str, bytes],
            written: int) -> Any:
    found = [one.get("json", {}) if isinstance(one, dict) else one for one in made]
    if use in ("smb", "ftp"):
        operation = block["operation"]
        if operation == "list":
            return found
        if operation == "read":
            data = kept.get("data", b"")
            name = kept.get("name", b"").decode()
            try:
                return {"name": name, "size": len(data), "text": data.decode("utf-8")}
            except UnicodeDecodeError:
                return {"name": name, "size": len(data), "base64": base64.b64encode(data).decode()}
        if operation == "write":
            return {"path": values["path"], "size": written}
        if operation == "rename":
            return {"path": values["path"], "new_path": values["new_path"]}
        return {"path": values["path"]}
    if use == "ssh":
        said = (found[0] if found else {}).get("command", {})
        return {"exit_code": said.get("exit_code"), "stdout": said.get("output", ""), "stderr": said.get("errors", "")}
    if use == "sql":
        return found
    return found[0] if found else {}


def run_block(step: Any, ctx: StepContext, block: dict[str, Any], context: dict[str, Any],
              entry: dict[str, Any] | None) -> Any:
    use = block["use"]
    credential = _credential(ctx)
    allowed = step.data.get("allowed", {}).get(PROTOCOL_OF[use], [])
    host = str(credential.get("host") or "").strip().lower()
    if not host_fits(host, allowed):
        raise StepFailed(NOT_LISTED, host=host or "-", hosts=", ".join(allowed) or "-")
    values = _values(block, lambda value: _worked_out(value, context))
    writing = _content(_worked_out(block.get("content", ""), context)) if block.get("operation") == "write" else None
    if entry is not None:
        entry["sent"] = _shown({"use": use, "host": host, **{key: value for key, value in values.items()
                                                             if value not in ("", None)}},
                               secrets_of(credential))
    kept: dict[str, bytes] = {}
    built_in = _built_in(use, credential.kind)
    node = {"id": ctx.node.get("id", "custom"), "name": ctx.node.get("name", ""), "type": built_in.type,
            "type_version": 1, "position": [0, 0], "params": {},
            "credentials": {SLOT[use]: ctx.node["credentials"]["auth"]}, "settings": {}}
    item = {"json": {}}
    if writing is not None:
        item["binary"] = {"data": FileRef(id=MEMORY, name="data", mime="application/octet-stream", size=len(writing),
                                          sha256=hashlib.sha256(writing).hexdigest()).to_json()}
    sub = _Given(node=node, step=built_in, items=[item], run=_kept_run(ctx.run, kept, writing), steps={})
    sub.given = values
    made = built_in.run_item(sub, 0, item)
    made = made.get("main", []) if isinstance(made, dict) else made or []
    return _answer(use, block, values, made, kept, len(writing or b""))
