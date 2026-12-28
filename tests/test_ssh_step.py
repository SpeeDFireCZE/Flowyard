# SPDX-License-Identifier: AGPL-3.0-or-later
"""SSH command (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 4)."""
from __future__ import annotations

import io
import time

import paramiko
import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from tests._engine import context, definition, edge, node
from tests._speed import slower
from tests.fakes.ssh import PASSWORD, USER, SshServer

CLIENT_KEY = paramiko.RSAKey.generate(2048)


@pytest.fixture
def server(tmp_path):
    running = SshServer(tmp_path, client_key=CLIENT_KEY)
    yield running
    running.stop()


def run(server, params, extra=None, seconds=30, **more):
    values = Values({"host": "127.0.0.1", "port": str(server.port), "user": USER, "password": PASSWORD, "host_key": "",
                     **(extra or {})}, ["127.0.0.1"], "ssh", "Box")
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("s", "ssh", "Command", params, 200), credentials={"server": 4})], [edge("m", "s")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"who": "Bob"}}],
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda _id: values,
                                       deadline=time.monotonic() + seconds, **more), on_step=records.append)
    return outcome, records[-1]


def test_a_command_gives_its_output_and_exit_code(server):
    outcome, record = run(server, {"command": "echo hello {{ json.who }}"})
    assert outcome.status == "success"
    assert record.outputs["main"][0]["json"]["command"] == {"output": "hello Bob\n", "errors": "", "exit_code": 0}


def test_a_failed_command_fails_the_step_unless_told_not_to(server):
    outcome, record = run(server, {"command": "fail"})
    assert (outcome.status, record.error["message"], record.error["values"]) == \
        ("error", "The command ended with code {code}: {errors}", {"code": 3, "errors": "it failed\n"})
    outcome, record = run(server, {"command": "fail", "fail_on_error": False})
    assert outcome.status == "success" and record.outputs["main"][0]["json"]["command"]["exit_code"] == 3


def test_a_private_key_signs_in(server):
    pem = io.StringIO()
    CLIENT_KEY.write_private_key(pem)
    outcome, _record = run(server, {"command": "echo key"}, extra={"password": "", "private_key": pem.getvalue()})
    assert outcome.status == "success"


def test_a_command_that_never_ends_is_cut_by_the_run_s_time(server):
    started = time.monotonic()
    outcome, record = run(server, {"command": "sleep"}, seconds=2)
    assert outcome.status == "error" and time.monotonic() - started < 10 * slower()
    assert record.error["message"] in ("The command did not end in time.", "The run took longer than {minutes} minutes.")


def test_the_output_keeps_a_megabyte(server):
    outcome, record = run(server, {"command": "big"}, store_bytes=8 * 2**20)  # the record keeps it all
    assert outcome.status == "success" and len(record.outputs["main"][0]["json"]["command"]["output"]) == 2**20


def test_a_wrong_host_key_names_the_server_s_and_an_unreadable_key_closes_the_connection(server, monkeypatch):
    """Review of plan 22: the key the server offered (its kind and fingerprint, nothing secret), so one sees which
    to compare; a private key that cannot be read leaves no connection open."""
    outcome, record = run(server, {"command": "echo hi"}, extra={"host_key": "SHA256:AAAAnotthekey"})
    assert record.error["message"] == "The server's key ({key}) is not the one of the credential."
    assert record.error["values"]["key"] == f"ssh-rsa {server.fingerprint()}"
    made = []
    real = paramiko.Transport

    def transport(*args, **kwargs):
        made.append(real(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(paramiko, "Transport", transport)
    outcome, record = run(server, {"command": "echo hi"}, extra={"password": "", "private_key": "not a key"})
    assert record.error["message"] == "The private key of the credential could not be read."
    steps = [one for one in made if not one.server_mode]  # the test's server makes transports too
    assert steps and not any(one.is_active() for one in steps)
