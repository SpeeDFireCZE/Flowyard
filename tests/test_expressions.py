# SPDX-License-Identifier: AGPL-3.0-or-later
"""Expressions: native types, string rendering, context, sandbox. Taken from Flowyard's prototype
(same author)."""

import copy
import shutil
import subprocess
from datetime import UTC, datetime

import pytest

from flowyard.engine import explained, patterns
from flowyard.engine.explained import Explained
from flowyard.engine.expressions import ExpressionEngine, ExpressionError
from flowyard.engine.numbers import number
from flowyard.nodes.values import text

NOW = datetime(2026, 11, 25, 12, 30, tzinfo=UTC)


@pytest.fixture
def engine():
    return ExpressionEngine()


def ctx(item=None, items=None, node=None):
    item = item if item is not None else {"count": 5, "name": "Ada", "flag": True,
                                          "address": {"city": "Brno"}, "tags": ["a", "b"],
                                          "items": ["field named items"]}
    return {"json": item, "index": 0, "items": items if items is not None else [item],
            "node": node or {}, "now": NOW, "workflow": {"id": 7, "name": "Demo"}}


@pytest.mark.parametrize("source, expected", [
    ("{{ json.count }}", 5),
    ("{{ json.count + 1 }}", 6),
    ("{{ json.count / 2 }}", 2.5),
    ("{{ json.flag }}", True),
    ("{{ json.count > 3 }}", True),
    ("{{ json.address }}", {"city": "Brno"}),
    ("{{ json.tags }}", ["a", "b"]),
    ("{{ json.missing }}", None),
    ("{{ json.missing.deeper }}", None),
    ("  {{ json.count }}  ", 5),
    ("{{- json.count -}}", 5),
    ("{{ {'a': {'b': 1}} }}", {"a": {"b": 1}}),
    ("{{ json.name | upper }}", "ADA"),
    ("{{ json['name'] }}", "Ada"),
])
def test_single_expression_keeps_native_type(engine, source, expected):
    result = engine.evaluate(source, ctx())
    assert result == expected
    assert type(result) is type(expected)


@pytest.mark.parametrize("source, expected", [
    ("Hello {{ json.name }}!", "Hello Ada!"),
    ("{{ json.count }} items", "5 items"),
    ("{{ json.count }}{{ json.count }}", "55"),
    ("flag={{ json.flag }}", "flag=true"),
    ("addr={{ json.address }}", 'addr={"city": "Brno"}'),
    ("x={{ json.missing }}", "x="),
    ("no expression here", "no expression here"),
    ("literal {% if %} without braces", "literal {% if %} without braces"),
])
def test_mixed_strings_render_to_text(engine, source, expected):
    assert engine.evaluate(source, ctx()) == expected


def test_context_variables(engine):
    items = [{"n": 1}, {"n": 2}, {"n": 3}]
    context = {**ctx(item=items[1], items=items, node={"Start": [{"x": 42}]}), "index": 1}
    assert engine.evaluate("{{ index }}", context) == 1
    assert engine.evaluate("{{ items | length }}", context) == 3
    assert engine.evaluate("{{ items[2].n }}", context) == 3
    assert engine.evaluate("{{ node['Start'][0].x }}", context) == 42
    assert engine.evaluate("{{ workflow.id }}-{{ workflow.name }}", context) == "7-Demo"
    assert engine.evaluate("{{ now.year }}", context) == 2026
    assert engine.evaluate("{{ now.utcoffset().total_seconds() }}", context) == 0.0
    assert engine.evaluate("{{ now }}", context) == NOW.isoformat()  # what JSON takes (audit of 24. 12. 2026)
    assert engine.evaluate(["{{ now }}", "{{ now.date() }}"], context, dates=True) == [NOW, NOW.date()]  # a database's own


def test_field_named_like_a_dict_method_wins(engine):
    # json.items must be the field, not dict.items.
    assert engine.evaluate("{{ json.items }}", ctx()) == ["field named items"]
    assert engine.evaluate("{{ json.keys() | list | length }}", ctx(item={"a": 1})) == 1


