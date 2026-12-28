# SPDX-License-Identifier: AGPL-3.0-or-later
"""The connections of the steps FTP, SSH, SMB, the databases and Send email (audit of 24. 12. 2026, area A7): a server that is
silent, says a word now and then or never ends keeps no worker past the run's time and Cancel and fills no memory; what it
gives is taken as it is, whole or not at all."""
from __future__ import annotations

import contextlib
import io
import socket
import ssl
import struct
import threading
import time

import paramiko
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa, x25519

from flowyard import nodes
from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.net import held
from flowyard.nodes.base import TRANSFER_TOO_LONG
from flowyard.nodes.services import FAILED, ftp, smb, sql, ssh, sshconnect
from tests._engine import MemoryFiles, context, definition, edge, node
from tests._speed import slower
from tests.conftest import _pg_host, _pg_user, needs_pg, pg_password
from tests.fakes import odd, tls
from tests.fakes.ssh import PASSWORD, USER, SshServer
from tests.test_ftp_step import folder, ftp_server, sftp_server  # noqa: F401 - the fixtures

LOCAL = {"host": "127.0.0.1", "user": USER, "password": PASSWORD}
CREDENTIALS = {"ftp": {"security": "none"}, "ssh": {"host_key": ""}, "smb": {"share": "docs"},
               "smtp": {"security": "none", "from": "Flowyard <me@example.com>"},
               "mysql": {"database": "d", "ssl": "disabled"}, "postgres": {"database": "postgres", "ssl": "disable"}}
STEP = {"ftp": ("ftp", {"operation": "list", "path": "/in"}), "ssh": ("ssh", {"command": "x"}),
        "smb": ("smb", {"operation": "list", "path": "in"}), "mysql": ("mysql", {"query": "SELECT 1"}),
        "postgres": ("postgres", {"query": "SELECT 1"}),
        "smtp": ("sendEmail", {"to": "ada@example.com", "subject": "Hi", "text": "Hello"})}


def run(kind, port, params=None, *, step=None, items=None, files=None, seconds=30.0, extra=None, settings=None, **more):
    """One step over a credential of `kind` for a server of this machine: how the run ended, its record and its files."""
    type_, own = STEP[kind]
    type_ = step or type_
    values = Values({**LOCAL, **CREDENTIALS[kind], "port": str(port), **(extra or {})}, ["127.0.0.1"], kind, "Mine")
    slot = nodes.REGISTRY[type_].credential_slots[0]["name"]
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("s", type_, "Step", own if params is None else params, 200, settings=settings),
                            credentials={slot: 4}, type_version=nodes.REGISTRY[type_].type_version)], [edge("m", "s")])
    files, records = files or MemoryFiles(), []
    outcome = walk.run(flow, start_node_id="m", first_items=items or [{"json": {}}],
                       context=context(credential=lambda _id: values, files=files, deadline=time.monotonic() + seconds,
                                       **{"allowed_hosts": ["127.0.0.1"], **more}), on_step=records.append)
    return outcome, records[-1], files


def in_time(patience, *args, **kwargs):
    """`run` in a thread, as a worker's: a step that stays past `patience` seconds fails the test, it does not stop it."""
    found = []
    threading.Thread(target=lambda: found.append(run(*args, **kwargs)), daemon=True).start()
    ends = time.monotonic() + patience
    while not found and time.monotonic() < ends:
        time.sleep(0.05)
    assert found, "the step still runs"
    return found[0]


def main(record):
    assert record.error is None, record.error
    return [one["json"] for one in record.outputs["main"]]


# --- a server that keeps the step waiting -----------------------------------------------------------------------------

def _entries(connection):
    odd.dripping(b"", b"type=file;size=1;modify=20260101000000; a.txt\r\n")(connection)


def _yes(channel):
    while True:
        channel.sendall(b"y\n" * 16384)


WAITING = {
    "FTP, not a word": ("ftp", odd.silent),
    "FTP, a greeting without end": ("ftp", odd.dripping(b"220-hello\r\n", b"220-and\r\n")),
    "FTP, a line of the folder now and then": ("ftp", odd.ftp(_entries)),
    "SSH, not a word": ("ssh", odd.silent),
    "SSH, a banner without end": ("ssh", odd.dripping(b"", b"hello\r\n")),
    "SSH, a channel never opened": ("ssh", odd.ssh(channels=False)),
    "SSH, a command never taken": ("ssh", odd.ssh(answers=False)),
    "SSH, a command that prints for ever": ("ssh", odd.ssh(_yes)),
    "SMB, not a word": ("smb", odd.silent),
    "SMB, silent once it is asked to sign in": ("smb", odd.smb(lambda *_asked: None)),
    "SMTP, not a word": ("smtp", odd.silent),
    "SMTP, a line now and then": ("smtp", odd.smtp(hello=odd.dripping(b"", b"250-more\r\n"))),
    "MySQL, not a word": ("mysql", odd.silent),
    "MySQL, a byte now and then": ("mysql", odd.dripping(struct.pack("<I", 200)[:3] + b"\0\n", b"8")),
    "PostgreSQL, not a word": ("postgres", odd.silent),
}


