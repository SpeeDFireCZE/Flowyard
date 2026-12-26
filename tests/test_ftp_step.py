# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step FTP over FTP and SFTP (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 3)."""
from __future__ import annotations

import io
import threading

import pytest
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.ioloop import IOLoop
from pyftpdlib.servers import ThreadedFTPServer

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from tests._engine import MemoryFiles, context, definition, edge, node
from tests.fakes.ssh import PASSWORD, USER, SshServer


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "a.txt").write_bytes(b"alpha")
    (tmp_path / "in" / "b.csv").write_bytes(b"x,y\n1,2\n")
    return tmp_path


@pytest.fixture
def ftp_server(folder):
    authorizer = DummyAuthorizer()
    authorizer.add_user(USER, PASSWORD, str(folder), perm="elradfmw")
    handler = type("Handler", (FTPHandler,), {"authorizer": authorizer})
    # its own loop: pyftpdlib's shared one, closed by the server of the test before, cut this one's sessions
    server = ThreadedFTPServer(("127.0.0.1", 0), handler, ioloop=IOLoop())
    serving = threading.Thread(target=server.serve_forever, kwargs={"timeout": 0.1, "handle_exit": False}, daemon=True)
    serving.start()
    yield server.address[1]
    server.close_all()
    serving.join(5)


@pytest.fixture
def sftp_server(folder):
    server = SshServer(folder)
    yield server
    server.stop()


def run(kind, port, params, items=None, files=None, extra=None, allowed=("127.0.0.1",), cancelled=lambda: False):
    values = Values({"host": "127.0.0.1", "port": str(port), "user": USER, "password": PASSWORD, "security": "none",
                     **(extra or {})}, ["127.0.0.1"], kind, "Files")
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("f", "ftp", "Files", params, 200), credentials={"server": 4})], [edge("m", "f")])
    files = files or MemoryFiles()
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=items or [{"json": {}}],
                       context=context(allowed_hosts=list(allowed), credential=lambda _id: values, files=files,
                                       cancelled=cancelled),
                       on_step=records.append)
    return outcome, records[-1], files


@pytest.mark.parametrize("kind", ["ftp", "ssh"])
def test_list_download_upload_rename_delete(kind, folder, request):
    port = request.getfixturevalue("ftp_server") if kind == "ftp" else request.getfixturevalue("sftp_server").port
    extra = {} if kind == "ftp" else {"host_key": ""}
    outcome, record, _ = run(kind, port, {"operation": "list", "path": "/in"}, extra=extra)
    assert outcome.status == "success", outcome.error_values
    assert sorted((one["json"]["name"], one["json"]["size"]) for one in record.outputs["main"]) == [("a.txt", 5), ("b.csv", 8)]
    outcome, record, files = run(kind, port, {"operation": "download", "path": "/in/a.txt", "into": "data"}, extra=extra)
    assert outcome.status == "success" and files.files[record.outputs["main"][0]["binary"]["data"]["id"]] == b"alpha"
    up = MemoryFiles()
    ref = up.save(io.BytesIO(b"uploaded"), "up.txt", "text/plain")
    outcome, _, _ = run(kind, port, {"operation": "upload", "path": "/in/up.txt", "file": "data"},
                        items=[{"json": {}, "binary": {"data": ref.to_json()}}], files=up, extra=extra)
    assert outcome.status == "success" and (folder / "in" / "up.txt").read_bytes() == b"uploaded"
    outcome, _, _ = run(kind, port, {"operation": "rename", "path": "/in/up.txt", "new_path": "/in/moved.txt"}, extra=extra)
    assert outcome.status == "success" and (folder / "in" / "moved.txt").exists()
    outcome, _, _ = run(kind, port, {"operation": "delete", "path": "/in/moved.txt"}, extra=extra)
    assert outcome.status == "success" and not (folder / "in" / "moved.txt").exists()


def test_sftp_checks_the_host_key(sftp_server):
    outcome, record, _ = run("ssh", sftp_server.port, {"operation": "list", "path": "/in"},
                             extra={"host_key": "SHA256:AAAAnotthekey"})
    assert outcome.status == "error" and record.error["message"] == "The server's key ({key}) is not the one of the credential."
    outcome, _, _ = run("ssh", sftp_server.port, {"operation": "list", "path": "/in"},
                        extra={"host_key": sftp_server.fingerprint()})
    assert outcome.status == "success"


def test_a_wrong_password_and_an_internal_host_say_so(ftp_server):
    outcome, record, _ = run("ftp", ftp_server, {"operation": "list", "path": "/in"}, extra={"password": "wrong"})
    assert outcome.status == "error" and record.error["message"] == "The service answered with an error: {detail}"
    assert "wrong" not in str(record.error["values"])
    outcome, record, _ = run("ftp", ftp_server, {"operation": "list", "path": "/in"}, allowed=())
    assert record.error["message"] == "This address may not be called: {refused_said}"


def _port(kind, request):
    return request.getfixturevalue("ftp_server") if kind == "ftp" else request.getfixturevalue("sftp_server").port


