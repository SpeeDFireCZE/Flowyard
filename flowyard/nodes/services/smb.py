# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step SMB (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 5): list, download, upload,
rename and delete on the Windows share of its credential, through smbprotocol's smbclient. The session goes
to the address the guard checked, in a cache of connections of the step's own (smbclient's shared pool would
hand one run another run's session), which refuses any other server (a DFS referral, of which none is kept); a path
never climbs out of the share."""
from __future__ import annotations

import contextvars
import shutil
from typing import Any

import smbclient
import smbprotocol.connection
from smbprotocol.exceptions import SMBException
from smbprotocol.file_info import FileAttributes
from smbprotocol.transport import Tcp

from ...engine import StepFailed
from ...i18n_keys import N_
from ...masking import cut
from ...net.held import Held
from ..base import NodeType, StepContext, Watched
from . import address, connected, port_of, seconds_left
from .ftp import (FILE_PARAMS, NO_NEW_PATH, counted, entry, modified, operation_of, path_of, whole_or_none,
                  with_download)

CLIMBS = N_("A path stays inside the share: no “..”.")
REFERRED = N_("The share sent the step to another server: {server}.")
_HELD: contextvars.ContextVar[Held] = contextvars.ContextVar("held")  # the connections of the step this thread runs


class _Tcp(Tcp):
    """The library's connection, held by the step from its start (one that could not sign in stayed open for good, with a
    thread), and its frames bounded: a frame is what the server says it is, up to 4 GB of memory taken at once for four
    bytes (audit of 24. 12. 2026)."""

    def connect(self) -> None:
        super().connect()
        _HELD.get().add(self._sock, close=False)

    def _recv(self, length: int, timeout: float) -> Any:
        if length > self.MAX_SIZE:
            raise SMBException(f"the server announced {length} bytes at once")
        return super()._recv(length, timeout)


class _Referred(Exception):
    def __init__(self, server: str) -> None:
        super().__init__(server)
        self.server = server


def _no_referral(answer: Any) -> None:
    """The library keeps a server's referral for the whole process: one server's answer sent everybody's steps for a share
    elsewhere until a restart (audit of 24. 12. 2026). None is followed, so none is kept."""
    for referral in answer["referral_entries"].get_value():
        raise _Referred(str(referral.network_address or "").strip("\\").split("\\")[0])


smbprotocol.connection.Tcp = _Tcp
smbclient.ClientConfig().cache_referral = _no_referral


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
    params = [{**param, "hint": N_("Inside the share, e.g. reports/2026/may.csv; / is the share itself.")}
              if param["name"] == "path" else param for param in FILE_PARAMS]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("share")
        operation = operation_of(ctx, index)
        path = path_of(ctx, "path", index) if operation != "list" or ctx.text("path", index) else ""
        share = values.get("share", "")
        port = port_of(values, 445)
        pinned = address(ctx, values["host"], port)
        target = _unc(pinned, share, path)
        new_target = _unc(pinned, share, path_of(ctx, "new_path", index, NO_NEW_PATH)) if operation == "rename" else ""
        user = f"{values['domain']}\\{values['user']}" if values.get("domain") else values.get("user", "")
        own = {"username": user, "password": values.get("password", ""), "port": port,
               "connection_timeout": int(seconds_left(ctx)), "connection_cache": _OnlyThere(f"{pinned.lower()}:{port}")}
        with connected(ctx, values, (SMBException, OSError, ValueError)) as held:
            holds = _HELD.set(held)
            try:
                smbclient.register_session(pinned, **own)
                return {"main": _do(ctx, item, operation, target, new_target, index, own, held)}
            except _Referred as referred:
                raise StepFailed(REFERRED, server=cut(referred.server, 200)) from None
            finally:
                smbclient.reset_connection_cache(fail_on_error=False, connection_cache=own["connection_cache"])
                _HELD.reset(holds)


def _do(ctx: Any, item: dict[str, Any], operation: str, target: str, new_target: str, index: int, own: dict[str, Any],
        held: Held) -> list[Any]:
    if operation == "list":  # all of it came with the list: asking for each file again took a question more, on port 445
        return [entry(one.name, "folder" if one.smb_info.file_attributes & FileAttributes.FILE_ATTRIBUTE_DIRECTORY else "file",
                      int(one.smb_info.end_of_file or 0), modified(one.smb_info.last_write_time))
                for one in counted(smbclient.scandir(target, **own), lambda one: len(one.name))]
    if operation == "download":
        with smbclient.open_file(target, mode="rb", **own) as opened:
            return [with_download(ctx, item, opened, target.rsplit("\\", 1)[-1] or "file", ctx.text("into", index, "data"))]
    if operation == "upload":
        with ctx.open(item, ctx.text("file", index, "data"))[1] as kept:
            opened = smbclient.open_file(target, mode="wb", **own)  # refused here, nothing of it is there
            with whole_or_none(held, lambda: smbclient.remove(target, **own)):
                with opened:
                    shutil.copyfileobj(Watched(kept, ctx), opened, 2**20)
    elif operation == "rename":
        smbclient.rename(target, new_target, **own)
    elif operation == "delete":
        smbclient.remove(target, **own)
    return [item]


STEPS: tuple[type[NodeType], ...] = (Smb,)
