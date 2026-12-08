# SPDX-License-Identifier: AGPL-3.0-or-later
"""SSH command (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 4): runs a command over the SSH of
its credential and gives its output, errors and exit code (1 MB each); the run's time cuts one that never
ends; a command that fails fails the step unless told not to."""
from __future__ import annotations

import time
from typing import Any

import paramiko

from ...engine import StepFailed
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from . import failure
from .sshconnect import connect

ENDED_WITH = N_("The command ended with code {code}: {errors}")
NO_COMMAND = N_("Fill in the command.")
TOO_LONG = N_("The command did not end in time.")
MAX_OUTPUT = 2**20


class Ssh(NodeType):
    type = "ssh"
    section = "servers"
    label = N_("SSH command")
    description = N_("Runs a command over SSH and gives what it printed.")
    group = "action"
    credential_slots = [{"name": "server", "label": N_("Server"), "types": ["ssh"]}]
    params = [
        {"name": "command", "label": N_("Command"), "kind": "text", "default": "", "required": True, "lines": 4,
         "code": True},
        {"name": "fail_on_error", "label": N_("Fail when the command fails"), "kind": "switch", "default": True,
         "hint": N_("Off: the step goes on, with the exit code in the item.")},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("server")
        command = str(ctx.param("command", index) or "").strip()
        if not command:
            raise StepFailed(NO_COMMAND)
        transport = connect(ctx, values)
        try:
            channel = transport.open_session()
            channel.exec_command(command)
            output, errors = bytearray(), bytearray()
            while True:
                if time.monotonic() > ctx.run.deadline or ctx.run.cancelled():
                    raise StepFailed(TOO_LONG)
                while channel.recv_ready():
                    output += channel.recv(65536)
                while channel.recv_stderr_ready():
                    errors += channel.recv_stderr(65536)
                del output[MAX_OUTPUT:], errors[MAX_OUTPUT:]
                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break
                time.sleep(0.02)
            code = channel.recv_exit_status()
        except (paramiko.SSHException, OSError, EOFError) as error:
            raise failure(error) from None
        finally:
            transport.close()
        said = {"output": output.decode("utf-8", "replace"), "errors": errors.decode("utf-8", "replace"), "exit_code": code}
        if code != 0 and ctx.param("fail_on_error", index) not in (False, "false"):
            raise StepFailed(ENDED_WITH, code=code, errors=said["errors"][:500])
        return {"main": [{**item, "json": {**item.get("json", {}), "command": said}}]}


STEPS: tuple[type[NodeType], ...] = (Ssh,)
