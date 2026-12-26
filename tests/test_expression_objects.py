# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security audit of 12. 12. 2026: an expression reads data, never an object of the run. `vars` held the run in a
public attribute, so {{ vars.run.credential(7).token }} gave a credential's value in the clear (past its hosts and the
Secret credential's mark), and {{ vars.run.respond(...) }} an answer past Respond to webhook's checks. The sandbox now
looks into plain data only and calls only its own functions and the methods of plain data."""
from __future__ import annotations

import datetime
from collections.abc import Mapping

import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.engine.expressions import ExpressionError, SafeMapping, default_engine
from flowyard.nodes.base import ProjectVars
from tests._engine import context, definition, edge, fields, node

SECRET = "prod-s3cret-of-a-test"


def _run(expression, **overrides):
    flow = definition([node("m", "manualTrigger", "Start"),
                       node("s", "set", "Shape", fields(("got", expression)))], [edge("m", "s")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"n": 1}}], context=context(**overrides),
                       on_step=records.append)
    return outcome, records[-1]


@pytest.mark.parametrize("expression", [
    "{{ vars.run.credential(7).token }}", "{{ vars._run.credential(7).token }}", "{{ vars['run'].credential(7) }}",
    "{{ (vars|attr('run')).credential(7).token }}", "{{ '{0.run}'.format(vars) }}", "{{ '{0._run}'.format(vars) }}",
    "{{ vars.run }}", "{{ vars.run.respond({'code': 200, 'kind': 'text', 'body': 'x', 'headers': []}) }}",
    "{{ vars.run.call_workflow(1, [], false) }}", "{{ vars.run.variables('write', [['a', 'b']]) }}",
    "{{ [vars]|map(attribute='run')|list }}", "{{ vars.run.shared }}"])
def test_an_expression_never_reaches_the_run_through_vars(expression):
    secret = Values({"token": SECRET}, ["api.bank.example"], "bearer", "Bank API")
    outcome, record = _run(expression, credential=lambda chosen: secret)
    said = repr(record.outputs) + repr(record.error)
    assert SECRET not in said and "RunContext" not in said, said
    assert outcome.status == "error" or record.outputs["main"][0]["json"]["got"] in ("", None, [], [""], [None]), said


class _Thing:
    """An object that is no data: what must stay closed whatever puts it into an expression's names."""
    held = SECRET

    def give(self):
        return SECRET

    def __call__(self):
        return SECRET


@pytest.mark.parametrize("expression", [
    "{{ thing.held }}", "{{ thing.give() }}", "{{ thing() }}", "{{ thing['held'] }}", "{{ thing|attr('held') }}",
    "{{ '{0.held}'.format(thing) }}", "{{ [thing]|map(attribute='held')|list }}", "{{ fn() }}", "{{ fn.__name__ }}",
    "{{ {'a': thing}.a.held }}", "{{ [thing][0].give() }}", "{{ thing.give.__self__.held }}"])
def test_an_object_that_is_no_data_stays_closed(expression):
    with pytest.raises(ExpressionError):
        default_engine.evaluate(expression, {"thing": _Thing(), "fn": lambda: SECRET, "json": {}})


def test_plain_data_reads_as_before():
    now = datetime.datetime(2026, 12, 12, 10, 30, tzinfo=datetime.timezone.utc)
    names = {"json": {"name": "Ada", "items": [3, 1, 2], "deep": {"a": {"b": 5}}, "text": "a,b"}, "now": now,
             "vars": {"region": "eu"}, "steps": {"Call": [{"body": {"ok": True}}]}}
    for expression, expected in (
            ("{{ json.name.upper() }}", "ADA"), ("{{ json.text.split(',') }}", ["a", "b"]),
            ("{{ json.items }}", [3, 1, 2]), ("{{ json.items|sort|first }}", 1), ("{{ json.deep.a.b + 1 }}", 6),
            ("{{ json.keys()|list|length }}", 4), ("{{ json.get('missing', 'none') }}", "none"),
            ("{{ json.deep.items()|list|length }}", 1), ("{{ now.year }}", 2026),
            ("{{ now.strftime('%Y-%m-%d') }}", "2026-12-12"), ("{{ now.isoformat() }}", now.isoformat()),
            ("{{ now.date().isoformat() }}", "2026-12-12"), ("{{ (now - now).total_seconds() }}", 0.0),
            ("{{ now.tzinfo.utcoffset(now).total_seconds() }}", 0.0), ("{{ vars.region }}", "eu"),
            ("{{ steps['Call'][0].body.ok }}", True), ("{{ range(3)|list }}", [0, 1, 2]),
            ("{{ dict(a=1).a }}", 1), ("{{ regex_test('abc', 'b') }}", True),
            ("{{ 'x-{}'.format(json.name) }}", "x-Ada"), ("{{ json.missing.deeper.still }}", None),
            ("{{ (1.5).is_integer() }}", False),
            ("{{ json.items.index(1) }}", 1), ("{{ json.name|length }}", 3)):
        assert default_engine.evaluate(expression, names) == expected, expression


