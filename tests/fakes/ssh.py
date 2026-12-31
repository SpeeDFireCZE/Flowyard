# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small SSH server for the tests (plan 22): a password or a key, SFTP over a folder, and commands that
echo (`echo …`), fail (`fail`), wait (`sleep`) or print 1.5 MB (`big`)."""
from __future__ import annotations

import os
import socket
import threading
import time
from pathlib import Path

import paramiko

USER, PASSWORD = "ada", "pa55"


def _host_key() -> paramiko.PKey:
    return paramiko.RSAKey.generate(2048)


class _Server(paramiko.ServerInterface):
    def __init__(self, client_key: paramiko.PKey | None) -> None:
        self.client_key = client_key
        self.command: bytes | None = None
        self.ready = threading.Event()

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL if (username, password) == (USER, PASSWORD) else paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        ok = self.client_key is not None and username == USER and key.get_base64() == self.client_key.get_base64()
        return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password,publickey"

    def check_channel_exec_request(self, channel, command):
        self.command = command
        self.ready.set()
        return True

    def check_channel_subsystem_request(self, channel, name):
        return super().check_channel_subsystem_request(channel, name)


class _Handle(paramiko.SFTPHandle):
    most: int | None = None  # bytes a file may have: the disk is full then

    def stat(self):
        return paramiko.SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))

    def write(self, offset, data):
        if self.most is not None and offset + len(data) > self.most:
            return paramiko.SFTP_FAILURE
        return super().write(offset, data)


class _Files(paramiko.SFTPServerInterface):
    root: Path = Path("/nonexistent")
    most: int | None = None

    def _real(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    def list_folder(self, path):
        found = []
        for entry in sorted(self._real(path).iterdir()):
            attrs = paramiko.SFTPAttributes.from_stat(entry.stat())
            attrs.filename = entry.name
            found.append(attrs)
        return found

    def stat(self, path):
        return paramiko.SFTPAttributes.from_stat(self._real(path).stat())

    lstat = stat

    def open(self, path, flags, attr):
        real = self._real(path)
        mode = "rb" if not (flags & (os.O_WRONLY | os.O_RDWR)) else "wb"
        handle = _Handle(flags)
        opened = open(real, mode)
        handle.most = self.most
        handle.readfile = opened
        handle.writefile = opened
        return handle

    def remove(self, path):
        self._real(path).unlink()
        return paramiko.SFTP_OK

    def rename(self, oldpath, newpath):
        self._real(oldpath).rename(self._real(newpath))
        return paramiko.SFTP_OK


class SshServer:
    """Listens on 127.0.0.1; `root` is the folder SFTP serves; `host_key` its key."""

    def __init__(self, root: Path, client_key: paramiko.PKey | None = None) -> None:
        self.root, self.client_key, self.most = root, client_key, None
        self.host_key = _host_key()
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(20)
        self.port = self.listener.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def fingerprint(self) -> str:
        import base64
        import hashlib

        return "SHA256:" + base64.b64encode(hashlib.sha256(self.host_key.asbytes()).digest()).decode().rstrip("=")

    def _accept(self) -> None:
        while self.running:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        transport = paramiko.Transport(client)
        transport.add_server_key(self.host_key)
        _Files.root, _Files.most = self.root, self.most
        transport.set_subsystem_handler("sftp", paramiko.SFTPServer, _Files)
        server = _Server(self.client_key)
        try:
            transport.start_server(server=server)
        except (paramiko.SSHException, EOFError, OSError):
            return
        channel = transport.accept(20)
        if channel is None:
            return
        if server.ready.wait(2) and server.command is not None:
            command = server.command.decode()
            if command.startswith("echo "):
                channel.sendall(command[5:].encode() + b"\n")
                channel.send_exit_status(0)
            elif command.startswith("printf "):
                channel.sendall(command[7:].encode().decode("unicode_escape").encode())
                channel.send_exit_status(0)
            elif command == "fail":
                channel.sendall_stderr(b"it failed\n")
                channel.send_exit_status(3)
            elif command == "sleep":
                time.sleep(30)
            elif command == "big":  # more than the step keeps
                channel.sendall(b"x" * (3 * 2**19))
                channel.send_exit_status(0)
            channel.close()
        else:
            while transport.is_active():
                time.sleep(0.05)

    def stop(self) -> None:
        self.running = False
        self.listener.close()
