# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 95 (the owner, 29. 12. 2026: a command printed "exists", Switch waited for "exists", and nothing fitted): what looks the
same in a step's window is the same to the steps that compare values, pair items by them and look for a field by its name."""
from __future__ import annotations

import html
import json
import shlex
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from flowyard.engine import walk
from flowyard.engine.alike import trimmed
from flowyard.engine.expressions import ExpressionError, default_engine
from flowyard.engine.fields import MISSING, at
from flowyard.engine.order import join_key
from flowyard.nodes import REGISTRY
from flowyard.nodes.base import StepContext
from flowyard.nodes.conditions import compare
from flowyard.nodes.values import names, put, same, written_names
from tests._engine import context, definition, edge, node
from tests._speed import slower
from tests.test_data_steps import rows, run_step
from tests.test_flow_steps import _merged

AROUND = ["exists\n", "exists\r\n\r\n", " exists", "exists ", "\t\n exists \n", "exists\u00a0"]  # "exists" to who looks


@pytest.mark.parametrize("value", AROUND)
def test_the_blanks_around_a_text_are_no_part_of_a_comparison(value):
    for left, right in ((value, "exists"), ("exists", value), (value, value + "\n"), ([value], ["exists"]), ({"a": value}, {"a": "exists"})):
        assert compare("equals", left, right) and not compare("not_equals", left, right), (left, right)
    assert compare("starts_with", value, "exi") and compare("ends_with", value, "sts") and compare("contains", [value], "exists")
    assert compare("at_least", value, "exists") and compare("at_most", value, "exists") and not compare("greater", value, "exists")
    assert compare("equals", value.replace("exists", "0"), "0") and compare("equals", value.replace("exists", "true"), "true")


@pytest.mark.parametrize(("text", "kept"), [
    (" Jan  Novák \n", "Jan  Novák"), ("\r\nDobrý den, pane Nováku.\r\n", "Dobrý den, pane Nováku."), ("a\u00a0b\u00a0", "a\u00a0b"), ("  a  b\n1  2  \n", "  a  b\n1  2"),
    ("První řádek\n\n  druhý  řádek\n\n", "První řádek\n\n  druhý  řádek"), (" \n ", ""), ("", ""), ("bez_mezer", "bez_mezer"),
    ("  \n \n  Hello\nworld\n", "  Hello\nworld"), ("\tb\n", "\tb"), ("a\t\n", "a\t"), ("a\tb\nc\t\n", "a\tb\nc\t")])  # a tab stands between the cells of a table
def test_only_the_blanks_before_and_behind_a_text_go_never_those_between_its_words(text, kept):
    """The owner, 29. 12.: "before and behind the text, not between the words, or a text without the spaces it should have would come of it"."""
    assert trimmed(text) == kept and trimmed(text).split() == text.split() and trimmed(" \n" * 200_000 + "x") == "x"
    assert default_engine.evaluate("{{ json.v | trim }}", {"json": {"v": text}}) == text.strip()


@pytest.mark.parametrize(("one", "other"), [
    ("1\u00a0250 Kč", "1 250 Kč"), ("1\u202f250", "1 250"), ("a\r\nb", "a\nb"),
    ("Pr\u030cehled", "Přehled")])  # a letter and its accent apart: a file's name from a Mac
def test_spaces_ends_of_lines_and_accents_are_the_same_however_they_are_written(one, other):
    assert one != other and same(one, other) and join_key(one) == join_key(other)
    assert compare("starts_with", one + "!", other) and compare("ends_with", "!" + one, other)
    assert compare("contains", f"x{one}x", other) and compare("contains", {other: 1}, one)
    assert compare("contains", {f"{other} ": 1}, one) and compare("contains", {other: 1}, f" {one}\n") and not compare("contains", {"ab": 1}, "a")


@pytest.mark.parametrize(("left", "right"), [("exists", "Exists"), ("a  b", "a b"), ("a\u200bb", "ab"), ("exists.", "exists"), ("007", 7), ("a b", "ab")])
def test_what_can_be_seen_still_tells_two_texts_apart(left, right):
    assert join_key(left) != join_key(right)
    assert left == "007" or not same(left, right)  # a number meets the text that writes it, however it does