@pytest.mark.parametrize("what", list(WAITING))
def test_a_step_ends_with_its_run_whatever_the_server_does(what):
    """Each of them waited for its next answer anew: a server that said something now and then kept the worker for good."""
    kind, serve = WAITING[what]
    with odd.listening(serve) as port:
        outcome, record, _files = in_time(6, kind, port, seconds=1.0)
    assert outcome.status in ("error", "timeout"), record.error
    assert record.error["message"] in (TRANSFER_TOO_LONG, ssh.TOO_LONG, sql.TOO_LONG, ftp.TOO_MANY), record.error


@pytest.mark.parametrize("what", ["FTP, a line of the folder now and then", "SSH, a command never taken",
                                  "SMB, silent once it is asked to sign in", "SMTP, a line now and then",
                                  "MySQL, a byte now and then"])
def test_cancel_ends_a_step_that_waits(what):
    kind, serve = WAITING[what]
    cancel = time.monotonic() + 0.5
    with odd.listening(serve) as port:
        outcome, _record, _files = in_time(6, kind, port, cancelled=lambda: time.monotonic() > cancel)
    assert outcome.status == "canceled"


@needs_pg
def test_a_query_whose_server_falls_silent_ends_with_the_run():
    way = odd.Proxy(_pg_host(), 5432)
    with odd.listening(way) as port:
        account = {"user": _pg_user(), "password": pg_password()}
        assert main(run("postgres", port, {"query": "SELECT 1 AS one"}, extra=account)[1]) == [{"one": 1}]
        threading.Timer(0.7, way.mute.set).start()
        outcome, record, _files = in_time(8, "postgres", port, {"query": "SELECT pg_sleep(2)"}, extra=account, seconds=1.5)
    assert outcome.status in ("error", "timeout") and record.error["message"] == sql.TOO_LONG


# --- a server that sends more than anybody asked for ------------------------------------------------------------------

def _listing(connection):
    odd.endless(connection, b"type=file;size=1;modify=20260101000000; file.txt\r\n")


@pytest.mark.parametrize(("kind", "serve", "said"), [
    ("ftp", odd.ftp(_listing), ftp.TOO_MANY),
    ("ftp", odd.ftp(_listing, replies=lambda connection: odd.endless(connection, b"220-more\r\n")), FAILED),
    ("smtp", odd.smtp(hello=lambda connection: odd.endless(connection, b"250-" + b"x" * 500 + b"\r\n")), FAILED),
    ("smb", lambda connection: (connection.sendall(struct.pack(">L", 2**32 - 1)), odd.silent(connection)), FAILED)])
def test_an_answer_without_end_is_left_and_fills_nothing(monkeypatch, kind, serve, said):
    """A listing took all the memory there was; four bytes of an SMB server took four gigabytes at once."""
    monkeypatch.setattr(ftp, "MOST_ENTRIES", 20_000)
    with odd.listening(serve) as port:
        outcome, record, _files = in_time(15, kind, port)
    assert outcome.status == "error" and record.error["message"] == said, record.error


def test_a_folder_of_a_server_that_knows_no_end_of_it_over_sftp(monkeypatch):
    """SFTP gives a folder in parts, and the server says when there is none left."""
    monkeypatch.setattr(ftp, "MOST_ENTRIES", 5)
    assert list(ftp.counted(range(5), lambda _one: 1)) == list(range(5))
    with pytest.raises(walk.StepFailed) as many:
        list(ftp.counted(iter(int, 1), lambda _one: 1))
    assert many.value.message == ftp.TOO_MANY
    monkeypatch.setattr(ftp, "MOST_LISTED", 100)
    with pytest.raises(walk.StepFailed):
        list(ftp.counted(["x" * 60, "y" * 60], len))


# --- FTP --------------------------------------------------------------------------------------------------------------

EVERY_BYTE = bytes(range(256)) * 1000 + b"\r\n\n\r"


