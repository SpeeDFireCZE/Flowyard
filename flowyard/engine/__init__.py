# SPDX-License-Identifier: AGPL-3.0-or-later
"""The engine of runs (design of runs, B2): walk.run() walks a definition from the step a run
starts with, items.py holds what an item is, expressions.py the {{ }} sandbox. The engine knows
nothing of the web or the database: the queue (flowyard/runs) gives it a RunContext and writes
each step's record as it comes."""
from __future__ import annotations

from typing import Any

from .. import i18n
from ..strict_json import whole


class StepFailed(Exception):
    """A step's work failed for one item (or for the whole batch of a batch step). `message` is a
    translation key; `values` fill its placeholders when it is read (a service's own words among them: whole)."""

    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message)
        self.message = message
        self.values = {name: whole(value) if type(value) is str else value for name, value in values.items()}  # not of a Beginning (explained.py)
        self.item: int | None = None  # which item failed, and at which try (walk.attempt)
        self.attempt = 1

    def words(self) -> str:
        """The sentence with its values, in English: for the log and as a part of another sentence."""
        return i18n.translate_with(self.message, i18n.SOURCE_LANGUAGE, **self.values)

    def said(self) -> dict[str, Any]:
        """As the values of a sentence with a place for {why_said}, which is read in the reader's language."""
        return {**self.values, "why_said": self.message}


class WaitForAnswer(Exception):
    """Raised by a step to pause the run at it (plan 35: Approval): the walk keeps what the run made so far and
    stops with the outcome "waiting"; a later resume runs the step again with StepContext.wake set, and with what it
    kept in StepContext.kept."""

    def __init__(self) -> None:
        super().__init__("waiting")
        self.kept: dict[str, Any] = {}  # the step's StepContext.kept, filled in by the walk


def settings_of(node: dict[str, Any]) -> dict[str, Any]:
    """A step's settings (turned off, On error, Retry, Action on failure); none where they are no object, as in a draft
    or a definition not checked yet."""
    found = node.get("settings")
    return found if isinstance(found, dict) else {}


def is_off(node: dict[str, Any]) -> bool:
    """A step turned off (the owner, 4. 12.): a run passes its items on without running it."""
    return settings_of(node).get("disabled") is True


def listed(definition: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """The steps, packages or notes of a definition (`key`) that are objects; none where it has no list of them."""
    found = definition.get(key)
    return [one for one in found if isinstance(one, dict)] if isinstance(found, list) else []