@pytest.mark.parametrize(("operator", "left", "right", "holds"), [
    # a blank that is looked for may be meant
    ("starts_with", "Nobody", "No ", False), ("starts_with", "No way", "No ", True), ("ends_with", "Acmea.s.", " a.s.", False), ("ends_with", "Acme a.s.\n", " a.s.", True),
    ("contains", "ab", " ", False), ("contains", "a b", " ", True), ("contains", "a b", " b ", False), ("starts_with", " a", " ", True), ("starts_with", "a", " ", False),
    ("ends_with", "a\n", "\n", True), ("contains", "a\nb", "\n", True), ("contains", "ab", "\n", False),
    # the end of a line came with a value of another step
    ("contains", "it exists here", "exists\n", True), ("not_contains", "it exists here", "exists\r\n", False), ("starts_with", "exists here", "exists\n", True), ("ends_with", "it exists", "\nexists", True),
    # blanks alone are nothing to see
    ("is_empty", " \n", "", True), ("is_empty", "\u00a0", "", True), ("is_not_empty", "\t", "", False), ("is_empty", " a ", "", False), ("equals", "\n", "", True),
    # what is looked for stands at the same end as where it is looked for
    ("starts_with", " exists here", "  exists", True), ("ends_with", "it exists ", "exists  ", True), ("starts_with", "exists here", "\t exists", True),
    # a regular expression can tell, and is told, what is there
    ("matches", "exists ", "exists$", False), ("matches", "exists ", r"exists\s$", True)])
def test_what_is_looked_for_keeps_the_blanks_that_may_be_meant(operator, left, right, holds):
    assert compare(operator, left, right) is holds


def test_switch_takes_a_case_of_a_blank_alone_for_empty_but_where_a_blank_is_looked_for():
    def way(value, operator, case):
        params = {"value": "{{ json.a }}", "cases": [{"id": "1", "operator": operator, "value": case}]}
        records = []
        flow = definition([node("m", "manualTrigger", "Start"), dict(node("s", "switch", "Sort them", params, 200), type_version=3)], [edge("m", "s")])
        assert walk.run(flow, start_node_id="m", first_items=[{"json": {"a": value}}], context=context(), on_step=records.append).status == "success"
        return next(name for name, items in records[-1].outputs.items() if items)

    assert way("exists\n", "equals", "exists") == "1"
    assert [way("", "equals", " "), way(" ", "equals", " ")] == ["other", "other"]  # an empty case holds for nothing
    assert [way("a b", "contains", " "), way("ab", "contains", " "), way("ab", "contains", "")] == ["1", "other", "other"]
    assert [way("a b", "matches", " "), way("ab", "not_matches", " "), way("ab", "matches", "")] == ["1", "1", "other"]


# -- pairing, order --------------------------------------------------------------------------------------------------------

def _compared(params, a, b):
    ctx = StepContext(node=node("c", "compare", "Compare", params), step=REGISTRY["compare"], items=a + b, run=context(), steps={}, inputs={"a": a, "b": b})
    return REGISTRY["compare"].run_batch(ctx)


def test_merge_and_compare_pair_what_looks_the_same_and_nothing_with_a_blank():
    a = rows({"k": "ada@x.cz\n", "a": 1}, {"k": " ", "a": 2}, {"k": "7 ", "a": 3})
    b = rows({"k": "ada@x.cz", "b": 1}, {"k": " ", "b": 2}, {"k": 7, "b": 3})
    assert [(one["a"], one["b"]) for one in _merged({"mode": "field", "field": "k"}, a, b)] == [(1, 1), (3, 3)]  # customers without an e-mail are no pair
    out = _compared({"keys": "k", "fields": "a"}, rows({"k": "x ", "a": "1\n"}, {"k": "", "a": 2}), rows({"k": "x", "a": 1}, {"k": " ", "a": 2}))
    assert {way: [one["json"] for one in some] for way, some in out.items()} == {"same": [{"k": "x ", "a": "1\n"}], "different": [], "only_a": [{"k": "", "a": 2}], "only_b": [{"k": " ", "a": 2}]}


def test_duplicates_and_groups_are_what_merge_would_pair():
    values = ("x", "x\n", 5, "5", "5 ", True, "true", "007", 7, None, "", " ", [1, "a"], ["1", "a\n"])
    first = ["x", 5, True, "007", 7, None, "", [1, "a"]]
    assert run_step(node("x", "removeDuplicates", "Unique", {"compare": "fields", "fields": "v"}), rows(*({"v": one} for one in values)))[1] == [{"v": one} for one in first]
    assert run_step(node("x", "removeDuplicates", "Unique", {"compare": "all"}), rows({"a": "x", "b": {"c": 5}}, {"b": {"c": "5"}, "a": "x "}, {"a": "x"}))[1] == \
        [{"a": "x", "b": {"c": 5}}, {"a": "x"}]
    step = dict(node("x", "summarize", "Sums", {"group_by": "v", "sums": [{"operation": "count", "field": ""}]}), type_version=2)
    assert run_step(step, rows(*({"v": one} for one in values)))[1] == [{"v": one, "count": count} for one, count in zip(first, (2, 3, 2, 1, 1, 1, 2, 2), strict=True)]
    assert default_engine.evaluate("{{ json.v | distinct }}", {"json": {"v": list(values)}}) == first


