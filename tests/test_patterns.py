# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regular expressions in steps (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18,
Task 8): five functions of expressions and the conditions "matches" and "does not match", with a time
limit, a pattern of at most 1000 characters and a text of at most 1 MB."""
from __future__ import annotations

import time

import pytest

from flowyard.engine import StepFailed, limits, patterns
from flowyard.engine.expressions import ExpressionError, default_engine
from flowyard.nodes.conditions import compare
from tests._speed import slower


def ev(source, **json):
    return default_engine.evaluate(source, {"json": json})


def test_the_five_functions():
    assert ev("{{ regex_test(json.a, '^Order-\\\\d+$') }}", a="Order-12") is True
    assert ev("{{ regex_test(json.a, '(?i)order') }}", a="ORDER") is True
    assert ev("{{ regex_extract(json.a, '\\\\d+') }}", a="Order-12 and 13") == "12"
    assert ev("{{ regex_extract(json.a, '(\\\\w+)@(\\\\w+)', 2) }}", a="mia@example") == "example"
    assert ev("{{ regex_extract(json.a, '(?P<user>\\\\w+)@', 'user') }}", a="mia@example") == "mia"
    assert ev("{{ regex_extract(json.a, 'x') }}", a="none here") == ""
    assert ev("{{ regex_extract_all(json.a, '\\\\d+') }}", a="1, 22 and 333") == ["1", "22", "333"]
    assert ev("{{ regex_replace(json.a, '(\\\\d+)-(\\\\d+)', '\\\\2-\\\\1') }}", a="12-34") == "34-12"
    assert ev("{{ regex_replace(json.a, '(?P<n>\\\\d)', '<\\\\g<n>>') }}", a="a1b2") == "a<1>b<2>"
    assert ev("{{ regex_split(json.a, '\\\\s*,\\\\s*') }}", a="a, b ,c") == ["a", "b", "c"]
    assert ev("{{ regex_test(json.a, '^$') }}", a=None) is True  # nothing is the empty text
    assert ev("{{ regex_extract(json.a, '\\\\d') }}", a=42) == "4"


def test_a_pattern_that_does_not_compile_or_a_group_that_is_not_there_says_so():
    with pytest.raises(ExpressionError, match="could not be used"):
        ev("{{ regex_test(json.a, '(') }}", a="x")
    with pytest.raises(ExpressionError, match="could not be used"):
        ev("{{ regex_extract(json.a, '(a)', 3) }}", a="a")


def test_a_catastrophic_pattern_ends_in_about_a_second():
    """Review Focus 4: backtracking that would take for ever ends with an error."""
    started = time.monotonic()
    with pytest.raises(ExpressionError, match="took longer than"):
        ev("{{ regex_test(json.a, '(a|aa)+$') }}", a="a" * 45 + "b")  # the library solves (a+)+$ at once
    assert time.monotonic() - started < 3 * slower()


def test_a_pattern_or_a_text_too_long_is_refused():
    with pytest.raises(ExpressionError, match="1000 characters"):
        ev("{{ regex_test(json.a, json.p) }}", a="x", p="a" * 1001)
    with pytest.raises(ExpressionError, match="1 MB"):
        ev("{{ regex_test(json.a, 'x') }}", a="x" * (2**20 + 1))


def test_the_conditions_matches_and_does_not_match():
    assert compare("matches", "Order-12", r"^Order-\d+$") is True
    assert compare("matches", "Invoice", r"^Order") is False
    assert compare("not_matches", "Invoice", r"^Order") is True
    with pytest.raises(StepFailed) as failed:
        compare("matches", "x", "(")
    assert failed.value.message == patterns.PATTERN_FAILED and failed.value.values["pattern"] == "("


# -- the review of plan 18 ---------------------------------------------------------------------------------
def test_what_a_regular_expression_gives_is_capped():
    """I1: replacements and every match of a text cannot grow without end."""
    with pytest.raises(ExpressionError, match="2 MB"):
        ev("{{ regex_replace(json.a, '', json.b) | length }}", a="a" * 10_000, b="b" * 10_000)
    with pytest.raises(ExpressionError, match="2 MB"):
        ev("{{ regex_extract_all(json.a, '(?=(.*))', 1) | length }}", a="a" * 10_000)
    with pytest.raises(ExpressionError, match="2 MB"):
        ev("{{ regex_split(json.a, '(?=(.*))') | length }}", a="a" * 10_000)


def test_one_evaluation_has_a_budget_of_time_for_its_regular_expressions(monkeypatch):
    """I2: the matches of one evaluation share PATTERNS_SECONDS (2 s); here 0.2 s, so the budget and
    not the 1 s of a match ends a match that would take minutes."""
    monkeypatch.setattr(limits, "PATTERNS_SECONDS", 0.2)
    started = time.thread_time()
    with pytest.raises(ExpressionError, match="took longer than"):
        ev("{{ regex_test(json.a, '(a|aa)+$') or regex_test(json.a, '(a|aa)+$') }}", a="a" * 45 + "b")
    assert time.thread_time() - started < 0.9 * slower()  # without the budget, the 1 s of each match


def test_a_list_or_an_object_is_matched_as_json():
    """M7: as Set fields writes them, not as Python writes them."""
    assert ev("{{ regex_test(json.tags, '^\\\\[\"x\"\\\\]$') }}", tags=["x"]) is True
    assert compare("matches", {"a": 1}, r'^\{"a": 1\}$') is True


def test_an_error_of_a_pattern_reads_as_a_sentence():
    """M8: no class name in it, and its own sentences are translated in a step's error."""
    with pytest.raises(ExpressionError) as failed:
        ev("{{ regex_test(json.a, json.p) }}", a="x", p="a" * 1001)
    assert "PatternFailed" not in str(failed.value)
    with pytest.raises(StepFailed) as stepped:
        compare("matches", "x", "a" * 1001)
    assert stepped.value.message == patterns.PATTERN_TOO_LONG