def test_nested_values_are_evaluated(engine):
    value = {"greeting": "Hi {{ json.name }}", "n": "{{ json.count }}", "list": ["{{ json.flag }}", 3]}
    assert engine.evaluate(value, ctx()) == {"greeting": "Hi Ada", "n": 5, "list": [True, 3]}


def test_statements_are_rejected(engine):
    with pytest.raises(ExpressionError, match="not statements"):
        engine.evaluate("{% for x in items %}{{ x }}{% endfor %}", ctx())


@pytest.mark.parametrize("source", [
    "{{ x( }}",
    "{{ json.count + }}",
    "{{ 1 / 0 }}",
    "{{ json.name + 1 }}",
])
def test_errors_become_expression_errors(engine, source):
    with pytest.raises(ExpressionError):
        engine.evaluate(source, ctx())


@pytest.mark.parametrize("source", [
    "{{ json.__class__ }}",
    "{{ ''.__class__.__mro__ }}",
    "{{ ''.__class__.__mro__[1].__subclasses__() }}",
    "{{ json['__class__'] }}",
    "{{ json.count.__class__ }}",
    "{{ items.__class__.__base__ }}",
    "{{ now.__class__ }}",
    "{{ json.get.__self__ }}",
    "{{ ''.format.__globals__ }}",
    "{{ range.__self__ }}",
    "{{ self.__init__.__globals__ }}",
    "{{ undefined_name.__init__ }}",
    "{{ json.address.__dict__ }}",
    "{{ 'a' * 100000000 }}",
    "{{ 2 ** 10000000 }}",
    "{{ 'a'.center(100000000) }}",
    "{{ 'a' | center(100000000) }}",
    "{{ '{:>999999999}'.format(1) }}",
    "{{ '%999999999d' | format(1) }}",
    "{{ '%09999999d' % 1 }}",
    "{{ '%*d' % (5000000, 1) }}",
    "{{ '%(a)099999d' % {'a': 1} }}",
    "{{ ['a' * 1000000] * 1000000 }}",
    "{{ [['a' * 1000] * 1000] * 1000 }}",
    "{{ ('a' * 100000) | replace('a', 'a' * 1000) }}",
    "{{ ('a' * 100000).replace('a', 'a' * 1000) }}",
    "{{ ('x' * 100000).join(range(10000) | map('string')) }}",
    "{{ range(10000) | join('x' * 100000) }}",
    "{{ ('\\n' * 100000) | indent('x' * 1000) }}",
])
def test_sandbox_blocks_escapes(engine, source):
    with pytest.raises(ExpressionError, match="Not allowed"):
        engine.evaluate(source, ctx())


def test_no_environment_or_import_access(engine):
    for name in ("os", "__import__", "open", "environ", "lipsum", "cycler", "joiner", "namespace"):
        assert engine.evaluate("{{ %s }}" % name, ctx()) is None  # simply undefined
    with pytest.raises(ExpressionError):
        engine.evaluate("{{ __import__('os') }}", ctx())


def test_input_items_are_not_mutated(engine):
    item = {"tags": ["a"]}
    with pytest.raises(ExpressionError):
        engine.evaluate("{{ json.tags.append('b') }}", ctx(item=item))
    assert item == {"tags": ["a"]}


@pytest.mark.parametrize("source, expected", [
    ("{{ '%5.2f' % 3.14159 }}", " 3.14"),
    ("{{ '%s-%s' % (1, 2) }}", "1-2"),
    ("{{ 7 % 3 }}", 1),
    ("{{ [1, 2] * 3 }}", [1, 2, 1, 2, 1, 2]),
    ("{{ 'ab' * 3 }}", "ababab"),
    ("{{ range(5) | join(',') }}", "0,1,2,3,4"),
    ("{{ items | map(attribute='n') | join(',') }}", "1,2"),
    ("{{ 'a-b'.replace('-', '+') }}", "a+b"),
    ("{{ ','.join(['a', 'b']) }}", "a,b"),
    ("{{ 'x\\ny' | indent(2, true) }}", "  x\n  y"),
    ("{{ 'abc' | center(7) }}", "  abc  "),
    ("{{ 2 ** 64 }}", 2**64),
])
def test_guarded_operations_still_work_for_normal_sizes(engine, source, expected):
    assert engine.evaluate(source, {**ctx(), "items": [{"n": 1}, {"n": 2}]}) == expected