def test_two_texts_that_write_one_number_in_two_ways_are_two():
    """Versions: 1.0 is not 1, and "1.10" not "1.1". A number is the one that is written so as everybody writes it."""
    versions = ["1", "1.0", "1.1", "1.10", "1.00", 1, 1.0, 1.1]
    assert run_step(node("x", "removeDuplicates", "Unique", {"compare": "fields", "fields": "v"}), rows(*({"v": one} for one in versions)))[1] == [{"v": one} for one in versions[:5]]
    assert join_key("1.5") == join_key(1.5) != join_key("1.50") and join_key(10.0) == join_key("10") == join_key(10) != join_key("10.0")


def test_sort_goes_by_what_is_seen_and_a_blank_is_last_as_an_empty_one():
    values = [" c", "b\n", "a", " ", "\u00a0b", ""]
    step = dict(node("x", "sort", "Sort", {"order": [{"field": "v", "direction": "asc"}]}), type_version=2)
    assert [one["v"] for one in run_step(step, rows(*({"v": one} for one in values)))[1]] == ["a", "b\n", "\u00a0b", " c", " ", ""]
    assert default_engine.evaluate("{{ json.v | ordered }}", {"json": {"v": values}}) == ["a", "b\n", "\u00a0b", " c", " ", ""]
    assert default_engine.evaluate("{{ json.v | if_empty('-') }}", {"json": {"v": "\n"}}) == "-"


# -- texts put together ----------------------------------------------------------------------------------------------------

VALUES = {"nothing": None, "yes": True, "no": False, "list": ["a", 1], "object": {"a": None}, "n": 5, "whole": 10.0, "half": 1.5}
WRITTEN = {"nothing": "", "yes": "true", "no": "false", "list": '["a", 1]', "object": '{"a": null}', "n": "5", "whole": "10", "half": "1.5"}


@pytest.mark.parametrize("name", VALUES)
def test_a_filter_of_texts_takes_a_value_as_it_stands_in_a_text(name):
    """`| trim` put behind a field that was empty gave the word None, and yes was True: words of Python nobody knows (plan 95)."""
    def gives(source):
        return default_engine.evaluate("{{ " + source + " }}", {"json": VALUES})
    text = WRITTEN[name]
    for source in (f"json.{name} | trim", f"json.{name} | safe", f"json.{name} | replace('Q', 'q')", f"json.{name} ~ ''", f"json.{name} | indent", f"json.{name} | wordwrap(200)",
                   f"[json.{name}] | join('-')"):
        assert gives(source) == text, source
    assert [gives(source) for source in (f"'%s' | format(json.{name})", f"'%s' % json.{name}", f"'%(a)s' % {{'a': json.{name}}}", f"'{{}}'.format(json.{name})")] == [text] * 4

    assert gives(f"json.{name} | upper") == text.upper() and gives(f"json.{name} | shell_quote") == shlex.quote(text) and gives(f"json.{name} | e") == html.escape(text)
    assert gives(f"[json.{name}, 'x'] | join('-')") == f"{text}-x"
    if name not in ("list", "object"):  # these are the parts of an address: a=1&b=2
        assert gives(f"json.{name} | urlencode") == text
    assert gives("{'a': json.nothing, 'b': json.yes} | urlencode") == "a=&b=true"
    # Jinja's own `string` writes as Python does, and a time stands as it did: workflows cut the hour out of it
    assert [gives(f"json.{one} | string") for one in ("nothing", "yes", "list")] == ["None", "True", "['a', 1]"]
    at = datetime(2026, 12, 29, 17, 5, tzinfo=UTC)
    assert default_engine.evaluate("{{ (now ~ '')[:16] ~ '|' ~ (now | string).split(' ')[0] ~ '|' ~ (now | trim)[:16] }}", {"now": at}) == "2026-12-29 17:05|2026-12-29|2026-12-29 17:05"
    # nothing is looked for in vain, and an attribute without a value is none
    assert gives("'banana' | replace(json.nothing, 'x')") == "banana" and gives("{'checked': json.gone, 'id': json.nothing} | xmlattr") == ""
    # yes among numbers is one, as it has been: a pattern asks for what it wants
    assert gives("'%d %05d %.1f' % (json.yes, json.yes, json.no)") == "1 00001 0.0" and gives("'{:d} {}'.format(json.yes, json.no)") == "1 false"
    assert gives("'{a}-{b}'.format_map({'a': json.nothing, 'b': json.yes})") == "-true" and gives("'{0[a]}{0[b]}'.format({'a': 1, 'b': [2]})") == "1[2]"
    assert gives("{'a': json.yes, 'b': json.nothing} | xmlattr") == ' a="true"'

