# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 61, Task 3: a custom step's protocol blocks (SMB, FTP/SFTP, SSH, SQL, email) are carried out by the
built-in steps' own code, with the step's credential, only to hosts the step lists for that protocol; a file read is
the answer's content, a file written comes from an expression; Try runs them too, the secrets masked."""
from __future__ import annotations

import base64
import inspect

import pytest

from flowyard import nodes
from flowyard.credentials.runtime import Values
from flowyard.custom_steps import protocols, registry
from flowyard.custom_steps.format import BLOCK_PROTOCOL
from flowyard.engine import walk
from flowyard.nodes.base import StepContext
from tests._engine import context, definition, edge, node
from tests.conftest import _pg_host, _pg_user, needs_pg, pg_password
from tests.fakes.ssh import PASSWORD, USER
from tests.test_ftp_step import folder, ftp_server  # noqa: F401 - the fixtures

KINDS = {"smb": "smb", "ftp": "ftp", "ssh": "ssh", "sql": "postgres", "email": "smtp"}
BUILT_IN = {"smb": "smb", "ftp": "ftp", "ssh": "ssh", "sql": "postgres", "email": "sendEmail"}
SLOT = {"smb": "share", "ftp": "server", "ssh": "server", "sql": "database", "email": "smtp"}
BLOCKS = {
    "smb": {"use": "smb", "operation": "list", "path": "{{ params.folder }}"},
    "ftp": {"use": "ftp", "operation": "rename", "path": "{{ params.folder }}/a.txt", "new_path": "/done/a.txt"},
    "ssh": {"use": "ssh", "command": "ls {{ params.folder }}"},
    "sql": {"use": "sql", "query": "select * from t where id = %s", "parameters": "{{ [json.id] }}"},
    "email": {"use": "email", "to": "{{ json.to }}", "subject": "Hello {{ params.folder }}", "text": "Hi"},
}


@pytest.fixture
def cleanup():
    yield
    for name in [name for name in nodes.REGISTRY if name.startswith(registry.PREFIX)]:
        del nodes.REGISTRY[name]


def _step(block, protocol, hosts=("files.example.com",), kind=None):
    data = {"format": 1, "id": "test.proto", "version": "1.0.0", "name": "Proto", "icon": "custom",
            "allowed": {protocol: list(hosts)}, "credential": {"kind": kind or KINDS[block["use"]]},
            "fields": [{"name": "folder", "label": "Folder", "kind": "text"}],
            "operations": [{"name": "go", "label": "Go", "fields": ["folder"], "blocks": [block]}]}
    step = registry.node_type(data)
    nodes.REGISTRY[step.type] = step
    return step


def _run(step, values, item=None, allowed=("127.0.0.1",)):
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("c", step.type, "Proto", {"folder": "/in"}, 200), credentials={"auth": 5})],
                      [edge("m", "c")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[item or {"json": {"id": 7, "to": "ada@example.com"}}],
                       context=context(allowed_hosts=list(allowed), credential=lambda _chosen: values),
                       on_step=records.append)
    return outcome, records[-1]


@pytest.mark.parametrize("use", list(BLOCKS))
def test_each_block_hands_its_values_to_the_built_in_step(use, cleanup, monkeypatch):
    seen = {}
    built_in = nodes.REGISTRY[BUILT_IN[use]]

    def fake(ctx, index, item):
        seen["params"] = {name: ctx.param(name, index) for name in ("operation", "path", "new_path", "command",
                                                                     "query", "parameters", "to", "subject", "text")}
        seen["credential"] = ctx.credential(SLOT[use]).name
        return {"main": [{"json": {"done": True}}]}

    monkeypatch.setattr(built_in, "run_item", staticmethod(fake))
    protocol = BLOCK_PROTOCOL[use]
    values = Values({"host": "files.example.com", "password": "pw-secret"}, ["files.example.com"], KINDS[use], "Mine")
    outcome, _record = _run(_step(BLOCKS[use], protocol), values)
    assert outcome.status == "success", outcome.error_message
    assert seen["credential"] == "Mine"
    expected = {"smb": {"operation": "list", "path": "/in"},
                "ftp": {"operation": "rename", "path": "/in/a.txt", "new_path": "/done/a.txt"},
                "ssh": {"command": "ls /in"},
                "sql": {"query": "select * from t where id = %s", "parameters": [7]},
                "email": {"to": "ada@example.com", "subject": "Hello /in", "text": "Hi"}}[use]
    assert {key: seen["params"][key] for key in expected} == expected


def test_a_value_from_the_item_is_never_worked_out_again(cleanup, monkeypatch):
    """The block's expressions are worked out once, in the step's own names; text from an item that looks like an
    expression reaches the built-in step as it is."""
    seen = {}

    def fake(ctx, index, item):
        seen["command"] = ctx.param("command", index)
        return {"main": [{"json": {"command": {"output": "", "errors": "", "exit_code": 0}}}]}

    monkeypatch.setattr(nodes.REGISTRY["ssh"], "run_item", staticmethod(fake))
    values = Values({"host": "files.example.com"}, ["files.example.com"], "ssh", "Mine")
    step = _step({"use": "ssh", "command": "echo {{ json.who }}"}, "ssh")
    outcome, record = _run(step, values, item={"json": {"who": "{{ steps }}"}})
    assert outcome.status == "success", outcome.error_message
    assert seen["command"] == "echo {{ steps }}"
    assert record.outputs["main"][0]["json"] == {"exit_code": 0, "stdout": "", "stderr": ""}


