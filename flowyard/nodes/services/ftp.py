# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step FTP (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 3): list a folder, download a file
into the item, upload a file of the item, rename, delete - over FTP or FTPS (a credential of the kind `ftp`)
or SFTP (of the kind `ssh`). Passive data connections go to the control connection's address (ftplib's
default), never to one the server names, and their port is checked as the control's (an internal host allowed
on one port only). A download goes straight into the run's files and an upload is read from them; every connection
ends with the run's time and Cancel (services.connected), and an upload that fails leaves no half of a file behind."""
from __future__ import annotations

import contextlib
import datetime
import ftplib
import ssl
import stat
import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any, TypeVar

import paramiko

from ...engine import StepFailed
from ...i18n_keys import N_
from ...masking import cut
from ...net.held import Held
from ...whole_numbers import whole
from ..base import NodeType, StepContext, Watched
from . import address, connected, port_of, seconds_left
from .sshconnect import connect as ssh_connect

NO_PATH = N_("Fill in the path.")
NO_NEW_PATH = N_("Fill in the new path.")
BAD_PATH = N_("A path holds no line break or other control character.")
UNKNOWN_OPERATION = N_("Choose what the step does.")
TOO_MANY = N_("The folder holds more than {count} entries.")
NOT_UTF8 = N_("A name in the folder is not written in UTF-8, so the server's list cannot be read: {name}")
OPERATIONS = ["list", "download", "upload", "rename", "delete"]
OPERATION_LABELS = {"list": N_("List a folder"), "download": N_("Download a file"), "upload": N_("Upload a file"),
                    "rename": N_("Rename or move"), "delete": N_("Delete a file")}
# The fields of a step that works with files on a server (FTP, SMB)
FILE_PARAMS: list[dict[str, Any]] = [
    {"name": "operation", "label": N_("Operation"), "kind": "choice", "choices": OPERATIONS,
     "choice_labels": OPERATION_LABELS, "default": "list"},
    {"name": "path", "label": N_("Path"), "kind": "text", "default": "", "required": True},
    {"name": "new_path", "label": N_("New path"), "kind": "text", "default": "", "required": True,
     "shown_when": {"operation": ["rename"]}},
    {"name": "file", "from_input": "file", "label": N_("File of the item"), "kind": "text", "default": "data",
     "shown_when": {"operation": ["upload"]}},
    {"name": "into", "label": N_("Name of the file in the item"), "kind": "text", "default": "data",
     "shown_when": {"operation": ["download"]}},
]
MOST_ENTRIES = 100_000  # of a folder, as many as a step may give
MOST_LISTED = 32 * 2**20  # characters of a listing
MOST_REPLIES = 1000  # lines of the server's answers in one connection
GOODBYE_SECONDS = 5
AHEAD = 2 * 2**20  # bytes of an SFTP file asked for at once
QUICK_MB = 0.25  # seconds a MB takes over a line that needs no waiting for each
Found = TypeVar("Found")


# --- What the steps of files share (SMB too) --------------------------------------------------------

def operation_of(ctx: StepContext, index: int) -> str:
    operation = ctx.param("operation", index)
    if operation not in OPERATIONS:
        raise StepFailed(UNKNOWN_OPERATION)
    return operation


def path_of(ctx: StepContext, name: str, index: int, missing: str = NO_PATH) -> str:
    path = ctx.text(name, index)
    if not path:
        raise StepFailed(missing)
    # a line break would end the server's command; what stands at 0x80-0x9F is a letter of an older server (_read)
    if any(sign < " " or sign == "\x7f" for sign in path):
        raise StepFailed(BAD_PATH)
    return path


def with_download(ctx: StepContext, item: dict[str, Any], stream: Any, name: str, into: str) -> dict[str, Any]:
    """The item with a download, read from the service as the run's files take it."""
    return {**item, "binary": {**(item.get("binary") or {}), into: ctx.save(stream, name, "application/octet-stream")}}