@pytest.mark.parametrize("source", [
    # code review stage 2: one short expression could build gigabytes
    "x {{ dict.fromkeys(range(100000), 'a' * 1000000) }}",
    "{{ dict.fromkeys(range(100), 'a' * 1000000) }}",
    "{{ range(100000) | map('center', 10000) | list }}",
    "x {{ range(100000) | map('center', 10000) | join }}",
    "{{ range(100000) | map('replace', '', 'a' * 1000) | list }}",
    "{{ range(100000) | map(attribute='x', default='a' * 999999) | list | string }}",
    "{{ [1] | batch(100000, 'a' * 999999) | list }}",
    "{{ [1] | slice(100000, 'a' * 999999) | list }}",
    "{{ 'a' * 999999 }}{{ 'a' * 999999 }}" * 40,
])
def test_cumulative_size_budget_stops_amplification(engine, source):
    with pytest.raises(ExpressionError):
        engine.evaluate(source, ctx())


def test_budget_still_allows_real_data_and_dict_constructor(engine):
    body = {"rows": [{"id": i, "text": "x" * 100} for i in range(20000)]}  # ~2.5 MB of real data
    assert engine.evaluate("{{ json.body }}", ctx({"body": body})) == body
    names = engine.evaluate("{{ json.body.rows | map(attribute='id') | list }}", ctx({"body": body}))
    assert len(names) == 20000
    assert engine.evaluate("{{ dict(a=1, b=json.count) }}", ctx()) == {"a": 1, "b": 5}
    # every evaluation gets a fresh budget
    for _ in range(30):
        assert len(engine.evaluate("{{ 'a' * 999999 }}", ctx())) == 999999


@pytest.mark.parametrize("text", ["echo ${#PATH} {{ json.a }}", "echo {{ json.a }} ${#x[@]}", "[ ${#1} -gt 5 ] && echo {{ json.a }} # ${x#}", "a {# {{ json.a }}", "{#} {{ json.a }}"])
def test_what_is_no_comment_stays_in_the_text(engine, text):
    """The letters of a shell's variable are counted so: any value beside it failed the command, "Missing end of comment tag" (review of plan 95)."""
    assert engine.evaluate(text, {"json": {"a": "A"}}) == text.replace("{{ json.a }}", "A")


def test_so_many_of_them_are_counted_as_expressions(engine):
    """Each is one to Jinja: a hundred thousand of them took all the memory (_compile)."""
    with pytest.raises(ExpressionError, match="A text has at most 5000 expressions"):
        engine.evaluate("${#x} " * 100_000 + "{{ json.a }}", {"json": {"a": "A"}})


def test_a_comment_is_left_out(engine):
    assert engine.evaluate("a {# it's ${#x} #}{{ json.a }}{# {{ json.b }} #} b", {"json": {"a": "A"}}) == "a A b"


def test_shell_quote_makes_a_value_one_safe_word_of_a_command(engine):
    """Security review of 7. 12. (L3): the guide of an SSH block said "in quotes", which a value with ' leaves; the
    filter shell_quote quotes a value for a shell whatever it holds."""
    value = "x'; rm -rf / #"
    quoted = engine.evaluate("echo {{ json.v | shell_quote }}", ctx({"v": value}))
    import shlex

    assert shlex.split(quoted) == ["echo", value]
    assert engine.evaluate("{{ json.n | shell_quote }}", ctx({"n": 7})) == "7"


