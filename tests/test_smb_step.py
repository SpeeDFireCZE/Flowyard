# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step SMB (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 5), with smbclient's calls made up
(no SMB server in the tests): the paths it asks for, the session it opens, what it gives."""
from __future__ import annotations

import io
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from smbprotocol.file_info import FileAttributes

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.nodes.services import smb
from tests._engine import MemoryFiles, context, definition, edge, node


MODIFIED = datetime(2026, 5, 4, 3, 2, 1, tzinfo=UTC)


class _Share:
    """smbclient's calls made up; each records what it was given, as the pool would use it."""

    def __init__(self):
        self.files = {"\\\\127.0.0.1\\docs\\in\\a.txt": b"alpha"}
        self.sessions = []
        self.closed = []
        self.calls = []

    def register_session(self, server, username=None, password=None, port=445, connection_timeout=60,
                         connection_cache=None, **_):
        connection_cache.get(f"{server.lower()}:{port}")  # as the pool asks its cache first
        self.sessions.append((server, username, password, port))

    def _call(self, kwargs):
        self.calls.append((kwargs.get("username"), kwargs.get("password"), kwargs.get("port"),
                           kwargs.get("connection_cache") is not None))

    def scandir(self, path, **kwargs):
        self._call(kwargs)
        if path.endswith("referred"):  # a DFS referral to another server: the pool registers a session there
            kwargs["connection_cache"].get("10.0.0.9:445")
        prefix = path.rstrip("\\") + "\\"
        for name, content in self.files.items():
            if name.startswith(prefix) and "\\" not in name[len(prefix):]:
                yield SimpleNamespace(name=name[len(prefix):], smb_info=SimpleNamespace(
                    file_attributes=FileAttributes.FILE_ATTRIBUTE_NORMAL, end_of_file=len(content), last_write_time=MODIFIED))

    def open_file(self, path, mode="rb", **kwargs):
        self._call(kwargs)
        share = self

        class _Opened(io.BytesIO):
            def __exit__(self, *args):
                if "w" in mode:
                    share.files[path] = self.getvalue()
                return super().__exit__(*args)

        if "r" in mode and path not in self.files:
            raise FileNotFoundError(path)
        return _Opened(self.files.get(path, b"") if "r" in mode else b"")

    def remove(self, path, **kwargs):
        self._call(kwargs)
        del self.files[path]

    def rename(self, src, dst, **kwargs):
        self._call(kwargs)
        self.files[dst] = self.files.pop(src)

    def reset_connection_cache(self, connection_cache=None, **_):
        self.closed.append(sorted(connection_cache.allowed for _ in [0]))


@pytest.fixture
def share(monkeypatch):
    fake = _Share()
    for name in ("register_session", "scandir", "open_file", "remove", "rename", "reset_connection_cache"):
        monkeypatch.setattr(smb.smbclient, name, getattr(fake, name))
    return fake


def run(params, items=None, files=None, allowed=("127.0.0.1",), cancelled=lambda: False):
    values = Values({"host": "127.0.0.1", "port": "", "share": "docs", "domain": "CORP", "user": "ada", "password": "pa55"},
                    ["127.0.0.1"], "smb", "Docs")
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("s", "smb", "Share", params, 200), credentials={"share": 4})], [edge("m", "s")])
    files = files or MemoryFiles()
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=items or [{"json": {}}],
                       context=context(allowed_hosts=list(allowed), credential=lambda _id: values, files=files,
                                       cancelled=cancelled),
                       on_step=records.append)
    return outcome, records[-1], files


def test_list_download_upload_rename_delete(share):
    outcome, record, _ = run({"operation": "list", "path": "in"})
    assert outcome.status == "success" and [one["json"]["name"] for one in record.outputs["main"]] == ["a.txt"]
    assert share.sessions == [("127.0.0.1", "CORP\\ada", "pa55", 445)] and share.closed == [["127.0.0.1:445"]]
    # every call names the step's own session and cache (review of plan 22: the pool shared another run's session)
    assert share.calls == [("CORP\\ada", "pa55", 445, True)]
    outcome, record, files = run({"operation": "download", "path": "in/a.txt", "into": "data"})
    assert files.files[record.outputs["main"][0]["binary"]["data"]["id"]] == b"alpha"
    up = MemoryFiles()
    ref = up.save(io.BytesIO(b"new"), "b.txt", "text/plain")
    outcome, _, _ = run({"operation": "upload", "path": "in/b.txt", "file": "data"},
                        items=[{"json": {}, "binary": {"data": ref.to_json()}}], files=up)
    assert outcome.status == "success" and share.files["\\\\127.0.0.1\\docs\\in\\b.txt"] == b"new"
    run({"operation": "rename", "path": "in/b.txt", "new_path": "in/c.txt"})
    run({"operation": "delete", "path": "in/c.txt"})
    assert sorted(share.files) == ["\\\\127.0.0.1\\docs\\in\\a.txt"]