def test_a_credential_host_not_listed_is_refused_before_connecting(cleanup, monkeypatch):
    called = []
    monkeypatch.setattr(nodes.REGISTRY["smb"], "run_item", staticmethod(lambda *args: called.append(1)))
    values = Values({"host": "other.example.com"}, ["other.example.com"], "smb", "Mine")
    outcome, record = _run(_step(BLOCKS["smb"], "smb"), values)
    assert outcome.status == "error" and called == []
    assert record.error["values"]["host"] == "other.example.com"


def _ftp_values(port):
    return Values({"host": "127.0.0.1", "port": str(port), "user": USER, "password": PASSWORD, "security": "none"},
                  ["127.0.0.1"], "ftp", "Files")


def test_read_gives_the_content_and_write_takes_it(ftp_server, folder, cleanup):  # noqa: F811
    (folder / "in" / "bin.dat").write_bytes(b"\x00\xff\x10")
    read = _step({"use": "ftp", "operation": "read", "path": "/in/a.txt"}, "ftp", hosts=("127.0.0.1",))
    outcome, record = _run(read, _ftp_values(ftp_server))
    assert outcome.status == "success", outcome.error_message
    assert record.outputs["main"][0]["json"] == {"name": "a.txt", "size": 5, "text": "alpha"}
    binary = _step({"use": "ftp", "operation": "read", "path": "/in/bin.dat"}, "ftp", hosts=("127.0.0.1",))
    _outcome, record = _run(binary, _ftp_values(ftp_server))
    assert record.outputs["main"][0]["json"]["base64"] == base64.b64encode(b"\x00\xff\x10").decode()
    write = _step({"use": "ftp", "operation": "write", "path": "/in/new.txt", "content": "hi {{ json.id }}"}, "ftp",
                  hosts=("127.0.0.1",))
    outcome, record = _run(write, _ftp_values(ftp_server))
    assert outcome.status == "success", outcome.error_message
    assert (folder / "in" / "new.txt").read_bytes() == b"hi 7"
    assert record.outputs["main"][0]["json"] == {"path": "/in/new.txt", "size": 4}


def test_an_object_or_a_yes_is_written_as_everywhere_else(ftp_server, folder, cleanup):  # noqa: F811
    """A write block wrote Python's words, {'a': True}."""
    for given, written in ({"a": True, "b": "é"}, '{"a": true, "b": "é"}'), (True, "true"), (None, ""):
        write = _step({"use": "ftp", "operation": "write", "path": "/in/new.txt", "content": "{{ json.what }}"}, "ftp",
                      hosts=("127.0.0.1",))
        outcome, _record = _run(write, _ftp_values(ftp_server), {"json": {"what": given}})
        assert outcome.status == "success", outcome.error_message
        assert (folder / "in" / "new.txt").read_text(encoding="utf-8") == written


def test_a_file_over_the_limit_is_refused(ftp_server, folder, cleanup, monkeypatch):  # noqa: F811
    monkeypatch.setattr(protocols, "READ_BYTES", 3)
    read = _step({"use": "ftp", "operation": "read", "path": "/in/a.txt"}, "ftp", hosts=("127.0.0.1",))
    outcome, _record = _run(read, _ftp_values(ftp_server))
    assert outcome.status == "error"


def test_try_runs_a_protocol_block_with_its_secret_masked(ftp_server, folder, cleanup):  # noqa: F811
    from flowyard.custom_steps import runtime

    step = _step({"use": "ftp", "operation": "list", "path": "/in"}, "ftp", hosts=("127.0.0.1",))
    values = _ftp_values(ftp_server)
    trace = []
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("c", step.type, "Proto", {"folder": "/in"}, 200), credentials={"auth": 5})],
                      [edge("m", "c")])
    shared = {"trace": trace, "trace_secrets": [PASSWORD]}
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}],
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda _chosen: values, shared=shared),
                       on_step=lambda _record: None)
    assert outcome.status == "success", outcome.error_message
    assert [entry["use"] for entry in trace] == ["ftp"]
    assert {one["name"] for one in trace[0]["got"]} >= {"a.txt", "b.csv"}
    assert PASSWORD not in str(trace) and runtime.TRACE_CHARS


def test_a_block_is_asked_as_the_built_in_step_asks_it():
    """The built-in steps' own `param` got one more setting (`dates`) and every SQL block failed with a TypeError, in
    every run (audit of 24. 12. 2026): made-up steps never saw it."""
    ours, theirs = (inspect.signature(one.param) for one in (protocols._Given, StepContext))
    assert list(ours.parameters) == list(theirs.parameters)
    assert [one.kind for one in ours.parameters.values()] == [one.kind for one in theirs.parameters.values()]


@needs_pg
def test_a_sql_block_runs_on_a_real_database(cleanup):
    account = {"host": _pg_host(), "port": "", "database": "postgres", "user": _pg_user(), "password": pg_password(),
               "ssl": "disable"}
    values = Values(account, [account["host"]], "postgres", "Mine")
    step = _step({"use": "sql", "query": "SELECT %s::int AS n, %s::date AS day",
                  "parameters": ["{{ json.n }}", "2026-12-25"]}, "sql", hosts=(account["host"],))
    outcome, record = _run(step, values, item={"json": {"n": 7}}, allowed=(account["host"],))
    assert outcome.status == "success", outcome.error_message
    assert [one["json"] for one in record.outputs["main"]] == [{"value": [{"n": 7, "day": "2026-12-25"}]}]