def test_shell_quote_leaves_a_plain_word_bare_as_it_always_did(engine):
    """People wrote [ "{{ json.state | shell_quote }}" = "ok" ] and $(( {{ json.n | shell_quote }} * 2 )) by hand: with quotes around every value the
    first is never so, and nobody is told (second look at the security fixes, 31. 12. 2026)."""
    def said(command, **data):
        return subprocess.run(["bash", "-c", engine.evaluate(command, ctx(data))], capture_output=True, text=True, timeout=10).stdout.strip()

    assert said('[ "{{ json.state | shell_quote }}" = "ok" ] && echo yes', state="ok") == "yes"
    assert said("echo $(( {{ json.n | shell_quote }} * 2 ))", n=5) == "10" and said("echo {1..{{ json.n | shell_quote }}}", n=3) == "1 2 3"
    assert engine.evaluate("{{ json.v | shell_quote }}", ctx({"v": "=ls"})) == "'=ls'"  # to zsh that is the path of ls


NASTY = ["\\'';touch PWNED;#", "\\';touch PWNED;'", "';touch PWNED;'", "a\\", "$(touch PWNED)", "it's \\ \"so\"", "a\ntouch PWNED\n", "", "=ls", "~root", "!x", "{a,b}", "*", "Žižkov"]


@pytest.mark.parametrize("shell", ["sh", "bash", "dash", "zsh", "fish", "mksh"])
def test_shell_quote_is_right_for_every_shell_there_is(engine, shell, tmp_path):
    """Between quotes fish takes \\' for an apostrophe, as no other shell does: such a value ended them and ran."""
    if shutil.which(shell) is None:
        pytest.skip(f"no {shell} here")
    for value in NASTY:
        command = engine.evaluate("printf '<%s>' {{ json.v | shell_quote }}", ctx({"v": value}))
        assert subprocess.run([shell, "-c", command], capture_output=True, text=True, timeout=10, cwd=tmp_path).stdout == f"<{value}>", (value, command)
    assert not list(tmp_path.iterdir())
    assert engine.evaluate("{{ json.v | shell_quote }}", ctx({"v": "a\\'b"})) == "'a'\\\\''\"'\"'b'"  # the \\ beside the quotes, also where no fish is


@pytest.mark.parametrize(("given", "number"), [("5", 5), (" 12.50 ", 12.5), (5.0, 5), ("1e3", 1000), (7, 7), ("-3", -3), ("12345678901234567890", 12345678901234567890)])
def test_number_is_what_a_text_writes(given, number):
    found = ExpressionEngine().evaluate("{{ json.a|number }}", {"json": {"a": given}})
    assert found == number and type(found) is type(number)


@pytest.mark.parametrize("given", ["", "abc", None, True, [1], "1_0", "12,50", "nan", "inf", {"a": 1}])
def test_number_refuses_what_is_none(given):
    """int and float make 0 of it."""
    for change in ("number", "decimals(2)"):  # in the person's language: engine/explained.py
        with pytest.raises(Explained, match="is not a number" if given is not None else "The value is empty"):
            ExpressionEngine().evaluate("{{ json.a|%s }}" % change, {"json": {"a": given}})
        with pytest.raises(Explained, match="There is no “b” in the data"):
            ExpressionEngine().evaluate("{{ json.b|%s }}" % change, {"json": {"a": given}})


@pytest.mark.parametrize(("given", "text"), [(None, ""), (True, "true"), (5.0, "5"), (2.5, "2.5"), (7, "7"), ("a", "a"), ([1, None, "č"], '[1, null, "č"]'), ({"a": 1}, '{"a": 1}'), (1e300, "1e+300")])
def test_text_is_what_stands_in_a_text(given, text):
    """What {{ }} writes into a text, for a part of an expression: ~ and the filters of Jinja write None and True."""
    found = ExpressionEngine().evaluate("{{ json.a|text }}", {"json": {"a": given}})
    assert found == text and type(found) is str
    assert ExpressionEngine().evaluate("{{ 'x' ~ json.a|text ~ json.b|text }}", {"json": {"a": given}}) == f"x{text}"


