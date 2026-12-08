# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step FTP (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 3): list a folder, download a file
into the item, upload a file of the item, rename, delete - over FTP or FTPS (a credential of the kind `ftp`)
or SFTP (of the kind `ssh`). Passive data connections go to the control connection's address (ftplib's
default), never to one the server names, and their port is checked as the control's (an internal host allowed
on one port only). A download goes straight into the run's files and an upload is read from them, both
watching the run's time and Cancel (services.Watched)."""
from __future__ import annotations

import datetime
import ftplib
import ssl
import stat
from collections.abc import Callable
from typing import Any

import paramiko

from ...engine import StepFailed
from ...files import FileRef, FileTooLarge, RunFilesFull
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from ..steps import FILE_GONE, FILE_TOO_LARGE, NO_FILE, RUN_FILES_FULL
from . import Watched, address, failure, port_of, seconds_left
from .sshconnect import connect as ssh_connect

NO_PATH = N_("Fill in the path.")
UNKNOWN_OPERATION = N_("Choose what the step does.")
OPERATIONS = ["list", "download", "upload", "rename", "delete"]
OPERATION_LABELS = {"list": N_("List a folder"), "download": N_("Download a file"), "upload": N_("Upload a file"),
                    "rename": N_("Rename or move"), "delete": N_("Delete a file")}


class _CheckedData:
    """ftplib's passive mode with the data connection's port checked (`check`) before it connects."""

    check: Callable[[int], None]

    def makepasv(self) -> tuple[str, int]:
        host, port = super().makepasv()  # type: ignore[misc]
        self.check(port)
        return host, port


class _Ftp(_CheckedData, ftplib.FTP):
    pass


class _FtpTls(_CheckedData, ftplib.FTP_TLS):
    pass


def _ftp(ctx: Any, values: dict[str, str]) -> ftplib.FTP:
    tls = values.get("security") == "tls"
    port = port_of(values, 21)
    pinned = address(ctx, values["host"], port)
    client: ftplib.FTP = _FtpTls(context=ssl.create_default_context()) if tls else _Ftp()
    client.check = lambda data_port: address(ctx, values["host"], data_port, resolved=pinned)  # type: ignore[attr-defined]
    client.connect(pinned, port, timeout=seconds_left(ctx))
    client.host = values["host"]  # TLS checks the name, the connection went to the checked address
    client.login(values.get("user", ""), values.get("password", ""))
    if tls:
        client.prot_p()
    return client