def test_a_text_between_quotes_that_are_there():
    """In JQL and GraphQL Insert puts a value so into a text in quotes: no quote in it ends them (review of plan 95)."""
    for value in ('5" disk', "it's", "a\\b\nc", None, 5, ["a"]):
        text = default_engine.evaluate('"{{ json.v | inside_quotes }}"', {"json": {"v": value}})
        assert json.loads(text) == {None: "", 5: "5"}.get(value, value) if not isinstance(value, list) else json.loads(text) == '["a"]'
        assert "'" not in text


def test_a_pattern_takes_its_values_as_it_has_done():
    """What was asked of plan 95 by its review: only what goes in as a text is written as one."""
    def gives(source, **data):
        return default_engine.evaluate("{{ " + source + " }}", {"json": data})
    address = {"street": "Long 1", "city": None}
    assert gives("json.template % json", template="Hello 100%% sure") == "Hello 100% sure"  # it has no place at all
    assert gives("'%(street)s, %(city)s' % json.address", address=address) == "Long 1, " and gives("'%(street)s, %(city)s' % json.address") == ", "
    assert gives("'%s' % json.address", address=address) == '{"street": "Long 1", "city": null}' and gives("'%.2f %s' % (json.n, json.n)", n=10.0) == "10.00 10"
    for source in ("'%.2f' % json.price", "'%d' | format(json.price)"):
        with pytest.raises(ExpressionError, match="The value is empty"):
            gives(source, price=None)
    assert gives("'%s %(a)s' % json", a=1) == '{"a": 1} 1'  # with and without a name: the whole of it, as Python has it
    # a : or ! of the text itself says nothing of its places, and what one of them says is about its value; as Python writes one it stays
    assert gives("'Total: {}!'.format(json.price)", price=None) == "Total: !" and gives("'{} costs {:.1f}'.format(json.name, json.price)", price=5, name=None) == " costs 5.0"
    assert gives("'{a:>3}|{b}|{c!r}'.format_map(json)", a=5, b=None, c="x") == "  5||'x'" and gives("'{0[a]}{1}'.format(json, json.b)", a=1, b=None) == "1"
    assert gives("'{!r} {}'.format(json.yes, json.yes)", yes=True) == "True true" and gives("'%r' % json.yes", yes=True) == "True"
    assert gives("'{a}'.format_map(json.address)") == "" and gives("'{0:.1f} {0}'.format(json.price)", price=5.0) == "5.0 5.0"


# -- names of fields -------------------------------------------------------------------------------------------------------