@pytest.mark.parametrize(("number", "written"), [
    (10.0, "10"), (12.5, "12.5"), (-7.0, "-7"), (0.00001, "0.00001"), (0.000001234, "0.000001234"), (0.0000001, "1e-7"), (1.5e300, "1.5e+300"), (1e16, "10000000000000000"), (1e21, "1e+21"), (-0.0, "0"), (0.1 + 0.2, "0.30000000000000004"), (5, "5"),
    (123456789.125, "123456789.125")])
def test_a_number_in_a_text_is_written_as_everybody_else_does(number, written):
    """An API gives a price as 10.0, a sum of 0.1 is small: 10 and 0.00001 in a text, as a browser has them, never 10.0 and 1e-05."""
    for source in ("{{ json.n }} EUR", "{{ json.n|text }} EUR", '{{ json.n ~ " EUR" }}', "{{ json.n|string }} EUR", '{{ [json.n]|join }} EUR', '{{ [{"n": json.n}]|join("", attribute="n") }} EUR', '{{ "a EUR"|replace("a", json.n) }}'):
        assert ExpressionEngine().evaluate(source, {"json": {"n": number}}) == f"{written} EUR", source
    assert ExpressionEngine().evaluate("{{ json.n }}", {"json": {"n": number}}) == number
    assert text(number) == written  # in a step: the value of a query, of a header


def test_json_as_javascript_writes_it():
    """For a signature, or somebody to read: the keys in their order, no blanks, no sign as a code; tojson has others for a command."""
    data = {"json": {"o": {"b": 10.0, "a": [1, 2.5, None, True], "it's": "x\"y\n<ž>", "small": 0.00001, "empty": {}, "none": []}}}
    shown = '{"b":10,"a":[1,2.5,null,true],"it\'s":"x\\"y\\n<ž>","small":0.00001,"empty":{},"none":[]}'
    assert ExpressionEngine().evaluate("{{ json.o|stringify }}", data) == shown and ExpressionEngine().evaluate("Data: {{ json.o|stringify }}.", data) == f"Data: {shown}."
    assert ExpressionEngine().evaluate("{{ {'b': [1.0], 'a': {}}|stringify(2) }}", {}) == '{\n  "b": [\n    1\n  ],\n  "a": {}\n}'
    assert ExpressionEngine().evaluate("{{ json.gone|stringify }} {{ none|stringify }} {{ 'a'|stringify }}", {"json": {}}) == ' null "a"'


@pytest.mark.parametrize(("source", "written"), [
    ("12.5|decimals(2)", "12.50"), ("0.125|decimals(2)", "0.13"), ("(-0.125)|decimals(2)", "-0.13"), ("2.5|decimals", "3"), ("0.5|decimals(0)", "1"), ("1.005|decimals(2)", "1.00"), ("2.345|decimals(2)", "2.35"), ("5|decimals(1)", "5.0"),
    ("'7.255'|decimals(2)", "7.25"), ("10.125|decimals(2)", "10.13"), ("(1 / 3)|decimals(4)", "0.3333"), ("(-0.001)|decimals(2)", "-0.00"), ("1234567.891|decimals(1)", "1234567.9")])
def test_so_many_decimals_as_on_a_bill(source, written):
    assert ExpressionEngine().evaluate("{{ " + source + " }}", {}) == written
    assert ExpressionEngine().evaluate("{{ " + source + " }} EUR", {}) == f"{written} EUR"


@pytest.mark.parametrize("source", ["'x'|decimals(2)", "json.gone|decimals(2)", "1|decimals(-1)", "1|decimals(101)", "1|decimals('2')", "true|decimals(2)", "1|stringify(99)"])
def test_no_decimals_of_what_is_no_number(source):
    with pytest.raises(ExpressionError):
        ExpressionEngine().evaluate("{{ " + source + " }}", {"json": {}})