def test_a_path_that_climbs_or_a_host_not_allowed_is_refused(share):
    outcome, record, _ = run({"operation": "download", "path": "../secret.txt"})
    assert outcome.status == "error" and record.error["message"] == "A path stays inside the share: no “..”."
    outcome, record, _ = run({"operation": "list", "path": "in"}, allowed=())
    assert record.error["message"] == "This address may not be called: {refused_said}" and share.sessions == []


def test_a_referral_to_another_server_and_an_unknown_operation_are_refused(share):
    outcome, record, _ = run({"operation": "list", "path": "referred"})
    assert outcome.status == "error" and record.error["message"] == "The share sent the step to another server: {server}."
    outcome, record, _ = run({"operation": "wipe", "path": "in/a.txt"})
    assert outcome.status == "error" and "\\\\127.0.0.1\\docs\\in\\a.txt" in share.files


def test_a_transfer_stops_on_cancel_and_a_gone_file_says_so(share):
    files = MemoryFiles()
    outcome, record, _ = run({"operation": "download", "path": "in/a.txt"}, files=files, cancelled=lambda: files.begun)
    assert outcome.status == "canceled" and record.error["message"] == "The transfer did not end in time."
    assert not files.files
    up = MemoryFiles()
    ref = up.save(io.BytesIO(b"new"), "b.txt", "text/plain")
    up.begun = False
    outcome, record, _ = run({"operation": "upload", "path": "in/b.txt", "file": "data"},
                             items=[{"json": {}, "binary": {"data": ref.to_json()}}], files=up, cancelled=lambda: up.begun)
    assert outcome.status == "canceled" and record.error["message"] == "The transfer did not end in time."
    gone = {"id": "f9", "name": "x.txt", "mime": "text/plain", "size": 1, "sha256": "0" * 64}
    outcome, record, _ = run({"operation": "upload", "path": "in/x.txt", "file": "data"},
                             items=[{"json": {}, "binary": {"data": gone}}])
    assert record.error["message"] == "The file “{name}” of the item is gone."
    outcome, record, _ = run({"operation": "list", "path": "in"})
    assert record.outputs["main"][0]["json"] == {"name": "a.txt", "type": "file", "size": 5, "modified": "2026-05-04T03:02:01Z"}


def test_the_pool_below_smbclient_gives_each_run_its_own_session(monkeypatch):
    """Review of plan 22, with smbclient's own pool and only its connection, session and tree made up: a session
    another run left in the shared pool is never used, the credential's port and password are."""
    import smbclient._pool as pool

    log = []

    class Connection:
        def __init__(self, _guid, server, port, require_signing=True):
            self.server, self.port, self.session_table = server, port, {}
            self.transport = SimpleNamespace(connected=True)

        def connect(self, timeout=60):
            log.append(("connect", self.port))

        def disconnect(self, close=True, timeout=60):
            log.append(("disconnect", self.port))

    class Session:
        def __init__(self, connection, username=None, password=None, require_encryption=False, auth_protocol="negotiate"):
            self.connection, self.username, self.password = connection, username, password
            self.tree_connect_table, self.encrypt_data = {}, False

        def connect(self):
            log.append(("sign in", self.connection.port, self.username, self.password))
            self.connection.session_table[id(self)] = self

    class Tree:
        def __init__(self, session, share):
            self.session = session

        def connect(self, **_how):  # smbprotocol 1.18 says use_dfs too
            log.append(("tree", self.session.connection.port, self.session.username, self.session.password))
            raise OSError("no tree in the test")

    monkeypatch.setattr(pool, "Connection", Connection)
    monkeypatch.setattr(pool, "Session", Session)
    monkeypatch.setattr(pool, "TreeConnect", Tree)
    left = Connection(None, "127.0.0.1", 445)
    left.session_table[1] = Session(left, "CORP\\ada", "her-password")  # another run's, still in the pool
    monkeypatch.setitem(pool._SMB_CONNECTIONS, "127.0.0.1:445", left)
    outcome, _record, _ = run({"operation": "list", "path": "in"})  # Ada again, with a password of this credential
    assert ("sign in", 445, "CORP\\ada", "pa55") in log and ("tree", 445, "CORP\\ada", "pa55") in log
    assert not any(entry[0] == "tree" and entry[3] == "her-password" for entry in log)
    assert log[-1] == ("disconnect", 445) and pool._SMB_CONNECTIONS["127.0.0.1:445"] is left  # hers left alone