def modified(text_or_seconds: Any) -> str:
    """When a file changed, in one form for every service: 2026-11-29T08:00:00Z (UTC); "" when unknown."""
    try:
        if isinstance(text_or_seconds, datetime.datetime):
            moment = text_or_seconds
        elif isinstance(text_or_seconds, int | float):
            moment = datetime.datetime.fromtimestamp(text_or_seconds, datetime.UTC) if text_or_seconds else None
        else:  # FTP's MLSD: YYYYMMDDHHMMSS[.sss], UTC
            moment = datetime.datetime.strptime(str(text_or_seconds)[:14], "%Y%m%d%H%M%S").replace(tzinfo=datetime.UTC)
    except (ValueError, OverflowError, OSError):
        return ""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else ""


def entry(name: str, kind: str = "", size: int = 0, changed: str = "") -> dict[str, Any]:
    return {"json": {"name": name, "type": kind, "size": size, "modified": changed}}


def counted(entries: Iterable[Found], size: Callable[[Found], int]) -> Iterator[Found]:
    """The entries of a folder, one at a time, and an end to those of a server that knows none; `size`: the characters one
    takes."""
    left = MOST_LISTED
    for number, one in enumerate(entries):
        left -= size(one)
        if number >= MOST_ENTRIES or left < 0:
            raise StepFailed(TOO_MANY, count=MOST_ENTRIES)
        yield one


@contextlib.contextmanager
def whole_or_none(held: Held, take_back: Callable[[], Any]) -> Iterator[None]:
    """An upload that was begun and fails (Cancel, the run's time, a full disk) is taken back: half of a file under its
    final name is taken for a whole one by whoever waits for it (audit of 24. 12. 2026). `take_back` may give the
    server's own word on a connection that only broke."""
    try:
        with held.taking_back():
            yield
    except BaseException as failed:
        why = None
        with held.longer(), contextlib.suppress(Exception):
            why = take_back()
        if isinstance(failed, OSError) and isinstance(why, Exception):
            raise why from None
        raise


# --- FTP and FTPS -----------------------------------------------------------------------------------

def _wired(text: str) -> str:
    """A text as the client sends it: UTF-8, each byte as one character (its encoding is Latin-1)."""
    return text.encode("utf-8", "replace").decode("latin-1")


def _read(raw: str) -> str:
    """What the server wrote, each byte as one character: UTF-8, or Latin-1 when it is none (an older server's names)."""
    try:
        return raw.encode("latin-1").decode("utf-8")
    except UnicodeDecodeError:
        return raw


class _Client:
    """ftplib's client as the step needs it: each connection is held, the port of a data connection is checked
    (`check`) before it connects, and the server's answers and listings have an end. It reads and writes bytes as
    characters (`encoding` Latin-1), so one name that is no UTF-8 does not break a whole folder's list."""

    held: Held
    check: Callable[[int], Any]
    _replies = 0

    @property
    def sock(self) -> Any:
        return self.__dict__.get("sock")

    @sock.setter
    def sock(self, made: Any) -> None:
        self.__dict__["sock"] = made and self.held.add(made)

    def makepasv(self) -> tuple[str, int]:
        host, port = super().makepasv()  # type: ignore[misc]
        self.check(port)
        return host, port

    def ntransfercmd(self, cmd: str, rest: Any = None) -> tuple[Any, int | None]:
        data, size = super().ntransfercmd(cmd, rest)  # type: ignore[misc]
        return self.held.add(data, first=True), size

    def getline(self) -> str:
        self._replies += 1
        if self._replies > MOST_REPLIES:
            raise ftplib.error_proto("the server's answers do not end")
        return super().getline()  # type: ignore[misc]

    def getmultiline(self) -> str:
        return _read(super().getmultiline())  # type: ignore[misc]

    def retrlines(self, cmd: str, callback: Any = None) -> str:
        left = [MOST_ENTRIES + 3, MOST_LISTED]  # 3: the folder itself and the one above it

        def line(text: str) -> None:
            left[0] -= 1
            left[1] -= len(text)
            if min(left) < 0:
                raise StepFailed(TOO_MANY, count=MOST_ENTRIES)
            callback(text)

        return super().retrlines(cmd, line)  # type: ignore[misc]


class _Ftp(_Client, ftplib.FTP):
    pass


class _FtpTls(_Client, ftplib.FTP_TLS):
    pass