def test_more_digits_than_python_reads_are_no_number():
    """It said, in English, that int() has a limit of 4300 digits (plan 96)."""
    with pytest.raises(Explained) as refused:
        ExpressionEngine().evaluate("{{ json.n | number }}", {"json": {"n": "9" * 5000}})
    assert refused.value.message == explained.NOT_A_NUMBER and len(refused.value.values["value"]) < 60


def test_the_filter_and_the_steps_read_the_same_number_in_a_text():
    """Two readers, almost alike (flowyard/engine/numbers.py)."""
    for written in ("7", " 7 ", "+7", "-7.50", ".5", "5.", "1e3", "0" * 4300 + "5", "1_0", "0x10", "nan", "1e999", "7 8", "", "9" * 5000):
        read = number(written)
        try:
            found = ExpressionEngine().evaluate("{{ json.n | number }}", {"json": {"n": written}})
        except Explained:
            found = None
        assert found == read, written[:20]


def test_nothing_may_stay_nothing():
    for source, found in (("{{ json.a|text(none) }}", None), ("{{ json.b|number(none) }}", None), ("{{ json.c|text(none) }}", "5"), ("{{ json.d|number(none) }}", 5), ("{{ json.a|number(0) }}", 0)):
        assert ExpressionEngine().evaluate(source, {"json": {"a": None, "c": 5, "d": "5"}}) == found, source


def test_text_of_a_date_and_of_a_part():
    context = {"json": {"a": 10}, "now": datetime(2026, 12, 28, 9, 30, tzinfo=UTC)}
    assert ExpressionEngine().evaluate("{{ now|text ~ (json.a / 2)|text }}", context) == "2026-12-28T09:30:00+00:005"


@pytest.mark.parametrize(("given", "data"), [('{"a": [1, null]}', {"a": [1, None]}), ("5", 5), (' "x" ', "x"), ({"a": 1}, {"a": 1}), ([1], [1]), (None, None), (5, 5)])
def test_fromjson_reads_a_text_and_leaves_data(given, data):
    assert ExpressionEngine().evaluate("{{ json.a|fromjson }}", {"json": {"a": given}}) == data


@pytest.mark.parametrize("given", ["{", "", "nope", "[" * 100_000, "NaN"])
def test_fromjson_refuses_what_is_no_json(given):
    with pytest.raises(ExpressionError):
        ExpressionEngine().evaluate("{{ json.a|fromjson }}", {"json": {"a": given}})


def test_fromjson_makes_no_more_than_an_expression_may():
    with pytest.raises(ExpressionError):
        ExpressionEngine().evaluate("{{ json.a|fromjson|length }}", {"json": {"a": "[" + "{}," * 8_000_000 + "{}]"}})


@pytest.mark.parametrize(("one", "other", "same"), [
    (5, "5", True), ("5", 5, True), (5, " 5.0 ", True), (5.0, 5, True), ("5", "5.0", False), ("a", "a", True), ("a", 5, False), ("", 0, True), ("", False, True), (True, 1, True), (True, "1", True), (True, "true", False),
    (None, None, True), (None, 0, False), (None, "", False), ([1], [1], True), ([1], "1", False), ("1e3", 1000, True), ("0x5", 5, False)])
def test_alike_takes_a_number_and_a_text_that_writes_it_for_the_same(one, other, same):
    engine, context = ExpressionEngine(), {"json": {"a": one, "b": other}}
    assert engine.evaluate("{{ json.a is alike json.b }}", context) is same and engine.evaluate("{{ json.b is not alike(json.a) }}", context) is not same
    assert engine.evaluate("{{ json.gone is alike none and json.gone is not alike 0 }}", context) is True


FILE = {"url": "https://example.com/files/report.pdf", "tags": ["c", "a", "b"], "name": "  Ada Lovelace ", "price": 12.5, "paid": True,
        "nothing": None, "empty": [], "rows": [{"id": 2}, {"id": None}]}