@pytest.mark.parametrize("kind", ["ftp", "ssh"])
def test_a_file_comes_and_goes_byte_for_byte(kind, folder, request):  # noqa: F811
    """FTP starts in ASCII: a server on Windows made two bytes of each line break of a picture, or one of two."""
    port = request.getfixturevalue("ftp_server") if kind == "ftp" else request.getfixturevalue("sftp_server").port
    (folder / "in" / "picture.png").write_bytes(EVERY_BYTE)
    over = {"step": "ftp"}
    _outcome, record, files = run(kind, port, {"operation": "download", "path": "/in/picture.png", "into": "data"}, **over)
    assert record.error is None and list(files.files.values()) == [EVERY_BYTE]
    ref = files.save(io.BytesIO(EVERY_BYTE), "p.png", "image/png")
    run(kind, port, {"operation": "upload", "path": "/in/copy.png", "file": "data"}, files=files, **over,
        items=[{"json": {}, "binary": {"data": ref.to_json()}}])
    assert (folder / "in" / "copy.png").read_bytes() == EVERY_BYTE


def test_a_file_is_asked_for_as_it_is():
    """pyftpdlib gives the same bytes either way; an ASCII transfer is what every server starts with."""
    said = []

    def serve(connection):
        connection.sendall(b"220 hi\r\n")
        for raw in connection.makefile("rb"):
            said.append(raw.split()[0].decode())
            connection.sendall({"USER": b"331 x", "TYPE": b"200 ok", "PASV": b"500 no"}.get(said[-1], b"230 ok") + b"\r\n")

    with odd.listening(serve) as port:
        run("ftp", port, {"operation": "download", "path": "/a.bin"})
    assert said[:3] == ["USER", "PASS", "TYPE"]


class _Endless(io.RawIOBase):
    """A file of the run that goes on until the run is cancelled."""

    def __init__(self, sent):
        self.sent = sent

    def read(self, size=-1):
        self.sent.append(min(size, 2**16) if size > 0 else 2**16)
        return b"x" * self.sent[-1]


@pytest.mark.parametrize("kind", ["ftp", "ssh"])
def test_an_upload_that_is_cut_leaves_no_half_of_a_file(kind, folder, request):  # noqa: F811
    port = request.getfixturevalue("ftp_server") if kind == "ftp" else request.getfixturevalue("sftp_server").port
    sent = []
    files = MemoryFiles()
    ref = files.save(io.BytesIO(b"x"), "big.csv", "text/csv")
    files.open = lambda _ref: _Endless(sent)
    outcome, record, _files = in_time(15, kind, port, {"operation": "upload", "path": "/in/big.csv", "file": "data"}, step="ftp",
                                      items=[{"json": {}, "binary": {"data": ref.to_json()}}], files=files,
                                      cancelled=lambda: sum(sent) > 2**20)
    assert outcome.status == "canceled" and record.error["message"] == TRANSFER_TOO_LONG
    assert sorted(one.name for one in (folder / "in").iterdir()) == ["a.txt", "b.csv"]


def _upload(port, size, kind="ftp", **more):
    files = MemoryFiles()
    ref = files.save(io.BytesIO(b"x" * size), "big.csv", "text/csv")
    return in_time(15, kind, port, {"operation": "upload", "path": "/in/big.csv", "file": "data"}, step="ftp", files=files,
                   items=[{"json": {}, "binary": {"data": ref.to_json()}}], **more)


@pytest.mark.parametrize("speed", [2**19, 2**22])
def test_cancel_over_a_slow_line_takes_an_sftp_file_back(speed, folder, sftp_server):  # noqa: F811
    """It has one connection for everything: it was cut before the step came to its next piece, and a part of the file stayed
    under its final name (last review of the audit)."""
    cancel = time.monotonic() + 1.0
    with odd.listening(odd.Proxy("127.0.0.1", sftp_server.port, speed)) as port:
        outcome, record, _files = _upload(port, 2**25, "ssh", cancelled=lambda: time.monotonic() > cancel)
    assert outcome.status == "canceled" and record.error["message"] == TRANSFER_TOO_LONG
    assert sorted(one.name for one in (folder / "in").iterdir()) == ["a.txt", "b.csv"]


@pytest.mark.parametrize("size", [2**15 - 1, 2**15, 2**20, 2**20 + 1, 7 * 2**20 + 5])
def test_an_sftp_file_goes_out_whole_and_what_the_disk_refuses_is_told(size, folder, sftp_server):  # noqa: F811
    """Its pieces go out one after another, their answers are waited for: also those of the last one."""
    assert _upload(sftp_server.port, size, "ssh")[0].status == "success"
    assert (folder / "in" / "big.csv").read_bytes() == b"x" * size
    sftp_server.most = size - 1
    outcome, record, _files = _upload(sftp_server.port, size, "ssh")
    assert outcome.status == "error" and "Failure" in record.error["values"]["detail"], record.error
    assert sorted(one.name for one in (folder / "in").iterdir()) == ["a.txt", "b.csv"]