@pytest.mark.parametrize("kind", ["ftp", "ssh"])
def test_a_transfer_stops_on_cancel_and_an_unknown_operation_deletes_nothing(kind, folder, request):
    """Review of plan 22: a transfer watches the run (its time and Cancel) between its parts; an operation the step
    does not know is refused, never a delete."""
    port = _port(kind, request)
    files = MemoryFiles()
    outcome, record, _ = run(kind, port, {"operation": "download", "path": "/in/a.txt"}, files=files,
                             cancelled=lambda: files.begun)  # Cancel once the transfer began
    assert outcome.status == "canceled" and record.error["message"] == "The transfer did not end in time.", record.error
    assert not files.files
    up = MemoryFiles()
    ref = up.save(io.BytesIO(b"uploaded"), "up.txt", "text/plain")
    up.begun = False
    outcome, record, _ = run(kind, port, {"operation": "upload", "path": "/in/up.txt", "file": "data"},
                             items=[{"json": {}, "binary": {"data": ref.to_json()}}], files=up, cancelled=lambda: up.begun)
    assert outcome.status == "canceled" and record.error["message"] == "The transfer did not end in time.", record.error
    outcome, record, _ = run(kind, port, {"operation": "wipe", "path": "/in/a.txt"})
    assert outcome.status == "error" and (folder / "in" / "a.txt").exists()


@pytest.mark.parametrize("kind", ["ftp", "ssh"])
def test_a_file_of_the_item_that_is_gone_says_so_and_times_are_one_form(kind, request):
    port = _port(kind, request)
    gone = {"id": "f9", "name": "x.txt", "mime": "text/plain", "size": 1, "sha256": "0" * 64}
    outcome, record, _ = run(kind, port, {"operation": "upload", "path": "/in/x.txt", "file": "data"},
                             items=[{"json": {}, "binary": {"data": gone}}])
    assert record.error == {**record.error, "message": "The file “{name}” of the item is gone.", "values": {"name": "data"}}
    outcome, record, _ = run(kind, port, {"operation": "list", "path": "/in"})
    modified = [one["json"]["modified"] for one in record.outputs["main"]]
    assert all(isinstance(one, str) and len(one) == 20 and one.endswith("Z") and one[10] == "T" for one in modified)


def test_ftp_s_data_connection_is_checked_too(ftp_server):
    """An internal host allowed on its control port only: the data connection to another port is refused."""
    outcome, record, _ = run("ftp", ftp_server, {"operation": "list", "path": "/in"}, allowed=(f"127.0.0.1:{ftp_server}",))
    assert outcome.status == "error" and record.error["message"] == "This address may not be called: {refused_said}"


def test_sftp_waits_no_longer_than_the_run(sftp_server, monkeypatch):
    import paramiko

    timeouts = []
    real = paramiko.SFTPClient.from_transport

    def opened(transport, *args, **kwargs):
        client = real(transport, *args, **kwargs)
        timeouts.append(lambda: client.get_channel().gettimeout())
        return client

    monkeypatch.setattr(paramiko.SFTPClient, "from_transport", staticmethod(opened))
    outcome, _, _ = run("ssh", sftp_server.port, {"operation": "list", "path": "/in"}, extra={"host_key": ""})
    assert outcome.status == "success" and 0 < timeouts[0]() <= 60


def test_ftps_checks_the_name_of_the_host_on_both_connections(folder, tmp_path_factory, monkeypatch):
    """Review of plan 22: FTPS (TLS on the control and the data connections) to the checked address, the
    certificate checked against the credential's host."""
    import ssl

    from pyftpdlib.handlers import TLS_FTPHandler

    from flowyard.net import guard
    from tests.fakes import tls

    cert, key = tls.certificate(tmp_path_factory.mktemp("ftps"), "files.test")
    authorizer = DummyAuthorizer()
    authorizer.add_user(USER, PASSWORD, str(folder), perm="elradfmw")
    handler = type("Handler", (TLS_FTPHandler,), {"authorizer": authorizer, "certfile": str(cert), "keyfile": str(key),
                                                  "tls_control_required": True, "tls_data_required": True})
    server = ThreadedFTPServer(("127.0.0.1", 0), handler, ioloop=IOLoop())
    serving = threading.Thread(target=server.serve_forever, kwargs={"timeout": 0.1, "handle_exit": False}, daemon=True)
    serving.start()
    real = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda *args, **kwargs: real(cafile=str(cert)))  # its authority
    monkeypatch.setattr(guard, "system_resolver", lambda host, port: ["127.0.0.1"])  # files.test is 127.0.0.1
    try:
        port = server.address[1]
        named = {"host": "files.test", "security": "tls"}
        outcome, record, _ = run("ftp", port, {"operation": "list", "path": "/in"}, extra=named,
                                 allowed=("files.test", "127.0.0.1"))
        assert outcome.status == "success", record.error
        assert sorted(one["json"]["name"] for one in record.outputs["main"]) == ["a.txt", "b.csv"]
        outcome, record, files = run("ftp", port, {"operation": "download", "path": "/in/a.txt"}, extra=named,
                                     allowed=("files.test", "127.0.0.1"))
        assert outcome.status == "success" and list(files.files.values()) == [b"alpha"]
        outcome, record, _ = run("ftp", port, {"operation": "list", "path": "/in"}, extra={"security": "tls"})
        assert outcome.status == "error" and "SSLCertVerificationError" in record.error["values"]["detail"]
    finally:
        server.close_all()
        serving.join(5)