def _ftp(ctx: Any, values: dict[str, str], held: Held) -> Any:
    tls = values.get("security") == "tls"
    port = port_of(values, 21)
    pinned = address(ctx, values["host"], port)
    client: Any = _FtpTls(context=held.tls(), encoding="latin-1") if tls else _Ftp(encoding="latin-1")
    client.held = held
    client.check = lambda data_port: address(ctx, values["host"], data_port, resolved=pinned)
    client.connect(pinned, port, timeout=seconds_left(ctx))
    client.host = values["host"]  # TLS checks the name, the connection went to the checked address
    client.login(_wired(values.get("user", "")), _wired(values.get("password", "")))
    if tls:
        client.prot_p()
    return client


def _by_name(path: str, do: Callable[[str], Found]) -> Found:
    """`do` with the path in UTF-8; when the server knows none of that name, as an older one wrote it (_read)."""
    try:
        return do(_wired(path))
    except ftplib.error_perm as refused:
        if path.isascii() or max(path) > "\xff":  # written alike in both, or no name in Latin-1
            raise
        try:
            return do(path)
        except ftplib.error_perm:  # its first word may say more than that there is no such file
            raise refused from None


def _listed(client: Any, raw_path: str) -> list[Any]:
    try:
        return [entry(_read(name), "folder" if facts.get("type", "").lower() == "dir" else "file",
                      whole(facts.get("size"), 0, 2**62) or 0, modified(facts.get("modify", "")))
                for name, facts in client.mlsd(raw_path)
                if name not in (".", "..") and facts.get("type", "").lower() not in ("cdir", "pdir")]
    except ftplib.error_perm:  # an older server: the names only
        return [entry(_read(name).rsplit("/", 1)[-1]) for name in client.nlst(raw_path)]


def _downloaded(client: Any, ctx: StepContext, item: dict[str, Any], path: str, into: str) -> dict[str, Any]:
    client.voidcmd("TYPE I")  # as it is: a server starts in ASCII, where each line break of a picture became two
    with _by_name(path, lambda raw: client.transfercmd(f"RETR {raw}")) as data, data.makefile("rb") as stream:
        made = with_download(ctx, item, stream, path.rsplit("/", 1)[-1] or "file", into)
        if isinstance(data, ssl.SSLSocket):
            data.unwrap()
    client.voidresp()
    return made


def _uploaded(client: Any, ctx: StepContext, item: dict[str, Any], path: str, file: str, held: Held) -> None:
    answered = False  # the server's word on the transfer was read, whatever it was

    def take_back() -> ftplib.Error | None:
        why = None
        if not answered:
            try:
                client.voidresp()
            except ftplib.Error as said:
                why = said
        with contextlib.suppress(ftplib.Error, OSError, EOFError):
            client.delete(_wired(path))
        return why

    with ctx.open(item, file)[1] as opened:
        client.voidcmd("TYPE I")
        data = client.transfercmd(f"STOR {_wired(path)}")  # refused here, nothing of it is there
        with whole_or_none(held, take_back):
            with data:
                try:
                    source = Watched(opened, ctx)
                    while piece := source.read(2**16):
                        data.sendall(piece)
                    if isinstance(data, ssl.SSLSocket):
                        with contextlib.suppress(OSError):  # many servers do not answer it; the next line says how it went
                            data.unwrap()
                except BaseException:
                    held.drop(data)
                    raise
            answered = True
            client.voidresp()


def _over_ftp(values: Any, ctx: Any, item: dict[str, Any], operation: str, path: str, new_path: str, file: str,
              into: str) -> list[Any]:
    with connected(ctx, values, (ftplib.Error, OSError, EOFError, ValueError)) as held:
        client = _ftp(ctx, values, held)
        given = [item]
        if operation == "list":
            given = _by_name(path, lambda raw: _listed(client, raw))
        elif operation == "download":
            given = [_downloaded(client, ctx, item, path, into)]
        elif operation == "upload":
            _uploaded(client, ctx, item, path, file, held)
        elif operation == "rename":
            _by_name(path, lambda raw: client.rename(raw, _wired(new_path)))
        elif operation == "delete":
            _by_name(path, client.delete)
        with contextlib.suppress(ftplib.Error, OSError, EOFError):  # it is done: the goodbye is only polite
            client.sock.settimeout(GOODBYE_SECONDS)
            client.quit()
        return given


# --- SFTP -------------------------------------------------------------------------------------------

