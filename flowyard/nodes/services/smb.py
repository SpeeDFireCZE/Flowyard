# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step SMB (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 5): list, download, upload,
rename and delete on the Windows share of its credential, through smbprotocol's smbclient. The session goes
to the address the guard checked, in a cache of connections of the step's own (smbclient's shared pool would
hand one run another run's session), which refuses any other server (a DFS referral); a path never climbs out
of the share."""
from __future__ import annotations

from typing import Any

import smbclient
from smbprotocol.exceptions import SMBException

from ...engine import StepFailed
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from . import address, failure, port_of, seconds_left, watch
from .ftp import NO_PATH, OPERATION_LABELS, OPERATIONS, UNKNOWN_OPERATION, _item_file, _save, modified

CLIMBS = N_("A path stays inside the share: no “..”.")
REFERRED = N_("The share sent the step to another server: {server}.")


class _Referred(Exception):
    def __init__(self, server: str) -> None:
        super().__init__(server)
        self.server = server


class _OnlyThere(dict):
    """smbclient's cache of connections for one item of the step: the checked address and port only; another
    server (a DFS referral) is refused before anything connects to it."""

    def __init__(self, allowed: str) -> None:
        super().__init__()
        self.allowed = allowed

    def get(self, key: Any, default: Any = None) -> Any:
        if key != self.allowed:
            raise _Referred(str(key).rsplit(":", 1)[0])
        return super().get(key, default)

    def __setitem__(self, key: Any, value: Any) -> None:
        if key != self.allowed:
            raise _Referred(str(key).rsplit(":", 1)[0])
        super().__setitem__(key, value)


def _unc(pinned: str, share: str, path: str) -> str:
    parts = [part for part in path.replace("/", "\\").split("\\") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise StepFailed(CLIMBS)
    return "\\\\" + "\\".join([pinned, share.strip("\\/"), *parts])


class Smb(NodeType):
    type = "smb"
    section = "servers"
    label = N_("SMB share")
    description = N_("Lists, downloads, uploads, renames and deletes files on a Windows share.")
    group = "action"
    credential_slots = [{"name": "share", "label": N_("Share"), "types": ["smb"]}]
    params = [
        {"name": "operation", "label": N_("Operation"), "kind": "choice", "choices": OPERATIONS,
         "choice_labels": OPERATION_LABELS, "default": "list"},
        {"name": "path", "label": N_("Path"), "kind": "text", "default": "", "required": True,
         "hint": N_("Inside the share, e.g. reports/2026/may.csv.")},
        {"name": "new_path", "label": N_("New path"), "kind": "text", "default": "", "hint": N_("For Rename or move.")},
        {"name": "file", "from_input": "file",
         "label": N_("File of the item"), "kind": "text", "default": "data", "hint": N_("For Upload.")},
        {"name": "into", "label": N_("Name of the file in the item"), "kind": "text", "default": "data",
         "hint": N_("For Download.")},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("share")
        operation = ctx.param("operation", index)
        if operation not in OPERATIONS:
            raise StepFailed(UNKNOWN_OPERATION)
        path = str(ctx.param("path", index) or "").strip()
        if not path and operation != "list":
            raise StepFailed(NO_PATH)
        port = port_of(values, 445)
        pinned = address(ctx, values["host"], port)
        target = _unc(pinned, values.get("share", ""), path)
        user = f"{values['domain']}\\{values['user']}" if values.get("domain") else values.get("user", "")
        own = {"username": user, "password": values.get("password", ""), "port": port,
               "connection_timeout": int(seconds_left(ctx)), "connection_cache": _OnlyThere(f"{pinned.lower()}:{port}")}
        try:
            smbclient.register_session(pinned, **own)
            try:
                return {"main": _do(ctx, item, operation, pinned, values, target, index, own)}
            finally:
                smbclient.reset_connection_cache(fail_on_error=False, connection_cache=own["connection_cache"])
        except _Referred as referred:
            raise StepFailed(REFERRED, server=referred.server[:200]) from None
        except (SMBException, OSError, ValueError) as error:
            raise failure(error) from None


def _do(ctx: Any, item: dict[str, Any], operation: str, pinned: str, values: Any, target: str, index: int,
        own: dict[str, Any]) -> list[Any]:
    if operation == "list":
        return [{"json": {"name": entry.name, "type": "folder" if entry.is_dir() else "file",
                          "size": int(entry.stat().st_size or 0), "modified": modified(int(entry.stat().st_mtime or 0))}}
                for entry in smbclient.scandir(target, **own)]
    if operation == "download":
        into = str(ctx.param("into", index) or "data").strip() or "data"
        with smbclient.open_file(target, mode="rb", **own) as opened:
            return [_save(ctx, item, opened, target.rsplit("\\", 1)[-1] or "file", into)]
    if operation == "upload":
        name = str(ctx.param("file", index) or "data").strip() or "data"
        with _item_file(ctx, item, name) as source, smbclient.open_file(target, mode="wb", **own) as opened:
            while watch(ctx) or (chunk := source.read(2**20)):
                opened.write(chunk)
    elif operation == "rename":
        smbclient.rename(target, _unc(pinned, values.get("share", ""), str(ctx.param("new_path", index) or "").strip()),
                         **own)
    elif operation == "delete":
        smbclient.remove(target, **own)
    return [item]


STEPS: tuple[type[NodeType], ...] = (Smb,)
