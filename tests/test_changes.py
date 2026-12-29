# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 91: the filters the window of a value writes, one for one change (flowyard/engine/changes.py): what each gives, that nothing
gives nothing, and what they say when they cannot."""
from __future__ import annotations

import math
import time
import tracemalloc
from datetime import UTC, datetime

import pytest

from flowyard.engine import changes, limits
from flowyard.engine.explained import Explained
from flowyard.engine.expressions import ExpressionError, default_engine
from tests._speed import slower

DATA = {"odd": [{"unit.price": 6, "2026": "b", "a,b": 1}, {"unit.price": 5, "2026": "a"}, {}], "url": "https://example.com/files/report.pdf", "name": "  Ada Lovelace ", "price": "12,50", "big": "1 250,50", "n": 7, "half": 2.5, "nothing": None,
        "tags": ["c", "a", "b"], "rows": [{"id": 1, "who": {"name": "Ada"}}, {"id": 2, "who": {"name": "Bob"}}], "a.b": 5, "when": "2026-12-28T10:15:00Z",
        "text": "Order INV2026 of ada@example.com. for 1 250,50 Kč: see https://example.com/a?b=c."}


def gives(source, **more):
    return default_engine.evaluate("{{ " + source + " }}", {"json": DATA, "now": datetime(2026, 12, 28, 23, 30, tzinfo=UTC), **more})


@pytest.mark.parametrize("source, expected", [
    # a text in pieces, an element of a list, a letter, a field
    ("json.url | split('/')", ["https:", "", "example.com", "files", "report.pdf"]), ("json.url | split('/') | last", "report.pdf"), ("json.n | split('.')", ["7"]),
    ("'a, b' | split(', ') | first", "a"), ("'a\\nb' | split('\\n')", ["a", "b"]), ("'' | split(',')", [""]), ("json.half | split('.') | last", "5"),
    ("json.url | split('/') | at(2)", "example.com"), ("json.tags | at(-1)", "b"), ("json.tags | at(9)", None), ("json.name | at(2)", "A"),
    ("json.rows | first | at('id')", 1), ("json.rows | at(1) | at('who.name')", "Bob"), ("json | at('a.b')", 5), ("json | at('gone')", None), ("json.rows | at(1) | at('who') | at('gone.x')", None),
    # when it is empty: 0 and no are something
    ("json.nothing | if_empty('x')", "x"), ("json.missing | if_empty(json.n)", 7), ("'' | if_empty('x')", "x"), ("[] | if_empty([1])", [1]), ("0 | if_empty(5)", 0), ("false | if_empty('x')", False), ("' ' | if_empty('x')", " "),
    # some of the characters
    ("json.url | cut(0, 5)", "https"), ("json.url | cut(-3)", "pdf"), ("json.url | cut(8, 15)", "example"), ("json.tags | cut(1)", ["a", "b"]), ("12345 | cut(0, 2)", "12"),
    # around it, up to a length
    ("json.n | pad(4)", "0007"), ("json.n | pad(4, ' ')", "   7"), ("'12345' | pad(3)", "12345"), ("json.n | wrap('No. ', '!')", "No. 7!"), ("json.n | wrap(after=' pcs')", "7 pcs"),
    ("json.nothing | wrap('a', 'b')", "ab"), ("json.half | wrap(json.n)", "72.5"), ("true | wrap('', '')", "true"),
    # found in a text
    ("json.text | extract('email')", "ada@example.com"), ("json.text | extract('url')", "https://example.com/a?b=c"), ("json.text | extract('number')", "2026"),
    ("'for 1 250,50 Kč' | extract('number') | amount", 1250.5), ("'at -5 °C' | extract('number')", "-5"), ("'1.250,50 €' | extract('number') | amount", 1250.5), ("'$1,250.50' | extract('number') | amount", 1250.5), ("'1 000 000 Kč' | extract('number') | amount", 1000000), ("'12 3456' | extract('number')", "12"), ("'10-20' | extract('number')", "10"), ("json.text | extract('INV[0-9]+')", "INV2026"), ("'none' | extract('number')", ""),
    # the whole number, however its thousands stand apart
    ("'Total: $1,250,000' | extract('number') | amount", 1250000), ("'Celkem 1.250.000 Kč' | extract('number')", "1.250.000"), ("\"CHF 1'250.50\" | extract('number') | amount", 1250.5), ("'1’250’000' | amount", 1250000),
    ("'at −5,5 °C' | extract('number') | amount", -5.5), ("'v1.25.3' | extract('number')", "1.25"), ("'1,25,3' | extract('number')", "1,25"), ("'12,5000' | extract('number')", "12,5000"),
    # the lines of a text, also of one written on Windows
    ("'a\r\nb\nc' | split('\n')", ["a", "b", "c"]),
    # a list: a field of each, in order, each once; any names, as the steps have them
    ("json.rows | pluck('id')", [1, 2]), ("json.rows | pluck('who.name')", ["Ada", "Bob"]), ("json.odd | pluck('unit.price')", [6, 5, None]), ("json.odd | pluck('2026')", ["b", "a", None]), ("json.odd | pluck('a,b')", [1, None, None]),
    ("json.odd | ordered('unit.price') | pluck('unit.price')", [5, 6, None]), ("json.odd | ordered('2026', reverse=true) | pluck('2026')", ["b", "a", None]), ("['10', '9', '1'] | ordered", ["1", "9", "10"]),
    ("[3, none, 1, 'b', 'A', '2'] | ordered", [1, "2", 3, "A", "b", None]), ("[{'a': 2}, {'a': 1}] | ordered", [{"a": 1}, {"a": 2}]), ("['12,5', '3'] | ordered", ["3", "12,5"]), ("[] | ordered", []),
    ("['aB1', 'AB1', 'aB1'] | distinct", ["aB1", "AB1"]), ("[{'a': 1, 'b': 2}, {'b': 2, 'a': 1}, 1, 1.0, '1', none, none] | distinct", [{"a": 1, "b": 2}, 1, 1.0, "1", None]), ("json.odd | distinct('x') | length", 1),
    # numbers, as people write them too, and with no dust of floating points behind them
    ("json.price | amount", 12.5), ("json.big | amount", 1250.5), ("'7' | amount", 7), ("0.1 | plus(0.2)", 0.3), ("json.price | plus(json.n)", 19.5), ("json.n | minus('0,5')", 6.5), ("json.price | times(1.21)", 15.125),
    ("json.n | times(3)", 21), ("json.n | divided_by(2)", 3.5), ("6 | divided_by(3)", 2), ("1 | divided_by(3) | rounded(2)", 0.33), ("10 | times(1.1)", 11), ("9007199254740993 | plus(1)", 9007199254740994),
    ("json.half | rounded", 3), ("-2.5 | rounded", -3), ("0.125 | rounded(2)", 0.13), ("1.005 | rounded(2)", 1.01), ("2.1 | rounded(0, 'up')", 3), ("-2.1 | rounded(0, 'up')", -2), ("2.9 | rounded(0, 'down')", 2),
    ("-2.1 | rounded(0, 'down')", -3), ("1234 | rounded(-2)", 1200), ("json.price | rounded(1)", 12.5), ("12 | rounded(2)", 12),
    # dates
    ("json.when | date('DD.MM.YYYY')", "28.12.2026"), ("json.when | date('DD.MM.YYYY HH:mm', 'Europe/Prague')", "28.12.2026 11:15"), ("json.when | date", "2026-12-28T10:15:00+00:00"), ("now | date('YYYY-MM-DD', 'Europe/Prague')", "2026-12-29"),
    ("'28.12.2026' | date('YYYY-MM-DD', written_as='DD.MM.YYYY')", "2026-12-28"), ("0 | date('YYYY')", "1970"), ("1798453800 | date('YYYY-MM-DD')", "2026-12-28"), ("'Sun, 27 Dec 2026 23:30:00 GMT' | date('DD.MM.')", "27.12."),
])
def test_what_each_change_gives(source, expected):
    found = gives(source)
    assert found == expected and type(found) is type(expected)


@pytest.mark.parametrize("change", ["split('/')", "at(0)", "at('a')", "cut(1)", "pad(3)", "date('YYYY')", "split('/') | last | upper", "split(',') | at(3) | default('x')"])
def test_nothing_gives_nothing(change):
    for source in ("json.nothing", "json.missing", "json.missing.deeper"):
        assert gives(f"{source} | {change}") == ("x" if "default" in change else "" if "upper" in change else None), (source, change)


@pytest.mark.parametrize("source, said", [
    ("json.name | amount", "“  Ada Lovelace ” is not a number."), ("json.price | plus('x')", "“x” is not a number."), ("json.missing | plus(1)", "There is no “missing” in the data."),
    ("json.n | times(json.missing)", "There is no “missing” in the data."), ("json.nothing | rounded", "The value is empty: there is nothing to work with."), ("true | plus(1)", "“true” is not a number."),
    ("json.tags | amount", "“[\"c\", \"a\", \"b\"]” is not a number."), ("'1,250' | amount", "“1,250” is not a number."), ("json.n | divided_by(0)", "Cannot divide by zero."),
    ("json.tags | split(',')", "A text is needed here, not a list or an object."), ("json | pad(3)", "A text is needed here, not a list or an object."), ("json.url | split('')", "Enter what to split the text by."),
    ("json.n | pad(3, 'ab')", "Pad with a single character."), ("json.n | at(0)", "Only a list, a text and an object have parts."), ("json.name | date", "“Ada Lovelace” is no date."), ("json.when | date('YYYY', 'Mars/Base')", "The time zone “Mars/Base” is unknown."),
    ("json.tags | rounded(0, 'sideways')", "“[\"c\", \"a\", \"b\"]” is not a number."), ("json.nothing | join(',')", "The value is empty: there is nothing to work with."), ("json.nothing | length", "The value is empty: there is nothing to work with."),
    ("json.n | join(',')", "A list is needed here, but the value is not one."), ("json.n | length", "A list is needed here, but the value is not one."), ("json.nothing | last", "The value is empty: there is nothing to work with."),
    ("json.url | fromjson", "“https://example.com/files/report.pdf” is not JSON."), ("'' | fromjson", "“” is not JSON."), ("[3, 'a', 1] | sort", "Values of different kinds cannot be sorted together."),
    ("json.rows | at('id')", "Only an object has fields: parse the JSON of a text first, pick an element of a list."), ("json.url | at('id')", "Only an object has fields: parse the JSON of a text first, pick an element of a list."),
    ("json.n | pluck('id')", "A list is needed here, but the value is not one."), ("json.url | ordered", "A list is needed here, but the value is not one."), ("[3, none] | sort", "Values of different kinds cannot be sorted together."),
    ("[{'a': 1}] | unique | list", "Lists and objects cannot be compared here."), ("(10**4000) | times(10**400)", "The number is too large."), ("json.n | times(10**20000)", "The number is too large."), ("'1e400' | times(100)", "“1e400” is not a number."),
    ("json.when | date('Y' * 2000)", "A date's pattern has at most 1000 characters."), ("json.when | date('YYYY', written_as='a ' * 600)", "A date's pattern has at most 1000 characters."),
    ("json.url + json.n", "Join texts with “~”, not “+”."), ("json.n + json.url", "Join texts with “~”, not “+”."), ("json.nothing + 1", "The value is empty: there is nothing to work with."),
])
def test_what_cannot_be_done_is_said(source, said):
    with pytest.raises(Explained) as failed:
        gives(source)
    assert str(failed.value) == said


def test_a_long_value_is_cut_in_what_is_said():
    for change in ("amount", "date"):
        with pytest.raises(Explained) as failed:
            gives(f"json.long | {change}", json={"long": "x" * 100_000})
        assert len(str(failed.value)) < 200


@pytest.mark.parametrize("source", [
    '("a,"*500000) | split(",") | length', '("a"*1000000) | split("a"*500 ~ "b") | length', '("a"*1000000) | extract("email")', '("a@"*300000) | extract("email")', '("http://"*100000) | extract("url") | length',
    '("1 "*300000) | extract("number")', '("1"*300000) | extract("number") | length', '("a"*1000000) | pad(9999) | length', '("a"*1000000) | wrap("b"*1000000) | length', '("9"*1000000) | amount', '("1 000"*200000) | amount',
    '("9"*1000000) | date', '(10**4000) | times(10**4000) | rounded(100)', '("a."*1000) | at(0)', 'json.deep | at("a." * 100000)'])
def test_a_long_one_takes_no_time_and_no_memory(source):
    tracemalloc.start()
    began = time.thread_time()
    try:
        gives(source, json={"deep": {"a": {}}})
    except ExpressionError:
        pass
    took, most = time.thread_time() - began, tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert took < 3 * slower() and most < 1.5 * limits.MAX_EVALUATION_SIZE


@pytest.mark.parametrize("source", [" ~ ".join(['("a"*1000000)|wrap("b")'] * 70), '[' + ", ".join(['("a,"*300000)|split(",")'] * 40) + ']', '("a"*1000000)' + '|wrap("a"*1000000)' * 70, "1 | pad(50000000)", "1.5 | rounded(50000000)"])
def test_what_they_make_is_counted(source):
    with pytest.raises(ExpressionError, match="too much data|too large|larger than|decimals"):
        gives(source)


def test_every_number_is_one():
    for source in ("1e308 | times(1e308)", "json.x | plus(1)"):
        try:
            found = gives(source, json={"x": math.inf})
        except ExpressionError:
            continue
        assert isinstance(found, int) or math.isfinite(found)


def test_numbers_are_as_large_as_a_text_of_them():
    """Fourteen factors of 25 000 digits held the server for sixteen seconds: each was one call that nothing ends."""
    assert gives("(10**4000) | plus(1)") == 10**4000 + 1 and gives("(10**200 + 1) | times(3)") == 3 * (10**200 + 1)
    assert gives("(3 * (10**200 + 1)) | divided_by(3)") == 10**200 + 1 and gives("(10**200) | minus(1)") == 10**200 - 1
    began = time.thread_time()
    for source in (" | ".join(["(25000", *["times(10**25000)"] * 14]) + ") > 1", " | ".join(["(9**9000", *["divided_by(3)"] * 200]) + ") > 1", " | ".join(["(7", *["times(7)"] * 5000]) + ") > 1"):
        with pytest.raises(ExpressionError):
            gives(source)
    assert time.thread_time() - began < 2 * slower()


def test_a_long_list_of_large_things_is_ordered_within_the_budget():
    began = time.thread_time()
    data = {"rows": [{"n": str(number % 977), "t": "x" * 50} for number in range(60_000)], "few": [{"t": "x" * 2_000_000}] * 20}
    assert gives("json.rows | ordered('n') | length", json=data) == 60_000 and gives("json.rows | distinct('n') | length", json=data) == 977
    for change in ("ordered", "distinct", "ordered('t')"):
        with pytest.raises(ExpressionError, match="too much data"):
            gives(f"json.few | {change}", json=data)
    assert time.thread_time() - began < 6 * slower()


def test_a_list_may_hold_what_is_no_data():
    """The time now, a field that is not there: they stand in no JSON, and a list of them is a list."""
    assert gives("[now, now, json.gone, json.gone, 1] | distinct | length") == 3
    assert gives("[json.gone, now, 'b', none, 2, 'a'] | ordered | cut(0, 3)") == [2, "a", "b"]
    assert gives("[now, json.gone] | ordered | cut(1)") == [None]


def test_the_filters_are_the_ones_the_window_writes():
    assert set(changes.FILTERS) == {"amount", "at", "cut", "date", "distinct", "divided_by", "extract", "if_empty", "minus", "ordered", "pad", "pluck", "plus", "rounded", "split", "times", "wrap"}


def test_what_is_far_too_long_for_a_date_is_none_and_a_pattern_names_each_part_once():
    """Five megabytes read as a date took a hundred, and DD.DD was answered in Python's words (security review before 1.3.2)."""
    import tracemalloc

    tracemalloc.start()
    try:
        for value in ("ab " * 1_700_000, "a1, b2; " * 600_000):
            with pytest.raises(ExpressionError, match="is no date"):
                default_engine.evaluate("{{ json.v | date }}", {"json": {"v": value}})
        assert tracemalloc.get_traced_memory()[1] < 30_000_000
    finally:
        tracemalloc.stop()
    with pytest.raises(ExpressionError, match="“DD.DD.YYYY” names a part of the date twice"):
        default_engine.evaluate("{{ json.v | date('YYYY', written_as='DD.DD.YYYY') }}", {"json": {"v": "24.12.2026"}})
    assert default_engine.evaluate("{{ json.v | date('MM', written_as='DD%MM%YYYY') }}", {"json": {"v": "24%12%2026"}}) == "12"