def test_the_project_s_variables_read_as_a_mapping_and_show_nothing_else():
    class Run:
        shared: dict = {}

        @staticmethod
        def variables(action, rows):
            return {"region": "eu", "run": "a variable named run"}

    names = {"vars": ProjectVars(Run()), "json": {}}
    assert default_engine.evaluate("{{ vars.region }}", names) == "eu"
    assert default_engine.evaluate("{{ vars['region'] }}", names) == "eu"
    assert default_engine.evaluate("{{ vars.get('nothing', 'x') }}", names) == "x"
    assert default_engine.evaluate("{{ vars.keys()|list|sort }}", names) == ["region", "run"]
    assert default_engine.evaluate("{{ vars.run }}", names) == "a variable named run"  # a key wins, as json.items
    assert default_engine.evaluate("{{ vars.nothing }}", names) is None


def _subclasses(kind):
    for one in kind.__subclasses__():
        yield one
        yield from _subclasses(one)


def test_a_mapping_the_sandbox_trusts_has_nothing_public_but_a_mapping_s_own():
    import flowyard.custom_steps.runtime  # noqa: F401 - every module that could make one
    import flowyard.runs.preview  # noqa: F401

    allowed = {name for name in dir(Mapping) if not name.startswith("_")}
    kinds = list(_subclasses(SafeMapping))
    assert ProjectVars in kinds
    for kind in kinds:
        public = {name for name in dir(kind) if not name.startswith("_")}
        assert public <= allowed, (kind, public - allowed)
        slots = getattr(kind, "__slots__", None)
        assert slots is not None and all(name.startswith("_") for name in slots), kind


def test_everything_a_step_s_expression_is_given_is_data(monkeypatch):
    """What goes into an expression of a step in a real walk: text, numbers, lists, dicts, times, and the mappings
    the sandbox trusts: no object of the run, no function."""
    seen = []
    original = default_engine.evaluate  # the engine the steps use (flowyard/nodes/base.py)

    def spy(value, names, **how):
        seen.append(dict(names))
        return original(value, names, **how)

    monkeypatch.setattr(default_engine, "evaluate", spy)
    _run("{{ json.n }}", credential=lambda chosen: None)
    assert seen
    data = (str, int, float, bool, type(None), datetime.datetime, SafeMapping)

    def check(value, path):
        if isinstance(value, data):
            return
        if type(value) is dict:
            for key, inner in value.items():
                check(inner, f"{path}.{key}")
        elif type(value) in (list, tuple):
            for at, inner in enumerate(value):
                check(inner, f"{path}[{at}]")
        else:
            raise AssertionError(f"{path} is {type(value).__name__}: no data")

    for names in seen:
        check(names, "names")


def test_dates_are_made_of_text_and_a_filter_s_text_is_text():
    """Code review of the audit: the sandbox closed the ways of a date's own kind (now.strptime, now.fromisoformat:
    the only way to read a date from text) and of the text some filters give (tojson, e: markupsafe's Markup, a kind
    of text); what a date's methods give for its parts (isocalendar, timetuple) reads as data too."""
    now = datetime.datetime(2026, 12, 12, 10, 30, tzinfo=datetime.timezone.utc)
    names = {"json": {"due": "24.12.2026", "made": "2026-12-01T08:00:00+00:00", "payload": {"a": 'x"y'},
                      "text": "a<b\nc"}, "now": now}
    for expression, expected in (
            ("{{ now.strptime(json.due, '%d.%m.%Y').date().isoformat() }}", "2026-12-24"),
            ("{{ (now - now.fromisoformat(json.made)).days }}", 11),
            ("{{ now.fromtimestamp(0, now.tzinfo).year }}", 1970),
            ("{{ now.date().fromisoformat('2026-01-02').month }}", 1),
            ("{{ now.isocalendar().week }}", 50), ("{{ now.timetuple().tm_yday }}", 346),
            ("{{ (json.payload | tojson).replace('a', 'b') }}", '{"b": "x\\"y"}'),
            ("{{ (json.text | e).replace('\\n', ' / ') }}", "a&lt;b / c"),
            ("{{ (json.text | safe).strip().upper() }}", "A<B\nC")):
        assert default_engine.evaluate(expression, names) == expected, expression
    with pytest.raises(ExpressionError):  # a dict made of one value many times stays out
        default_engine.evaluate("{{ {}.fromkeys(range(5)) }}", names)


@pytest.mark.parametrize("name", ["items", "keys", "values", "get", "copy"])
def test_a_field_named_as_a_method_is_the_field_or_nothing(name):
    """An API that leaves an empty list out (`items`) gave the text "<built-in method items of dict object at 0x...>", and to
    a condition something that is there (audit of 24. 12. 2026)."""
    ask = default_engine.evaluate
    for source, there, not_there in ((f"{{{{ json.{name} }}}}", [1], None), (f"{{{{ json['{name}'] }}}}", [1], None),
                                     (f"{{{{ json.{name} | default([], true) }}}}", [1], []),
                                     (f"{{{{ 'yes' if json.{name} else 'no' }}}}", "yes", "no"),
                                     (f"so: {{{{ json.{name} }}}}", "so: [1]", "so: "),
                                     (f"{{{{ {{'found': json | attr('{name}')}} }}}}", None, {"found": None})):
        if there is not None:
            assert ask(source, {"json": {name: [1]}}) == there, source
        assert ask(source, {"json": {}}) == not_there, source
    assert ask("{{ json.items() | list }}", {"json": {"a": 1}}) == [["a", 1]]
    assert ask("{{ json.b.values() | sum }} {{ json.b.get('k', 5) }}", {"json": {"b": {"k": 2}}}) == "2 2"