def _save(ctx: Any, item: dict[str, Any], stream: Any, name: str, into: str) -> dict[str, Any]:
    """A download, read from the service as the run's files take it (their caps)."""
    try:
        ref = ctx.run.save_file(Watched(stream, ctx), name, "application/octet-stream")
    except FileTooLarge as large:
        raise StepFailed(FILE_TOO_LARGE, mb=large.limit // 2**20) from None
    except RunFilesFull:
        raise StepFailed(RUN_FILES_FULL) from None
    return {**item, "binary": {**(item.get("binary") or {}), into: ref.to_json()}}


def _item_file(ctx: Any, item: dict[str, Any], name: str) -> Any:
    ref = (item.get("binary") or {}).get(name)
    if not isinstance(ref, dict):
        raise StepFailed(NO_FILE, name=name)
    try:
        return ctx.run.open_file(FileRef.from_json(ref))
    except FileNotFoundError:
        raise StepFailed(FILE_GONE, name=name) from None


def modified(text_or_seconds: Any) -> str:
    """When a file changed, in one form for every service: 2026-11-29T08:00:00Z (UTC); "" when unknown."""
    try:
        if isinstance(text_or_seconds, int | float):
            moment = datetime.datetime.fromtimestamp(text_or_seconds, datetime.UTC) if text_or_seconds else None
        else:  # FTP's MLSD: YYYYMMDDHHMMSS[.sss], UTC
            moment = datetime.datetime.strptime(str(text_or_seconds)[:14], "%Y%m%d%H%M%S").replace(tzinfo=datetime.UTC)
    except (ValueError, OverflowError, OSError):
        return ""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else ""


class Ftp(NodeType):
    type = "ftp"
    section = "servers"
    label = N_("FTP")
    description = N_("Lists, downloads, uploads, renames and deletes files over FTP, FTPS or SFTP.")
    group = "action"
    credential_slots = [{"name": "server", "label": N_("Server"), "types": ["ftp", "ssh"]}]
    params = [
        {"name": "operation", "label": N_("Operation"), "kind": "choice", "choices": OPERATIONS,
         "choice_labels": OPERATION_LABELS, "default": "list"},
        {"name": "path", "label": N_("Path"), "kind": "text", "default": "", "required": True},
        {"name": "new_path", "label": N_("New path"), "kind": "text", "default": "", "hint": N_("For Rename or move.")},
        {"name": "file", "from_input": "file",
         "label": N_("File of the item"), "kind": "text", "default": "data", "hint": N_("For Upload.")},
        {"name": "into", "label": N_("Name of the file in the item"), "kind": "text", "default": "data",
         "hint": N_("For Download.")},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("server")
        operation = ctx.param("operation", index)
        if operation not in OPERATIONS:
            raise StepFailed(UNKNOWN_OPERATION)
        path = str(ctx.param("path", index) or "").strip()
        if not path:
            raise StepFailed(NO_PATH)
        args = (ctx, item, operation, path, str(ctx.param("new_path", index) or "").strip(),
                str(ctx.param("file", index) or "data").strip() or "data",
                str(ctx.param("into", index) or "data").strip() or "data")
        try:
            return {"main": _sftp(values, *args) if values.kind == "ssh" else _over_ftp(values, *args)}
        except (ftplib.Error, OSError, EOFError, paramiko.SSHException, ssl.SSLError) as error:
            raise failure(error) from None


def _over_ftp(values: Any, ctx: Any, item: dict[str, Any], operation: str, path: str, new_path: str, file: str,
              into: str) -> list[Any]:
    client = _ftp(ctx, values)
    try:
        if operation == "list":
            try:
                entries = [(name, facts) for name, facts in client.mlsd(path) if name not in (".", "..")]
                return [{"json": {"name": name, "type": "folder" if facts.get("type") == "dir" else "file",
                                  "size": int(facts.get("size") or 0), "modified": modified(facts.get("modify", ""))}}
                        for name, facts in entries]
            except ftplib.error_perm:
                return [{"json": {"name": name.rsplit("/", 1)[-1], "type": "", "size": 0, "modified": ""}}
                        for name in client.nlst(path)]
        if operation == "download":
            with client.transfercmd(f"RETR {path}") as data, data.makefile("rb") as stream:
                saved = _save(ctx, item, stream, path.rsplit("/", 1)[-1] or "file", into)
                if isinstance(data, ssl.SSLSocket):
                    data.unwrap()
            client.voidresp()
            return [saved]
        if operation == "upload":
            with _item_file(ctx, item, file) as opened:
                client.storbinary(f"STOR {path}", Watched(opened, ctx))
        elif operation == "rename":
            client.rename(path, new_path)
        elif operation == "delete":
            client.delete(path)
        return [item]
    finally:
        try:
            client.quit()
        except (ftplib.Error, OSError, EOFError):
            client.close()


def _sftp(values: Any, ctx: Any, item: dict[str, Any], operation: str, path: str, new_path: str, file: str,
          into: str) -> list[Any]:
    transport = ssh_connect(ctx, values)
    try:
        client = paramiko.SFTPClient.from_transport(transport)
        client.get_channel().settimeout(seconds_left(ctx))  # no answer of the server waits past the run
        if operation == "list":
            return [{"json": {"name": one.filename, "type": "folder" if stat.S_ISDIR(one.st_mode or 0) else "file",
                              "size": int(one.st_size or 0), "modified": modified(int(one.st_mtime or 0))}}
                    for one in client.listdir_attr(path)]
        if operation == "download":
            with client.open(path, "rb") as remote:
                return [_save(ctx, item, remote, path.rsplit("/", 1)[-1] or "file", into)]
        if operation == "upload":
            with _item_file(ctx, item, file) as opened:
                client.putfo(Watched(opened, ctx), path)
        elif operation == "rename":
            client.rename(path, new_path)
        elif operation == "delete":
            client.remove(path)
        return [item]
    finally:
        transport.close()


STEPS: tuple[type[NodeType], ...] = (Ftp,)
