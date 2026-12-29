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


NESTED = {"plus": "(" * 18 + "a" + ")+" * 18, "lazy": "(?:" * 22 + "a" + ")+?" * 22, "possessive": "(?:" * 18 + "a" + ")++" * 18, "some": "(?:" * 18 + "a" + "){1,3}" * 18, "groups": "(" * 200 + "a" + ")" * 200 + "{9999}"}


@pytest.mark.parametrize("pattern", ("a{99999999}", "x*[ab]{99999999,}", "(?:a{1000}){1000}", "(?:(?:a{50}b|c{30}){40}d){15}", "(?x) (?:ab) { 9 9 9 # of them}\n 9 9 9 9 }", "(?V1)(?:[a[(]]{300}){150}", "(?=a{40000})", "[)]{40000}", *NESTED.values()),
                         ids=lambda pattern: pattern if len(pattern) < 40 else pattern[:12] + "…" + pattern[-8:])
def test_a_pattern_that_repeats_too_much_is_refused_before_it_is_compiled(pattern):
    """What has to come so many times the library writes out so many times: 14 letters took all the memory of the server in a second
    (review of plans 93 and 94)."""
    began = time.monotonic()
    with pytest.raises(patterns.PatternFailed, match="requires too many repetitions"):
        patterns.test("aaa", pattern)
    assert time.monotonic() - began < 1 * slower()


def test_what_may_come_many_times_is_no_repetition_that_is_required():
    """Only what has to: the most common of long patterns stay as they were."""
    text = "a" * 5000
    for pattern in ("^.{0,100000}$", "^a{1,99999999}$", "^(?:a{0,1000}){0,1000}$", "^.{5000}$", "(?x) ^ a { 5 0 0 0 } $", r"^(?:\w{10}){100}", "(?i)^A{5,}$", "^[A-Za-z0-9 .,]{2000}", "^[A-Za-z0-9+/]{4096}", "^(((a+)+)+)+$", "a{10000}|a"):
        assert patterns.test(text, pattern), pattern
    uuid = "-".join(f"[0-9a-f]{{{count}}}" for count in (8, 4, 4, 4, 12))
    assert patterns.extract("ids 0b0e4a3c-1111-4222-8333-0123456789ab, 1b0e4a3c-1111-4222-8333-0123456789ab", f"({uuid}), ({uuid})", 2).startswith("1b")
    assert patterns.extract("a;" * 40 + "x", "^(?:[^;]*;){12}[^;]*;(?:[^;]*;){18}(?:[^;]*;){9}(.*)", 1) == "x"


def test_a_large_pattern_is_not_kept_hundreds_of_times():
    """Two caches held each pattern: ours 256, the library's 500; of large ones a few are kept now, and once."""
    import regex

    patterns._small.cache_clear()
    patterns._large.cache_clear()
    before = len(regex._main._cache)
    for one in range(300):
        assert patterns.test(chr(0x4E00 + one) * 9, chr(0x4E00 + one) + "{9}") and (one % 30 or not patterns.test("a", chr(0x4E00 + one) + "{9999}"))
    assert patterns._small.cache_info().currsize <= 256 and patterns._large.cache_info().currsize <= 4 and len(regex._main._cache) == before


def test_groups_that_repeat_over_a_long_text_do_not_fill_the_memory():
    """The library keeps every match of a group that repeats, a gigabyte of them in a second."""
    text, nested = "a" * 1_000_000, "(?:" + "(" * 30 + "a" + ")" * 30 + ")*b?"
    began = time.monotonic()
    with pytest.raises(patterns.PatternFailed, match="took longer than 0.25 s"):
        patterns.test(text, nested)
    assert time.monotonic() - began < 0.8 * slower()
    assert patterns.test(text, "(?:" * 11 + "a" + ")*" * 11) and patterns.extract("k=1;long=22;", r"^(?:(\w+)=(\w+);)+$", 2) == "22"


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