class _Ahead:
    """A file read with its next AHEAD bytes asked for at once: each 32 KB waited for its own way there and back, half a
    megabyte a second over 20 ms."""

    def __init__(self, remote: paramiko.SFTPFile) -> None:
        self.remote, self.asked, self.given = remote, 0, 0
        try:
            self.size = int(remote.stat().st_size or 0)
        except OSError:
            self.size = 0

    def read(self, size: int) -> bytes:
        found = bytearray()
        while len(found) < size:
            if self.given >= self.asked and self.asked < self.size:
                self.asked = min(self.size, self.asked + AHEAD)
                self.remote.prefetch(self.asked)
            part = self.remote.read(min(size - len(found), max(self.asked - self.given, 2**15)))
            if not part:
                break
            self.given += len(part)
            found += part
        return bytes(found)


def _is_folder(client: paramiko.SFTPClient, folder: str, one: paramiko.SFTPAttributes) -> bool:
    if stat.S_ISLNK(one.st_mode or 0):  # what it leads to
        with contextlib.suppress(OSError):
            return stat.S_ISDIR(client.stat(f"{folder.rstrip('/')}/{one.filename}").st_mode or 0)
    return stat.S_ISDIR(one.st_mode or 0)


def _over_sftp(values: Any, ctx: Any, item: dict[str, Any], operation: str, path: str, new_path: str, file: str,
               into: str) -> list[Any]:
    with connected(ctx, values, (paramiko.SSHException, OSError, EOFError)) as held:
        transport = ssh_connect(ctx, values, held)
        try:
            client = paramiko.SFTPClient.from_transport(transport)
            client.get_channel().settimeout(seconds_left(ctx))
            if operation == "list":
                try:
                    found = list(counted(client.listdir_iter(path), lambda one: len(one.filename) + len(one.longname)))
                except UnicodeDecodeError as error:
                    raise StepFailed(NOT_UTF8, name=cut(_read(error.object.decode("latin-1")), 200)) from None
                return [entry(one.filename, "folder" if _is_folder(client, path, one) else "file",
                              int(one.st_size or 0), modified(int(one.st_mtime or 0))) for one in found]
            if operation == "download":
                with client.open(path, "rb") as remote:
                    return [with_download(ctx, item, _Ahead(remote), path.rsplit("/", 1)[-1] or "file", into)]
            if operation == "upload":
                with ctx.open(item, file)[1] as opened:
                    _sent(client, Watched(opened, ctx), path, held)
            elif operation == "rename":
                client.rename(path, new_path)
            elif operation == "delete":
                client.remove(path)
            return [item]
        finally:
            transport.close()


def _sent(client: paramiko.SFTPClient, source: Watched, path: str, held: Held) -> None:
    remote = client.file(path, "wb")  # refused here, nothing of it is there
    with whole_or_none(held, lambda: client.remove(path)):
        size, piece, quick, since = 0, source.read(2**15), False, time.monotonic()
        with remote:
            while piece:
                following = source.read(2**15)
                size += len(piece)
                # Each MB waits for its answers, unless the line is quick: a slow one is free again in time to take back what
                # was begun. The last piece waits for all of them.
                remote.set_pipelined(bool(following and (quick or size % 2**20)))
                remote.write(piece)
                if not size % 2**20:
                    quick, since = time.monotonic() - since < QUICK_MB, time.monotonic()
                piece = following
        kept = None  # taken at once by whoever waited for it, or a folder nobody may look into: every piece was confirmed
        with contextlib.suppress(OSError):
            kept = client.stat(path).st_size
        if kept not in (None, size):
            raise OSError("the server did not keep the whole file")


class Ftp(NodeType):
    type = "ftp"
    section = "servers"
    label = N_("FTP")
    description = N_("Lists, downloads, uploads, renames and deletes files over FTP, FTPS or SFTP.")
    group = "action"
    credential_slots = [{"name": "server", "label": N_("Server"), "types": ["ftp", "ssh"]}]
    params = FILE_PARAMS

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("server")
        operation = operation_of(ctx, index)
        path = path_of(ctx, "path", index)
        new_path = path_of(ctx, "new_path", index, NO_NEW_PATH) if operation == "rename" else ""
        over = _over_sftp if values.kind == "ssh" else _over_ftp
        return {"main": over(values, ctx, item, operation, path, new_path, ctx.text("file", index, "data"),
                             ctx.text("into", index, "data"))}


STEPS: tuple[type[NodeType], ...] = (Ftp,)
