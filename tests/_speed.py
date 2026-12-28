# SPDX-License-Identifier: AGPL-3.0-or-later
"""How fast this machine is. A test that something takes no longer than a second was measured on one machine: GitHub's are
several times slower at times, and a release failed there by 0.07 s."""
from __future__ import annotations

import functools
import json
import time

HERE = 0.22  # seconds the work below took on the machine of the limits


@functools.cache
def slower() -> float:
    """How many times slower than that machine this one is, by itself or for all that runs beside; never less than 1. A limit
    of time is so many times longer."""
    began = time.perf_counter()
    for _ in range(3):
        json.loads(json.dumps([[number, str(number), {"a": number}] for number in range(60_000)]))
    return max(1.0, (time.perf_counter() - began) / HERE)