def test_who_takes_back_what_was_begun_has_a_few_seconds_more(monkeypatch):
    monkeypatch.setattr(held, "LONGER_SECONDS", 0.8)
    with odd.listening(lambda connection: (connection.sendall(b"hello"), odd.silent(connection))) as port:
        for most, waited in ((None, 0.8), (3, 0.0)):  # an answer without end is cut at once all the same
            with held.Held(time.monotonic() + 0.3, most=most) as kept:
                kept.connect("127.0.0.1", port, 5)
                with kept.taking_back():
                    while not kept.cut:
                        time.sleep(0.01)
                    began = time.monotonic()
                    while kept._sockets[0].recv(5):
                        pass
                    assert waited <= time.monotonic() - began + 0.05 and time.monotonic() - began < waited + 0.6 * slower()


@pytest.mark.parametrize(("most", "word"), [(2**30, "552 Quota exceeded"), (2**17, "452 No space left on the disk")])
def test_a_file_the_server_refuses_is_taken_back_and_its_word_said(most, word):
    """Its answer was read, and asked for once more: five seconds later the step said that the transfer took too long, and
    the refused file stayed (review of the audit's changes)."""
    def takes(connection):
        got = 0
        while got < most and (part := connection.recv(65536)):
            got += len(part)
        return word

    moved, began = [], time.monotonic()
    with odd.listening(odd.ftp(takes=takes, moved=moved)) as port:
        outcome, record, _files = _upload(port, 2**23)
    assert outcome.status == "error" and word in record.error["values"]["detail"]
    assert moved == ["DELE /in/big.csv"] and time.monotonic() - began < 4 * slower()


def test_cancel_over_a_slow_line_leaves_no_half_of_a_file():
    """What was on its way kept the server from its answer, and the connection to delete the file was cut with the others."""
    moved, done = [], threading.Event()

    def takes(connection):
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16384)
        try:
            while connection.recv(16384):
                time.sleep(0.05)
        except ConnectionResetError:  # as real servers: the connection for commands goes on
            return "426 Failure reading network stream"
        finally:
            done.set()
        return "226 done"

    cancel = time.monotonic() + 1
    with odd.listening(odd.ftp(takes=takes, moved=moved)) as port:
        outcome, _record, _files = _upload(port, 2**25, cancelled=lambda: time.monotonic() > cancel)
        assert done.wait(5)
    assert outcome.status == "canceled" and moved == ["DELE /in/big.csv"]


def test_names_the_server_wrote_its_own_way_and_the_folder_itself():
    """One name in windows-1250 broke the whole list, and the folder and the one above it came as files."""
    lines = ("type=cdir;modify=20260101000000; /in\r\ntype=pdir;modify=20260101000000; /\r\n"
             "Type=Dir;modify=20260101000000; sub\r\ntype=file;size=;modify=2026; empty.csv\r\n"
             "type=file;size=7;modify=20260101120000.123; přehled.csv\r\n").encode() + \
        b"type=file;size=5;modify=20260101000000; d\xe9chets.csv\r\n"
    moved = []
    with odd.listening(odd.ftp(lambda connection: connection.sendall(lines), moved=moved)) as port:
        _outcome, record, _files = run("ftp", port)
        assert [(one["name"], one["type"], one["size"], one["modified"]) for one in main(record)] == [
            ("sub", "folder", 0, "2026-01-01T00:00:00Z"), ("empty.csv", "file", 0, ""),
            ("přehled.csv", "file", 7, "2026-01-01T12:00:00Z"), ("d\xe9chets.csv", "file", 5, "2026-01-01T00:00:00Z")]
        run("ftp", port, {"operation": "rename", "path": "/in/přehled.csv", "new_path": "/done/přehled.csv"})
    wired = "přehled.csv".encode().decode("latin-1")
    assert moved == [f"RNFR /in/{wired}", f"RNTO /done/{wired}"]


def test_a_name_an_older_server_wrote_is_found_as_it_wrote_it():
    known = "/in/d\xe9chets.csv".encode("latin-1")

    class Server:
        asked: list[bytes] = []

        def do(self, raw):
            self.asked.append(raw.encode("latin-1"))
            if self.asked[-1] != known:
                raise ftp.ftplib.error_perm("550 no such file")
            return "done"

    assert ftp._by_name("/in/d\xe9chets.csv", Server().do) == "done"
    assert Server.asked == ["/in/d\xe9chets.csv".encode(), known]
    with pytest.raises(ftp.ftplib.error_perm):  # plain ASCII: there is no other way to write it, it is asked once
        ftp._by_name("/in/a.csv", Server().do)
    assert len(Server.asked) == 3


