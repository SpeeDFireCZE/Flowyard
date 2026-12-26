# SPDX-License-Identifier: AGPL-3.0-or-later
"""Work that is done apart from the server, in a process of its own: the JavaScript of Code and of custom steps
(code_child.py), a page of HTML (page_child.py). What somebody else wrote may take any time and any memory there, and
code that runs in Python or C answers neither to the run's time nor to Cancel.

The script runs with an empty environment, a gigabyte of memory at most and no file of the server's but its two pipes:
each line it reads is a message in JSON, each it writes an answer to one. Flowyard keeps the clock."""
from __future__ import annotations

import contextlib
import json
import os
import select
import subprocess
import sys
import time
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..engine import StepFailed

MEMORY = 2**30
MOST = 64 * 2**20 + 4096  # of an answer: what a step may give (engine/walk.py), and what is around it
LOOK_SECONDS = 0.2  # how often a wait looks at the run's Cancel and time


def _end(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.kill()
    process.wait(5)
    for pipe in (process.stdin, process.stdout):
        pipe.close()


class Apart:
    """The process of one script. `ended()` ends it (StepContext.close does, when the step is done); it has ended by
    itself after an answer that did not come. `late`, `gone` and `large`: what is said then (N_)."""

    def __init__(self, script: Path, *, late: str, gone: str, large: str) -> None:
        self.late, self.gone, self.large = late, gone, large
        self.process = subprocess.Popen([sys.executable, "-I", str(script)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={}, close_fds=True)
        self.ended = weakref.finalize(self, _end, self.process)
        with contextlib.suppress(ImportError, AttributeError, OSError, ValueError):  # not every system limits another
            import resource

            resource.prlimit(self.process.pid, resource.RLIMIT_AS, (MEMORY, MEMORY))
        self.answers = select.poll()  # select() takes no file numbered 1024 or more: a stranger's idle connections make
        self.answers.register(self.process.stdout, select.POLLIN)  # such numbers (audit of 24. 12. 2026)

    def ask(self, message: dict[str, Any], seconds: float, pause: Callable[[float], None] | None = None) -> Any:
        """The answer to a message, within `seconds` of the wall clock; StepFailed, and the process ended, when it does
        not come. `pause`: the walk's, which raises for a run that is cancelled or out of time."""
        try:
            self.process.stdin.write(json.dumps(message).encode() + b"\n")
            self.process.stdin.flush()
            return json.loads(self._line(time.monotonic() + seconds, pause))
        except (OSError, ValueError):  # a pipe nobody reads; no JSON
            self.ended()
            raise StepFailed(self.gone) from None
        except BaseException:
            self.ended()
            raise

    def _line(self, until: float, pause: Callable[[float], None] | None) -> bytes:
        kept = bytearray()
        while not kept.endswith(b"\n"):
            left = until - time.monotonic()
            if left <= 0:
                raise StepFailed(self.late)
            if pause is not None:
                pause(0)
            if self.answers.poll(1000 * min(LOOK_SECONDS, left)):
                chunk = os.read(self.process.stdout.fileno(), 2**20)
                if not chunk:
                    raise StepFailed(self.gone)
                kept += chunk
                if len(kept) > MOST:
                    raise StepFailed(self.large)
        return bytes(kept)
