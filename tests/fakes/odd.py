# SPDX-License-Identifier: AGPL-3.0-or-later
"""Servers that answer as no honest one does (audit of 24. 12. 2026): `listening` hands each connection to a function, which
may be silent, send a byte now and then, or never end. Of FTP, SMTP, SSH, SMB and MySQL there is just enough to be asked."""
from __future__ import annotations

import socket
import struct
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from typing import Any

import paramiko
from smbprotocol.connection import Commands, SMB2HeaderResponse, SMB2NegotiateResponse

from tests.fakes.ssh import PASSWORD

Serve = Callable[[socket.socket], Any]


@contextmanager
def listening(serve: Serve) -> Iterator[int]:
    """The port of a server on this machine; `serve` has a connection for itself, which ends when it returns."""
    listener = socket.create_server(("127.0.0.1", 0), backlog=20)

    def one(connection: socket.socket) -> None:
        with connection:
            try:
                serve(connection)
            except (OSError, EOFError, paramiko.SSHException):
                return  # the other side is gone

    def take() -> None:
        while True:
            try:
                connection, _address = listener.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(connection,), daemon=True).start()

    threading.Thread(target=take, daemon=True).start()
    try:
        yield listener.getsockname()[1]
    finally:
        listener.close()


def silent(connection: socket.socket) -> None:
    """Not a word, until the other side is gone."""
    while connection.recv(65536):
        pass


def dripping(first: bytes, more: bytes) -> Serve:
    """`first`, then `more` each fifth of a second: always something, never the end."""
    def serve(connection: socket.socket) -> None:
        connection.sendall(first)
        while True:
            connection.sendall(more)
            time.sleep(0.2)
    return serve


def endless(connection: socket.socket, line: bytes) -> None:
    block = line * 2000
    while True:
        connection.sendall(block)


def ftp(folder: Serve = silent, *, replies: Serve | None = None, moved: list[str] | None = None,
        takes: Callable[[socket.socket], str] | None = None) -> Serve:
    """An FTP server: `folder` sends a listing over the data connection, `replies` says something odd after the greeting,
    `takes` reads a file and gives the server's word on it."""
    def serve(connection: socket.socket) -> None:
        def say(line: str) -> None:
            connection.sendall(line.encode("latin-1") + b"\r\n")

        say("220 hello")
        if replies:
            replies(connection)
        data = None
        for raw in connection.makefile("rb"):
            verb = raw.split()[0].upper().decode("latin-1") if raw.split() else ""
            if verb == "USER":
                say("331 password")
            elif verb == "PASS":
                say("230 in")
            elif verb == "PASV":
                data = socket.create_server(("127.0.0.1", 0))
                high, low = divmod(data.getsockname()[1], 256)
                say(f"227 Entering Passive Mode (127,0,0,1,{high},{low})")
            elif verb in ("MLSD", "NLST") and data:
                say("150 here it comes")
                with data, data.accept()[0] as made:
                    folder(made)
                say("226 done")
            elif verb == "STOR" and data and takes:
                say("150 go on")
                with data, data.accept()[0] as made:
                    word = takes(made)
                say(word)
            elif verb == "QUIT":
                say("221 bye")
                return
            else:
                if moved is not None and verb in ("RNFR", "RNTO", "DELE"):
                    moved.append(raw.decode("latin-1").strip())
                say("350 go on" if verb == "RNFR" else "200 ok")
    return serve


@contextmanager
def full(*ways: str) -> Iterator[int]:
    """A port of this machine's addresses `ways` that takes no connection and refuses none: its queue is full."""
    with ExitStack() as open_:
        port = 0
        for way in ways:
            family = socket.AF_INET6 if ":" in way else socket.AF_INET
            door = open_.enter_context(socket.socket(family))
            door.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            door.bind((way, port))
            door.listen(0)
            port = door.getsockname()[1]
            for _ in range(4):
                waiting = open_.enter_context(socket.socket(family))
                waiting.setblocking(False)
                waiting.connect_ex((way, port))
        time.sleep(0.2)
        yield port


def mysql(answer: Callable[[str], None]) -> Serve:
    """A MySQL server that lets anybody in; `answer` hears each query, and takes its time, before "ok" is said to it."""
    def serve(connection: socket.socket) -> None:
        lines = connection.makefile("rb")

        def say(payload: bytes, number: int) -> None:
            connection.sendall(struct.pack("<I", len(payload))[:3] + bytes([number]) + payload)

        def heard() -> tuple[int, bytes]:
            head = lines.read(4)
            return (head[3], lines.read(int.from_bytes(head[:3], "little"))) if len(head) == 4 else (0, b"\x01")

        able = 0x8A209  # the protocol of 4.1, transactions, a password of twenty signs, the way of the sign-in by its name
        say(b"\x0a8.0.36\0" + struct.pack("<I", 7) + b"abcdefgh\0" + struct.pack("<H", able & 0xFFFF) + b"\x2d\2\0"
            + struct.pack("<H", able >> 16) + b"\x15" + bytes(10) + b"ijklmnopqrst\0mysql_native_password\0", 0)
        number, _signs_in = heard()
        say(OK, number + 1)
        while (asked := heard())[1][:1] != b"\x01":
            answer(asked[1][1:].decode())
            say(OK, asked[0] + 1)
    return serve