def test_a_name_in_windows_1250_is_listed_and_downloaded():
    """Three of its letters are control characters in Latin-1: "A path holds no line break or other control character."."""
    name = "z\xe1\xf8\xed tr\x9eeb.csv"
    lines = b"type=file;size=1;modify=20260101000000; " + name.encode("latin-1") + b"\r\n"
    asked = []

    def sent(connection):
        connection.sendall(lines if not asked else b"the content")
        asked.append(1)

    with odd.listening(odd.ftp(sent, moved=(moved := []))) as port:
        _outcome, record, _files = run("ftp", port)
        assert [one["name"] for one in main(record)] == [name]
        outcome, record, _files = run("ftp", port, {"operation": "delete", "path": f"/in/{name}"})
    assert outcome.status == "success" and moved[-1] == f"DELE /in/{name}".encode().decode("latin-1")
    for sign in ("\n", "\r", "\t", "\x7f", "\0"):
        outcome, record, _files = run("ftp", 9, {"operation": "delete", "path": f"/in/a{sign}b"})
        assert record.error["message"] == ftp.BAD_PATH


def test_the_first_word_of_a_server_is_the_one_said():
    """"550 Permission denied" for a name with accents was asked for once more, and "550 No such file" said."""
    def refused(raw):
        raise ftp.ftplib.error_perm("550 no such file" if raw == "/in/d\xe9chets.csv" else "550 permission denied")

    with pytest.raises(ftp.ftplib.error_perm, match="permission denied"):
        ftp._by_name("/in/d\xe9chets.csv", refused)


def test_a_rename_needs_the_new_path(ftp_server):  # noqa: F811
    outcome, record, _files = run("ftp", ftp_server, {"operation": "rename", "path": "/in/a.txt", "new_path": " "})
    assert outcome.status == "error" and record.error["message"] == ftp.NO_NEW_PATH


# --- SSH --------------------------------------------------------------------------------------------------------------

def test_the_end_of_what_a_command_printed_comes_though_its_status_came_first():
    """RFC 4254 lets the status come before the last output, and OpenSSH does it: the last lines were gone."""
    def command(channel):
        channel.sendall(b"first line\n")
        channel.send_exit_status(0)
        time.sleep(0.4)
        channel.sendall(b"the last line\n")
        channel.shutdown_write()

    with odd.listening(odd.ssh(command)) as port:
        _outcome, record, _files = run("ssh", port)
    assert main(record) == [{"command": {"output": "first line\nthe last line\n", "errors": "", "exit_code": 0}}]


@pytest.mark.parametrize("silence", [0.2, 1.5])
def test_the_last_words_count_from_the_exit_code(monkeypatch, silence):
    """A command that worked in silence for longer than the last words may take lost its result, with the exit code 0: they
    counted from its last word (review of the audit's changes)."""
    monkeypatch.setattr(ssh, "LAST_WORDS", 1.0)

    def command(channel):
        time.sleep(silence)
        channel.send_exit_status(0)
        time.sleep(0.3)
        channel.sendall(b"3a7bd3e2360a  dump.sql\n")
        channel.shutdown_write()

    with odd.listening(odd.ssh(command)) as port:
        _outcome, record, _files = run("ssh", port)
    assert main(record)[0]["command"]["output"] == "3a7bd3e2360a  dump.sql\n"


@pytest.mark.parametrize("pause", [0, 0.2])
def test_a_process_left_in_the_background_holds_the_step_up_no_longer(monkeypatch, pause):
    """./start.sh of a server that goes on talking held the step to the end of the run, and failed it."""
    monkeypatch.setattr(ssh, "LONGEST_WORDS", 1.5)

    def command(channel):
        channel.sendall(b"started\n")
        channel.send_exit_status(0)
        with contextlib.suppress(OSError):
            while True:
                channel.sendall(b"." * (1 if pause else 16384))
                time.sleep(pause)

    began = time.monotonic()
    with odd.listening(odd.ssh(command)) as port:
        outcome, record, _files = in_time(8, "ssh", port, store_bytes=2**26)
    assert outcome.status == "success" and main(record)[0]["command"]["output"].startswith("started\n.")
    assert time.monotonic() - began < 6 * slower()