@pytest.mark.parametrize("source, expected", [
    ("json.url.split('/').pop()", "report.pdf"), ("json.url.split('/').shift()", "https:"), ("json.url.split('/').at(-1)", "report.pdf"),
    ("json.url.split('/').at(9)", None), ("json.url.split('/').first()", "https:"), ("json.url.split('/').last()", "report.pdf"),
    ("json.url.split('/').slice(-2)", ["files", "report.pdf"]), ("json.url.split('/').slice(3, -1)", ["files"]),
    ("json.url.split('/').length", 5), ("json.url.length", 36), ("json.url.split('.').reverse()", ["pdf", "com/files/report", "https://example"]),
    ("json.tags.pop()", "b"), ("json.tags.pop(0)", "c"), ("json.empty.pop()", None), ("json.empty.shift()", None), ("json.empty.length", 0),
    ("json.tags.sort()", ["a", "b", "c"]), ("json.tags.join(', ')", "c, a, b"), ("json.tags.join()", "c,a,b"),
    ("json.rows.join('; ')", '{"id": 2}; {"id": null}'), ("[1, none, 2.0].join('-')", "1--2"), ("json.tags.includes('a')", True),
    ("json.tags.includes('x')", False), ("json.tags.indexOf('b')", 2), ("json.tags.indexOf('x')", -1),
    ("[true, 1].indexOf(1)", 1), ("[true].includes(1)", False),
    ("json.tags.concat(['d'], 'e')", ["c", "a", "b", "d", "e"]), ("json.url.includes('example')", True), ("json.url.includes('x.y')", False),
    ("json.url.indexOf('example')", 8), ("json.url.lastIndexOf('/')", 25), ("json.name.toUpperCase()", "  ADA LOVELACE "),
    ("json.name.toLowerCase().trim()", "ada lovelace"), ("json.name.trimStart()", "Ada Lovelace "), ("json.name.trimEnd()", "  Ada Lovelace"),
    ("json.url.replaceAll('/', '-')", "https:--example.com-files-report.pdf"), ("json.url.slice(0, 5)", "https"), ("json.url.slice(-3)", "pdf"),
    ("json.url.substring(5, 0)", "https"), ("json.url.substring(-4, 5)", "https"), ("json.url.substring(33)", "pdf"),
    ("json.url.startsWith('https')", True), ("json.url.endsWith('.doc')", False), ("json.url.charAt(0)", "h"), ("json.url.charAt(99)", ""),
    ("json.url.at(-1)", "f"), ("json.name.trim().concat('!', 1, none)", "Ada Lovelace!1"), ("'7'.padStart(3, '0')", "007"), ("'7'.padEnd(3)", "7  "),
    ("json.price.toFixed(2)", "12.50"), ("json.price.toString()", "12.5"), ("(3).toFixed()", "3"), ("json.paid.toString()", "true"),
    ("json.url.toString().length", 36), ("json.tags.pop", None), ("json.url.trim", None)])
def test_what_javascript_calls_it(engine, source, expected):
    """The owner, 28. 12.: json.url.split('/').pop() was refused. Whoever comes from n8n writes the names of JavaScript, and an
    imported expression is rewritten, one typed by hand is not. Nothing of it changes the data."""
    given = copy.deepcopy(FILE)
    found = engine.evaluate("{{ " + source + " }}", ctx(given))
    assert found == expected and type(found) is type(expected) and given == FILE


def test_what_is_not_there_has_nothing_in_it_and_nothing_is_done_with_it(engine):
    for source, expected in (("json.missing", None), ("json.missing.deeper[0].id", None), ("steps['Nope'][0].id", None), ("json.missing.length", None),
                             ("json.missing ~ '!'", "!"), ("json.missing or 'x'", "x"), ("json.missing | default('x')", "x"), ("json.missing is defined", False),
                             ("json.missing == none", False), ("json.missing | length", 0), ("[json.missing]", [None]), ("not json.missing", True)):
        assert engine.evaluate("{{ " + source + " }}", {**ctx(), "steps": {}}) == expected, source
    for source in ("json.missing + 1", "1 - json.missing", "json.missing * json.count", "-json.missing", "json.missing < 3", "json.missing / 2"):
        with pytest.raises(explained.Explained, match="There is no “missing” in the data."):
            engine.evaluate("{{ " + source + " }}", ctx())


