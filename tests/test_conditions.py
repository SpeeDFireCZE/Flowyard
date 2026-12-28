# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 76, task 1 (the owner, 11. 12. 2026): IF's conditions gain does not contain, starts with, ends with and is not
empty, in the order the step's window offers them; IF, Filter, Switch, the triggers and the forms share them."""
from __future__ import annotations

import pytest

from flowyard.engine import StepFailed
from flowyard.nodes.conditions import OPERATOR_LABELS, OPERATORS, compare


def test_the_conditions_in_their_order_each_with_its_words():
    assert OPERATORS == ["equals", "not_equals", "contains", "not_contains", "starts_with", "not_starts_with", "ends_with", "not_ends_with",
                         "greater", "at_least", "less", "at_most", "is_empty", "is_not_empty", "matches", "not_matches"]
    assert set(OPERATOR_LABELS) == set(OPERATORS)


@pytest.mark.parametrize(("operator", "left", "right", "holds"), [
    ("not_contains", "invoice 42", "42", False), ("not_contains", "invoice", "42", True),
    ("not_contains", None, "x", True), ("not_contains", ["a", "b"], "c", True), ("not_contains", ["a", 5], "5", False),
    ("starts_with", "Faktura 12", "Faktura", True), ("starts_with", "Re: Faktura", "Faktura", False),
    ("starts_with", 12345, "12", True), ("starts_with", None, "x", False), ("starts_with", True, "tr", True),
    ("ends_with", "report.pdf", ".pdf", True), ("ends_with", "report.pdf", ".PDF", False), ("ends_with", None, "", False),
    ("is_not_empty", "x", "", True), ("is_not_empty", "", "", False), ("is_not_empty", [], "", False),
    ("is_not_empty", None, "", False), ("is_not_empty", 0, "", True),
    ("at_least", 100, "100", True), ("at_least", 99.5, 100, False), ("at_least", "100.50", 100, True), ("at_most", 100, "100", True), ("at_most", 100.5, 100, False), ("at_most", "2026-12-28", "2026-12-28", True),
    ("not_starts_with", "Re: Faktura", "Faktura", True), ("not_starts_with", "Faktura 12", "Faktura", False), ("not_starts_with", None, "x", True), ("not_ends_with", "report.pdf", ".pdf", False), ("not_ends_with", "report.PDF", ".pdf", True),
])
def test_the_new_conditions(operator, left, right, holds):
    assert compare(operator, left, right) is holds


@pytest.mark.parametrize(("operator", "says"), [("at_least", "is at least"), ("at_most", "is at most"), ("greater", "is greater than")])
def test_what_cannot_be_compared_is_said_with_the_condition_that_was_asked(operator, says):
    with pytest.raises(StepFailed) as refused:
        compare(operator, None, 5)
    assert refused.value.values == {"left": "", "right": "5", "operator_label": says}


def test_only_when_rows_of_a_trigger_are_checked():
    from flowyard import definitions
    from tests._engine import definition, node

    trigger = node("t", "telegramTrigger", "Chat", {"only_when": [{"field": "text", "operator": "starts_with",
                                                                     "value": "/order"}], "only_combine": "any"})
    flow = definition([trigger], [])
    assert not [one for one in definitions.check(flow, full=False)[0] if one.node_id == "t" and one.field == "only_when"]
    trigger["params"]["only_when"] = [{"field": "subject", "operator": "equals", "value": "x"}]  # a mail's field
    assert [one.field for one in definitions.check(flow, full=False)[0] if one.node_id == "t"] == ["only_when"]