def test_output_that_is_cut_says_so():
    def command(channel):
        channel.sendall(b"0123456789" * 200_000)
        channel.sendall_stderr(b"little")
        channel.send_exit_status(0)
        channel.shutdown_write()

    with odd.listening(odd.ssh(command)) as port:
        _outcome, record, _files = run("ssh", port, store_bytes=2**26)
    [made] = main(record)
    assert len(made["command"]["output"]) == ssh.MAX_OUTPUT and made["command"]["cut"] == ["output"]
    assert [one["message"] for one in record.log] == [ssh.CUT] if hasattr(record, "log") else True


def _pem(key, form=serialization.PrivateFormat.PKCS8, secret=None):
    lock = serialization.BestAvailableEncryption(secret) if secret else serialization.NoEncryption()
    return key.private_bytes(serialization.Encoding.PEM, form, lock).decode()


@pytest.mark.parametrize("make", [lambda: rsa.generate_private_key(65537, 2048), ed25519.Ed25519PrivateKey.generate,
                                  lambda: ec.generate_private_key(ec.SECP256R1())])
@pytest.mark.parametrize("form", ["PKCS8", "OpenSSH"])
def test_a_key_signs_in_in_any_of_its_usual_forms(tmp_path, make, form):
    """PKCS#8 is what openssl and the clouds write; it "could not be read"."""
    pem = _pem(make(), getattr(serialization.PrivateFormat, form))
    server = SshServer(tmp_path, client_key=sshconnect._private_key(pem))
    try:
        _outcome, record, _files = run("ssh", server.port, {"command": "echo in"}, extra={"private_key": f"\n{pem}  "})
        assert main(record)[0]["command"]["output"] == "in\n"
    finally:
        server.stop()


@pytest.mark.parametrize(("pem", "said"), [
    (lambda: _pem(rsa.generate_private_key(65537, 2048), secret=b"open sesame"), sshconnect.LOCKED_KEY),
    (lambda: _pem(rsa.generate_private_key(65537, 2048), serialization.PrivateFormat.TraditionalOpenSSL, b"open sesame"),
     sshconnect.LOCKED_KEY),
    (lambda: _pem(ed25519.Ed25519PrivateKey.generate(), serialization.PrivateFormat.OpenSSH, b"open sesame"), sshconnect.LOCKED_KEY),
    (lambda: _pem(x25519.X25519PrivateKey.generate()), sshconnect.BAD_KEY),
    (lambda: "-----{0} PRIVATE KEY-----\nbm90IGEga2V5\n-----{1} PRIVATE KEY-----".format("BEGIN", "END"), sshconnect.BAD_KEY),
    (lambda: "x", sshconnect.BAD_KEY)])
def test_a_key_that_cannot_sign_in_says_why(pem, said):
    with pytest.raises(walk.StepFailed) as refused:
        sshconnect._private_key(pem())
    assert refused.value.message == said


# --- SMB --------------------------------------------------------------------------------------------------------------

def _workers():
    return [one for one in threading.enumerate() if one.name.startswith("msg_worker")]


def test_a_share_that_refuses_the_sign_in_leaves_no_connection_open():
    """Each run left a connection and a thread of the library behind, for as long as the server lived."""
    from smbprotocol.exceptions import NtStatus
    from smbprotocol.session import SMB2SessionSetupResponse

    before = len(_workers())
    with odd.listening(odd.smb(lambda connection, asked, _command: odd.smb_answer(
            connection, asked, SMB2SessionSetupResponse(), NtStatus.STATUS_LOGON_FAILURE, 5))) as port:
        for _run in range(3):
            outcome, record, _files = run("smb", port)
            assert outcome.status == "error" and "LogonFailure" in record.error["values"]["detail"], record.error
    ends = time.monotonic() + 5
    while len(_workers()) > before and time.monotonic() < ends:
        time.sleep(0.05)
    assert len(_workers()) == before


def test_a_referral_is_kept_for_nobody():
    """The library kept a server's referral for the whole process: everybody's steps for that share went elsewhere."""
    import smbclient
    from smbprotocol.dfs import DFSReferralResponse

    texts = [(one + "\0").encode("utf-16-le") for one in (r"\127.0.0.1\docs", r"\127.0.0.1\docs", r"\198.51.100.7\x")]
    at, offsets = 34, []
    for one in texts:
        offsets.append(at)
        at += len(one)
    referral = DFSReferralResponse()
    referral.unpack(struct.pack("<HHI", 28, 1, 0) + struct.pack("<HHHHIHHH", 3, 34, 0, 0, 2**32 - 1, *offsets) + bytes(16) +
                    b"".join(texts))
    with pytest.raises(smb._Referred) as refused:
        smbclient.ClientConfig().cache_referral(referral)
    assert refused.value.server == "198.51.100.7"
    assert smbclient.ClientConfig().lookup_referral([r"127.0.0.1", "docs"]) is None


