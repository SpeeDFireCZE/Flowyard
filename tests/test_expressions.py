# SPDX-License-Identifier: AGPL-3.0-or-later
"""Expressions: native types, string rendering, context, sandbox. Taken from Flowyard's prototype
(same author)."""

from datetime import UTC, datetime

import pytest

from flowyard.engine.expressions import ExpressionEngine, ExpressionError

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
    "{{ items.append(1) }}",
    "{{ json.update({'a': 1}) }}",
    "{{ json.tags.pop() }}",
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
def test_sandbox_blocks_escapes_and_mutation(engine, source):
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


def test_shell_quote_makes_a_value_one_safe_word_of_a_command(engine):
    """Security review of 7. 12. (L3): the guide of an SSH block said "in quotes", which a value with ' leaves; the
    filter shell_quote quotes a value for a shell whatever it holds."""
    value = "x'; rm -rf / #"
    quoted = engine.evaluate("echo {{ json.v | shell_quote }}", ctx({"v": value}))
    import shlex

    assert shlex.split(quoted) == ["echo", value]
    assert engine.evaluate("{{ json.n | shell_quote }}", ctx({"n": 7})) == "7"
