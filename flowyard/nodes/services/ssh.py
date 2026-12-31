# SPDX-License-Identifier: AGPL-3.0-or-later
"""SSH command (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 4): runs a command over the SSH of
its credential and gives its output, errors and exit code (1 MB each, `cut` says which is longer), without the blanks and the
ends of lines around them: what `echo exists` prints is "exists". The run's time and Cancel end one that never does; a
command that fails fails the step unless told not to."""
from __future__ import annotations

import time
from typing import Any

import paramiko

from ...engine import StepFailed
from ...engine.alike import trimmed
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from . import connected, seconds_left, words
from .sshconnect import connect

ENDED_WITH = N_("The command ended with code {code}: {errors}")
NO_COMMAND = N_("Fill in the command.")
TOO_LONG = N_("The command did not end in time. It may still be running on the server.")
CUT = N_("Only the first 1 MB of what the command printed is kept: see “cut” in the item.")
MAX_OUTPUT = 2**20
LAST_WORDS = 3.0  # seconds without a word after the command ended, and in all
LONGEST_WORDS = 10.0


class Ssh(NodeType):
    type = "ssh"
    section = "servers"
    label = N_("SSH command")
    description = N_("Runs a command over SSH, waits until it ends and gives what it printed.")
    group = "action"
    credential_slots = [{"name": "server", "label": N_("Server"), "types": ["ssh"]}]
    params = [
        {"name": "command", "label": N_("Command"), "kind": "text", "default": "", "required": True, "lines": 4,
         "code": True, "holds": "shell",
         "hint": N_("Insert adds | shell_quote to a value. Then sh, bash, zsh and fish take it as plain text. The step waits until the command ends.")},
        {"name": "fail_on_error", "label": N_("Fail when the command fails"), "kind": "switch", "default": True,
         "hint": N_("Off: the step goes on, with the exit code in the item.")},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("server")
        command = ctx.text("command", index)
        if not command:
            raise StepFailed(NO_COMMAND)
        with connected(ctx, values, (paramiko.SSHException, OSError, EOFError), TOO_LONG) as held:
            transport = connect(ctx, values, held)
            try:
                channel = transport.open_session(timeout=seconds_left(ctx))
                channel.exec_command(command)
                printed, cut = _printed(ctx, channel)
                code = channel.recv_exit_status()
            finally:
                transport.close()
        output, errors = (trimmed(one.decode("utf-8", "replace")) for one in printed)
        if code != 0 and ctx.param("fail_on_error", index):
            raise StepFailed(ENDED_WITH, code=code, errors=words(errors, values))
        if cut:
            ctx.say(CUT)
        said = {"output": output, "errors": errors, "exit_code": code, **({"cut": cut} if cut else {})}
        return {"main": [{**item, "json": {**item.get("json", {}), "command": said}}]}


def _printed(ctx: StepContext, channel: paramiko.Channel) -> tuple[list[bytearray], list[str]]:
    """What the command prints until it ended and all of it came: its output and its errors, and which of them is cut. The
    exit code may come before the last of them (RFC 4254, 6.10); from then on they have LAST_WORDS without a word, and
    LONGEST_WORDS in all, as what the command left in the background may talk for ever."""
    printed: list[bytearray] = [bytearray(), bytearray()]
    cut: list[str] = []
    ways = ((channel.recv_ready, channel.recv, "output"), (channel.recv_stderr_ready, channel.recv_stderr, "errors"))
    heard, code_came = 0.0, None
    while True:
        if ctx.over():
            raise StepFailed(TOO_LONG)
        if code_came is None and channel.exit_status_ready():
            code_came = time.monotonic()
        whole, quiet = channel.eof_received or channel.closed, True  # asked before the rest is read
        for kept, (ready, read, name) in zip(printed, ways):
            if ready():
                kept += read(65536)
                heard, quiet = time.monotonic(), False
                if len(kept) > MAX_OUTPUT:
                    del kept[MAX_OUTPUT:]
                    cut += [] if name in cut else [name]
        now = time.monotonic()
        if code_came is not None and (now - code_came > LONGEST_WORDS or quiet and (
                whole or now - max(heard, code_came) > LAST_WORDS)):
            return printed, cut
        if quiet:
            time.sleep(0.02)


STEPS: tuple[type[NodeType], ...] = (Ssh,)