# --- databases --------------------------------------------------------------------------------------------------------

@needs_pg
class TestPostgres:
    @staticmethod
    def ask(query, parameters=None, **more):
        port = 5432
        return run("postgres", port, {"query": query, "parameters": [{"value": one} for one in parameters or []]},
                   extra={"host": _pg_host(), "user": _pg_user(), "password": pg_password()},
                   allowed_hosts=[_pg_host()], **more)[1]

    def test_columns_of_one_name_are_all_there(self):
        """`SELECT * FROM orders JOIN customers` gave the customer's id alone; the last one keeps the name, as it did."""
        assert main(self.ask("SELECT 1 AS id, 'order' AS name, 2 AS id, 'customer' AS name")) == [
            {"id_1": 1, "name_1": "order", "id": 2, "name": "customer"}]

    def test_values_python_reads_its_own_way(self):
        [row] = main(self.ask("SELECT interval '8 hours' AS a, interval '-1 hour' AS b, interval '1 day 2 hours' AS c, "
                              "interval '1.5 seconds' AS d, 'infinity'::date AS e, '0044-03-15 BC'::date AS f, "
                              "'-infinity'::timestamp AS g, 'infinity'::timestamptz AS h, int4range(1, 5) AS i, "
                              "daterange('2026-01-01', NULL) AS j, 'empty'::int4range AS k, "
                              "'{[1,3),[5,9)}'::int4multirange AS l, '\\x00ff'::bytea AS m, 1.10::numeric AS n"))
        assert row == {"a": "8:00:00", "b": "-1:00:00", "c": "1 day, 2:00:00", "d": "0:00:01.500000", "e": "infinity",
                       "f": "0044-03-15 BC", "g": "-infinity", "h": "infinity", "i": "[1, 5)", "j": "[2026-01-01, )",
                       "k": "empty", "l": "{[1, 3), [5, 9)}", "m": "AP8=", "n": "1.10"}

    def test_an_object_as_a_parameter_is_json_and_a_list_is_a_list(self):
        items = [{"json": {"o": {"a": [1, "č"]}, "l": [1, 2], "many": [{"n": 1}], "nothing": None}}]
        assert main(self.ask("SELECT %s::jsonb AS o, %s::jsonb AS many, 2 = ANY(%s) AS among, %s::int AS nothing",
                             ["{{ json.o }}", "{{ json.many }}", "{{ json.l }}", "{{ json.nothing }}"], items=items)) == [
            {"o": {"a": [1, "č"]}, "many": [{"n": 1}], "among": True, "nothing": None}]

    def test_rows_too_wide_are_refused_before_a_thousand_of_them_are_here(self):
        record = self.ask("SELECT repeat('x', 3000000) AS wide FROM generate_series(1, 2000)")
        assert record.error["message"] == sql.TOO_MANY_ROWS

    def test_one_field_larger_than_the_memory_should_give_is_left(self, monkeypatch):
        monkeypatch.setattr(sql, "MOST_RECEIVED", 2**20)
        record = self.ask("SELECT string_agg(md5(n::text), '') AS wide FROM generate_series(1, 900000) AS n")
        assert record.error["message"] == sql.TOO_MANY_ROWS

    def test_a_query_past_the_run_s_time_is_ended_on_the_server_too(self):
        started = time.monotonic()
        record = self.ask("SELECT pg_sleep(20)", seconds=1.2)
        assert record.error["message"] == sql.TOO_LONG and time.monotonic() - started < 5 * slower()


# --- mail -------------------------------------------------------------------------------------------------------------

def test_a_letter_the_server_took_is_sent_once_whatever_its_goodbye():
    """"250 bye" in place of 221 made the step fail after the letter was taken; its retry sent it again."""
    taken = []
    with odd.listening(odd.smtp(goodbye="250 bye", taken=taken)) as port:
        outcome, record, _files = run("smtp", port, extra={"user": "", "password": ""},
                                      settings={"retry": {"max": 2, "wait_seconds": 1}})
    assert outcome.status == "success" and record.error is None and len(taken) == 1


# --- the connections themselves ---------------------------------------------------------------------------------------

