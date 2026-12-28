# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a step's record keeps of its items (plan 20): those from the start that fit
the run's store, and how many there were; the batches of a loop's step join into one record."""
from __future__ import annotations

from typing import Any

from . import items as item_tools


class Kept:
    """What a record keeps of items: those from the start that fit the run's store (`left` bytes), and how
    many there were; the batches of a loop join into one (plan 20)."""

    def __init__(self, left: int) -> None:
        self.items: list[Any] = []
        self.count = 0
        self.left = left

    def add(self, items: list[Any]) -> Kept:
        self.count += len(items)
        for one in items:
            if self.left <= 0:
                break
            size = item_tools.size_of(one)
            if size > self.left:  # once one is left out, none after it: the items from the start
                self.left = 0
                break
            self.items.append(dict(one))  # without the items it was made of (links.py), which would stay with it
            self.left -= size
        return self

    def join(self, other: Kept) -> None:
        """Another batch's: still only the items from the start (once one was left out, none after it)."""
        complete = len(other.items) == other.count
        count = self.count
        self.add(other.items)
        self.count = count + other.count
        if not complete:
            self.left = 0


def join(entry: dict[str, Any], more: dict[str, Any]) -> None:
    """The record of another batch of a loop's step, into the one of the batches before."""
    if more["status"] != "skipped":  # the later one that ran: a package tried again after an error succeeded
        entry["status"] = more["status"]
    entry["finished"], entry["duration"] = more["finished"], entry["duration"] + more["duration"]
    entry["error"] = entry["error"] or more["error"]
    entry["times"] += more["times"]
    entry["input"].join(more["input"])
    for name, other in more["outputs"].items():
        if name in entry["outputs"]:
            entry["outputs"][name].join(other)
        else:
            entry["outputs"][name] = other