def test_a_field_of_the_name_comes_first(engine):
    given = {"length": 7, "pop": "soda", "first": {"last": 1}, "sort": ["x"]}
    for source, expected in (("json.length", 7), ("json.pop", "soda"), ("json.first.last", 1), ("json.sort.length", 1)):
        assert engine.evaluate("{{ " + source + " }}", ctx(given)) == expected, source


@pytest.mark.parametrize("source, said", [
    ("json.missing.split('/')", "There is no “missing” in the data."), ("json.missing.deeper.toUpperCase()", "There is no “missing” in the data."),
    ("jsno.url.split('/')", "“jsno” is not known in an expression."), ("fetch('x')", "“fetch” is not known in an expression."),
    ("json.nothing.split('/')", "The value before “split” is empty."), ("json.tags[7].trim()", "The list has no element 7."),
    ("(json.empty|first).trim()", "The value is empty: there is nothing to work with."),
    ("json.url.foo()", "A text has no “foo”."), ("json.tags.foo()", "A list has no “foo”."), ("json.price.foo()", "A number has no “foo”."),
    ("json.paid.foo()", "This value has no “foo”."), ("now.foo()", "This value has no “foo”."),
    ("json.url()", "What is before the parentheses is a value, not a function."),
    ("json.tags.append(1)", "“append” would change the data; an expression only reads it."),
    ("items.append(1)", "“append” would change the data; an expression only reads it."),
    ("json.update({'a': 1})", "“update” would change the data; an expression only reads it."),
    ("json.tags.push('d')", "“push” would change the data; an expression only reads it."),
    ("json.rows.map(one => one.id)", "“=>” is JavaScript. Go through a list with a filter, such as json.rows | map(attribute=\"id\"), or with the step Code."),
    ("json.a === 1", "“===” is JavaScript: write “==” here."), ("json.a !== 1", "“!==” is JavaScript: write “!=” here."),
    ("json.a && json.b", "“&&” is JavaScript: write “and” here."), ("json.a || 'x'", "“||” is JavaScript: write “or” here."),
    ("json.a?.b", "“?.” is JavaScript: write “.” here."), ("json.a ?? 'x'", "“??” is JavaScript: write “| default(\"x\", true)” here."),
    ("json.a ? 1 : 2", "“?” is JavaScript: write “1 if json.a else 2” here."), ("!json.a", "“!” is JavaScript: write “not” here."),
    ("`a ${json.b}`", "“`” is JavaScript: write “\"a \" ~ json.b” here.")])
def test_an_expression_that_cannot_be_read_says_why(engine, source, said):
    """"Undefined is not safely callable" was all it said, also of a field that was not in the data (28. 12.)."""
    with pytest.raises(explained.Explained) as failed:
        engine.evaluate("{{ " + source + " }}", ctx(copy.deepcopy(FILE)))
    assert str(failed.value) == said and failed.value.source == repr("{{ " + source + " }}")


def test_other_mistakes_stay_as_they_were_said(engine):
    for source, said in (("json.a b", "Syntax error in "), ("json.a == '&&' b", "Syntax error in "), ("json.url | nofilter", "No filter named 'nofilter'"),
                         ("1 / 0", "ZeroDivisionError"), ("json.url.__class__", "Not allowed in ")):
        with pytest.raises(ExpressionError, match=said) as failed:
            engine.evaluate("{{ " + source + " }}", ctx(copy.deepcopy(FILE)))
        assert not isinstance(failed.value, explained.Explained), source


def test_a_long_name_is_cut_in_what_is_said(engine):
    with pytest.raises(explained.Explained) as failed:
        engine.evaluate("{{ json['" + "x" * 5000 + "'].split('/') }}", ctx({}))
    assert len(str(failed.value)) < 200
    assert issubclass(patterns.PatternFailed, explained.Explained)  # a pattern's sentence is read in the reader's language too