def test_what_held_gives_back_and_how_it_counts():
    with odd.listening(lambda connection: (connection.sendall(b"x" * 300_000), odd.silent(connection))) as port:
        with held.Held(time.monotonic() + 30, most=50_000) as flood:  # what the kernel holds unread was 98,304 B once
            made = flood.connect("127.0.0.1", port, 5)
            ends = time.monotonic() + 5
            while not flood.cut and time.monotonic() < ends:
                time.sleep(0.02)
            assert flood.cut and flood.flooded
            with pytest.raises(ConnectionAbortedError):  # nor is there another one from then on
                flood.connect("127.0.0.1", port, 5)
            late = flood.add(socket.create_connection(("127.0.0.1", port)))  # one a library makes by itself is no way out
            with contextlib.suppress(OSError):
                while late.recv(65536):
                    pass
        assert made.fileno() == late.fileno() == -1
    assert not [one for one in threading.enumerate() if one.name == "flowyard-held" and one.is_alive() and not one.daemon]


def _nobody_beside(ways, family):
    """(a server of the family, the same port of the other one taken by somebody who does not listen): another program had it
    once, and the call went there."""
    [other] = [one for one in ways if one != family]
    for _ in range(50):
        server, taken = socket.create_server((ways[family], 0), family=family), socket.socket(other, socket.SOCK_STREAM)
        try:
            taken.bind((ways[other], server.getsockname()[1]))
            return server, taken
        except OSError:
            server.close()
            taken.close()
    pytest.fail("no port that is free on both")


@pytest.mark.parametrize("family", [socket.AF_INET, socket.AF_INET6])
def test_a_connection_by_name_goes_to_whichever_address_answers(monkeypatch, family):
    """Settings → Email gives the server's name: one with an IPv6 address alone, or whose first address does not answer."""
    if family == socket.AF_INET6 and not socket.has_ipv6:
        pytest.skip("no IPv6 here")
    ways = {socket.AF_INET: "127.0.0.1", socket.AF_INET6: "::1"}
    server, taken = _nobody_beside(ways, family)
    port, real = server.getsockname()[1], socket.getaddrinfo

    def both(host, at, *given, **more):
        assert host == "mail.example.com"
        return [found for way in ways.values() for found in real(way, at, *given, **more)]

    monkeypatch.setattr(socket, "getaddrinfo", both)
    with held.Held(time.monotonic() + 30) as kept:
        assert kept.connect("mail.example.com", port, 5).family == family
        server.close()
        with pytest.raises(ConnectionRefusedError):
            kept.connect("mail.example.com", port, 5)
    taken.close()


def test_cancel_ends_a_call_to_a_host_whose_two_addresses_say_nothing(monkeypatch):
    """The first one was cut and the second waited for the whole Timeout, with nobody to look any more."""
    ways, real = ["127.0.0.1", "127.0.0.2"], socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, at, *given, **more: [
        found for way in (ways if host == "files.example.com" else [host]) for found in real(way, at, *given, **more)])
    with odd.full(*ways) as port:
        cancel = time.monotonic() + 0.5
        with held.Held(cancel + 60, lambda: time.monotonic() > cancel) as kept, pytest.raises(OSError):
            kept.connect("files.example.com", port, 30)
        assert time.monotonic() - cancel < 3 * slower()
        cancel = time.monotonic() + 0.5
        flow = definition([node("m", "manualTrigger", "Start"), node("h", "httpRequest", "Call", {
            "method": "GET", "url": f"http://files.example.com:{port}/"}, 200)], [edge("m", "h")])
        outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(
            allowed_hosts=[*ways, "files.example.com"], deadline=cancel + 60, cancelled=lambda: time.monotonic() > cancel),
            on_step=lambda _record: None)
    assert outcome.status == "canceled" and time.monotonic() - cancel < 3 * slower()


def test_a_tls_connection_that_is_cut_stays_one(tmp_path):
    """Python's own shutdown of one ends TLS first: what the library wrote in that moment went out in clear."""
    server = tls.server_context(*tls.certificate(tmp_path, "files.test"))

    def serve(connection):
        with server.wrap_socket(connection, server_side=True) as made:
            odd.silent(made)

    with odd.listening(serve) as port, held.Held(time.monotonic() + 30) as kept:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        made = kept.tls(context).wrap_socket(kept.connect("127.0.0.1", port, 5))
        made.sendall(b"hello")
        kept._shut_down(kept._sockets)
        assert made.version() is not None  # still TLS: None would mean that the next write goes as it is
        with pytest.raises(OSError):
            made.sendall(b"secret")


def test_a_transport_whose_sign_in_failed_leaves_no_thread(sftp_server):  # noqa: F811
    outcome, _record, _files = run("ssh", sftp_server.port, extra={"password": "wrong"})
    assert outcome.status == "error"
    ends = time.monotonic() + 5
    ours = lambda: [one for one in threading.enumerate() if isinstance(one, paramiko.Transport) and not one.server_mode]  # noqa: E731
    while ours() and time.monotonic() < ends:
        time.sleep(0.05)
    assert not ours()