OK = b"\0\5\0\2\0\0\0"  # of MySQL: five rows changed


def smtp(*, hello: Serve | None = None, goodbye: str = "221 bye", taken: list[bytes] | None = None) -> Serve:
    """A mail server: `hello` says something odd to EHLO, `goodbye` answers QUIT, `taken` collects the letters."""
    def serve(connection: socket.socket) -> None:
        def say(line: str) -> None:
            connection.sendall(line.encode() + b"\r\n")

        say("220 fake")
        lines = connection.makefile("rb")
        for raw in lines:
            verb = raw.split()[0].upper()
            if verb == b"EHLO":
                if hello:
                    hello(connection)
                say("250 ok")
            elif verb == b"DATA":
                say("354 go on")
                letter = b""
                while (line := lines.readline()) not in (b".\r\n", b""):
                    letter += line
                if taken is not None:
                    taken.append(letter)
                say("250 queued")
            elif verb == b"QUIT":
                say(goodbye)
                return
            else:
                say("250 ok")
    return serve


HOST_KEY = paramiko.RSAKey.generate(2048)


def ssh(command: Callable[[paramiko.Channel], Any] | None = None, *, channels: bool = True, answers: bool = True) -> Serve:
    """An SSH server that lets anybody with the password in; `command` has the channel of a command. `channels` off: it opens
    none; `answers` off: a command or SFTP asked for is never taken."""
    class Server(paramiko.ServerInterface):
        def __init__(self) -> None:
            self.asked = threading.Event()

        def check_auth_password(self, username: str, password: str) -> int:
            return paramiko.AUTH_SUCCESSFUL if password == PASSWORD else paramiko.AUTH_FAILED

        def get_allowed_auths(self, username: str) -> str:
            return "password"

        def check_channel_request(self, kind: str, chanid: int) -> int:
            if not channels:
                time.sleep(20)
            return paramiko.OPEN_SUCCEEDED

        def check_channel_exec_request(self, channel: Any, asked: bytes) -> bool:
            if not answers:
                time.sleep(20)
            self.asked.set()
            return True

        def check_channel_subsystem_request(self, channel: Any, name: str) -> bool:
            if not answers:
                time.sleep(20)
            return True

    def serve(connection: socket.socket) -> None:
        transport = paramiko.Transport(connection)
        transport.add_server_key(HOST_KEY)
        server = Server()
        transport.start_server(server=server)
        channel = transport.accept(20)
        try:
            if channel is not None and server.asked.wait(20) and command:
                command(channel)
                channel.close()
                time.sleep(0.3)  # what it sent is on its way
        finally:
            transport.close()
    return serve


def _frame(connection: socket.socket) -> bytes | None:
    def exactly(size: int) -> bytes | None:
        found = b""
        while len(found) < size:
            part = connection.recv(size - len(found))
            if not part:
                return None
            found += part
        return found

    head = exactly(4)
    return head and exactly(struct.unpack(">L", head)[0])


def smb_answer(connection: socket.socket, asked: bytes, body: Any, status: int = 0, session: int = 0) -> None:
    header = SMB2HeaderResponse()
    header["command"] = struct.unpack("<H", asked[12:14])[0]
    header["status"], header["credit_response"], header["session_id"] = status, 32, session
    header["message_id"] = struct.unpack("<Q", asked[24:32])[0]
    header["flags"].set_value(1)
    header["data"] = body
    raw = header.pack()
    connection.sendall(struct.pack(">L", len(raw)) + raw)


def smb(after: Callable[[socket.socket, bytes, int], Any]) -> Serve:
    """An SMB server that agrees on a version (2.1) and hands every other question to `after`."""
    def serve(connection: socket.socket) -> None:
        while (asked := _frame(connection)) is not None:
            command = struct.unpack("<H", asked[12:14])[0]
            if command != Commands.SMB2_NEGOTIATE:
                after(connection, asked, command)
                continue
            body = SMB2NegotiateResponse()
            body["security_mode"], body["dialect_revision"], body["server_guid"] = 1, 0x0210, uuid.uuid4()
            body["max_transact_size"] = body["max_read_size"] = body["max_write_size"] = 65536
            smb_answer(connection, asked, body)
    return serve


class Proxy:
    """A way to another server that can fall silent: once `mute` is set not a byte goes either way, and nobody hangs up.
    `speed`: the bytes a second it lets through to that server."""

    def __init__(self, host: str, port: int, speed: int = 0) -> None:
        self.far, self.mute, self.speed = (host, port), threading.Event(), speed

    def __call__(self, connection: socket.socket) -> None:
        with socket.create_connection(self.far) as far:
            threading.Thread(target=self._pass, args=(far, connection), daemon=True).start()
            self._pass(connection, far, self.speed)
            with suppress(OSError):  # closed alone it stays for as long as the other thread reads it, and its server with it
                far.shutdown(socket.SHUT_RDWR)

    def _pass(self, one: socket.socket, other: socket.socket, speed: int = 0) -> None:
        try:
            while data := one.recv(65536):
                if speed:
                    time.sleep(len(data) / speed)
                if not self.mute.is_set():
                    other.sendall(data)
        except OSError:
            return