CASES = json.loads((Path(__file__).resolve().parents[1] / "frontend/src/settings/names.cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("text", "found"), CASES["read"])
def test_a_list_of_names_is_read(text, found):
    assert names(text) == found and names(written_names(found)) == found


@pytest.mark.parametrize(("given", "text"), CASES["write"])
def test_a_list_of_names_is_written(given, text):
    assert written_names(given) == text


def test_a_long_list_of_names_is_read_in_the_time_of_its_length():
    for odd in ('"x,', '""', '"""x,', '",', "\\ ", '"x"" '):
        began = time.perf_counter()
        names(odd * 100_000)
        assert time.perf_counter() - began < 2 * slower(), odd


@pytest.mark.parametrize(("data", "name"), [
    ({"Jméno ": 1}, "Jméno"), ({" x": 1}, "x"), ({"a": {"b ": 1}}, "a.b"), ({" a": {"b": 1}}, "a.b"), ({"a.b ": 1}, "a.b"), ({"id\r": 1}, "id"), ({"\u00a0nb": 1}, "nb"), ({"\ufeffid": 1}, "id"), ({"a": 2, "\ufeffid": 1}, "id"),
    ({"Jméno ": 1}, "Jméno "), ({"x ": 2, "x": 1}, "x"), ({"x ": 1, "x": 2}, "x "), ({"a": {"x": 2}, "a ": {"b": 1}}, "a.b")])
def test_a_field_is_found_without_the_blanks_around_its_name(data, name):
    assert at(data, name) == 1
    assert at(data, "nowhere") is at(data, "a.nowhere") is at({}, name) is MISSING


def test_an_expression_in_a_list_of_names_is_no_name():
    """A comma in it is its own: in quotes the list was no expression any more (review of plan 95)."""
    keys = "{{ json.keys | join(', ') }}"
    assert written_names([keys]) == keys and written_names(["id", keys, "a, b"]) == f'id, {keys}, "a, b"'


def test_a_long_text_of_a_stranger_holds_nobody():
    """Letters with their accents apart are put together in one call that lets nobody else go on: two megabytes of them took a Switch four
    seconds, a half of one at a time (review of plan 95). A name or a sentence is as long as that matters for."""
    odd = "\u1f82" * 700_000 + "\u0340"
    began = time.perf_counter()
    for case in range(10):
        assert not compare("equals", odd, f"case {case}") and not compare("contains", odd, f"case {case}") and not compare("starts_with", odd, "x") and not same(odd, odd + "x")
    assert time.perf_counter() - began < slower() and same("e\u0301" * 400, "\u00e9" * 400)


def test_a_name_of_thousands_of_dots_is_one_name_and_takes_no_time():
    """Three thousand held the server for three seconds, ten thousand for minutes; data are at most 64 levels deep."""
    began, data = time.perf_counter(), {}
    put(data, "a." * 20_000 + "a", 1)
    assert data == {"a." * 20_000 + "a": 1} and time.perf_counter() - began < slower()


def test_every_step_that_takes_a_name_finds_what_was_offered():
    """Offered by the window and picked, and "No item has the field" was the answer."""
    items = rows({"Jméno ": "b", "Cena, Kč": "2", "Zboží": [{"n": 1}]}, {"Jméno ": "a", "Cena, Kč": "2", "Zboží": []})
    def out(kind, params, **more):
        outcome, found = run_step(dict(node("x", kind, "Step", params), **more), items)
        assert outcome.status == "success", outcome.error_message
        return found
    assert [one["Jméno "] for one in out("sort", {"order": [{"field": "Jméno ", "direction": "asc"}]}, type_version=2)] == ["a", "b"]
    assert len(out("removeDuplicates", {"compare": "fields", "fields": 'Jméno , "Cena, Kč"'})) == 2 and len(out("removeDuplicates", {"compare": "fields", "fields": '"Cena, Kč"'})) == 1
    assert out("summarize", {"group_by": '"Cena, Kč"', "sums": [{"operation": "join", "field": "Jméno "}]}, type_version=2) == [{"Cena, Kč": "2", "join_Jméno": "b, a"}]
    assert out("aggregate", {"mode": "fields", "fields": '"Cena, Kč", Jméno '}) == [{"Cena, Kč": ["2", "2"], "Jméno": ["b", "a"]}]
    assert out("renameKeys", {"pairs": [{"name": "Jméno ", "value": "name"}]})[0]["name"] == "b"
    assert out("splitOut", {"field": "Zboží ", "keep_other": False}) == [{"n": 1}]
    # one is set by the name as Insert writes it: the field that is there
    assert out("set", {"fields": [{"name": "Jméno ", "value": "c"}, {"name": "Nové ", "value": "d"}]})[0] == {"Jméno ": "c", "Cena, Kč": "2", "Zboží": [{"n": 1}], "Nové": "d"}


def test_what_a_step_writes_goes_under_the_name_it_was_told():
    """Whoever had a sheet's "Email " made an "Email" of it: that went into "Email ", and the steps behind read nothing (review of plan 95)."""
    _, found = run_step(node("x", "set", "Clean", {"fields": [{"name": "Email", "value": '{{ json["Email "] | trim }}'}, {"name": "who.name", "value": "Ada"}]}), rows({"Email ": "ada@x.cz ", "who ": {"id": 1}}))
    assert found == [{"Email ": "ada@x.cz ", "Email": "ada@x.cz", "who ": {"id": 1}, "who": {"name": "Ada"}}]
    _, found = run_step(node("x", "renameKeys", "Rename", {"pairs": [{"name": "E-mail", "value": "Email"}]}), rows({"Email ": "a", "E-mail": "b"}))
    assert found == [{"Email ": "a", "Email": "b"}]
    data = {"a": {"b": {}}, "n": 5}
    for name, value in (("a.b.c", 3), ("new.one", 4), ("n.x", 5), ("a.d", 6)):
        put(data, name, value)
    assert data == {"a": {"b": {"c": 3}, "d": 6}, "n": {"x": 5}, "new": {"one": 4}}
