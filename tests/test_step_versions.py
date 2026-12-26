# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 66: Sort, Summarize, Switch and the SQL steps take rows instead of fixed boxes (type_version 2); one
conversion turns a step of version 1 into version 2 wherever a definition comes in."""
from __future__ import annotations

import copy

import pytest

from flowyard import definitions
from flowyard.step_versions import upgrade


def step(kind, params, version=1, node_id="a"):
    return {"id": node_id, "name": kind, "type": kind, "type_version": version, "position": [0, 0], "params": params,
            "credentials": {}, "settings": {}}


def flow(*nodes):
    return {"engine_version": 1, "settings": {}, "nodes": list(nodes), "edges": []}


def converted(kind, params, version=1):
    [node] = upgrade(flow(step(kind, params, version)))["nodes"]
    assert node["type_version"] == _shared()["latest"][kind]  # each type to its latest (plan 76: Switch 3)
    return node["params"]


def test_sort_s_three_pairs_become_rows_of_the_fields_set():  # Review Focus 4
    assert converted("sort", {"field1": "", "direction1": "asc", "field2": "total", "direction2": "desc",
                              "field3": "name"}) == {"order": [{"field": "total", "direction": "desc"},
                                                               {"field": "name", "direction": "asc"}]}
    assert converted("sort", {}) == {"order": [{"field": "", "direction": "asc"}]}


def test_summarize_s_sums_become_rows_of_the_calculations_chosen():
    assert converted("summarize", {"group_by": "city", "operation1": "count", "field1": "", "operation2": "",
                                   "field2": "x", "operation3": "sum", "field3": "total"}) == {
        "group_by": "city", "sums": [{"operation": "count", "field": ""}, {"operation": "sum", "field": "total"}]}
    assert converted("summarize", {}) == {"sums": [{"operation": "count", "field": ""}]}  # the default first sum


def test_switch_s_cases_keep_their_outputs():
    assert converted("switch", {"value": "{{ json.state }}", "cases": "3", "case1": "new", "case2": "",
                                "case3": "done", "case4": "lost"}) == {
        "value": "{{ json.state }}", "cases": [{"id": "1", "operator": "equals", "value": "new"},
                                               {"id": "2", "operator": "equals", "value": ""},
                                               {"id": "3", "operator": "equals", "value": "done"}]}
    assert [one["id"] for one in converted("switch", {"value": "x"})["cases"]] == ["1", "2", "3", "4"]  # four by default


def test_sql_parameters_become_rows_keeping_their_types():  # Review Focus 5
    for kind in ("postgres", "mysql"):
        assert converted(kind, {"query": "select %s, %s, %s, %s", "parameters": [5, "{{ json.id }}", None, True]}) == {
            "query": "select %s, %s, %s, %s", "parameters": [{"value": "{{ 5 }}"}, {"value": "{{ json.id }}"},
                                                             {"value": "{{ null }}"}, {"value": "{{ true }}"}]}
    assert converted("postgres", {"query": "select 1"}) == {"query": "select 1", "parameters": []}


def test_what_is_of_version_2_or_of_another_step_is_left_as_it_is():
    given = flow(step("sort", {"order": [{"field": "x", "direction": "asc"}]}, version=2),
                 step("set", {"fields": [{"name": "a", "value": "1"}]}, node_id="b"))
    kept = copy.deepcopy(given)
    assert upgrade(given) == kept and given == kept  # a copy: the definition given is not changed


def test_a_definition_that_is_no_definition_is_given_back():
    assert upgrade(None) is None and upgrade({"nodes": "x"}) == {"nodes": "x"}


def test_a_converted_definition_is_a_valid_one():
    found = upgrade(flow(step("manualTrigger", {}, node_id="m"), step("sort", {"field1": "total"}, node_id="s"),
                         step("switch", {"value": "x", "cases": "2", "case1": "a", "case2": "b"}, node_id="w"),
                         step("postgres", {"query": "select %s", "parameters": [1]}, node_id="p")))
    errors, _warnings = definitions.check(found, full=False)
    assert [problem for problem in errors if problem.node_id in ("s", "w", "p")] == []


def test_rows_out_of_their_shape_are_refused():
    rows = {"name": "order", "kind": "rows", "max": 2, "columns": [
        {"name": "field", "kind": "text"}, {"name": "direction", "kind": "choice", "choices": ["asc", "desc"]}]}
    fits = definitions._fits
    assert fits(rows, [{"field": "a", "direction": "asc"}])
    assert not fits(rows, [{"field": "a", "direction": "asc"}] * 3)  # over its most
    assert not fits(rows, [{"field": "a", "direction": "up"}])  # not a choice
    assert not fits(rows, [{"field": "a", "direction": "asc", "other": 1}])  # a column it has not
    assert not fits(rows, "a list")
    cases = {"name": "cases", "kind": "rows", "max": 25, "ids": True, "columns": [{"name": "value", "kind": "text"}]}
    assert fits(cases, [{"id": "1", "value": "a"}, {"id": "7", "value": "b"}])
    assert not fits(cases, [{"id": "1", "value": "a"}, {"id": "1", "value": "b"}])  # an id twice
    assert not fits(cases, [{"id": "other", "value": "a"}])  # ids are numbers
    assert not fits(cases, [{"value": "a"}])  # without its id


def test_the_editor_is_told_each_step_s_version():
    from flowyard import nodes

    versions = {step["type"]: step["type_version"] for step in nodes.describe()}
    assert versions["set"] == 1 and versions["switch"] == 3  # Switch's conditions (plan 76)
    assert all(versions[kind] == 2 for kind in ("sort", "summarize", "postgres", "mysql"))


def test_a_sort_without_a_field_is_unfinished_as_before():
    """Version 1's Field 1 was required: at least one row with a field."""
    empty = step("sort", {"order": [{"field": " ", "direction": "asc"}]}, version=2, node_id="s")
    found = flow(step("manualTrigger", {}, node_id="m"), empty)
    assert [(problem.node_id, problem.field) for problem in definitions.check(found, full=True)[0]] == [("s", "order")]
    empty["params"]["order"].append({"field": "total", "direction": "desc"})
    assert definitions.check(found, full=True)[0] == []


def test_a_definition_of_odd_shapes_is_refused_in_words_not_a_crash():  # the code-simplifier's note
    odd = {"engine_version": 1, "settings": {}, "nodes": [{"id": "a", "type": ["x"], "params": {}}], "edges": []}
    assert upgrade(odd) is odd
    errors, _warnings = definitions.check(odd, full=False)
    assert errors  # refused, not a TypeError
    cases = {"name": "cases", "kind": "rows", "max": 25, "ids": True, "columns": [{"name": "value", "kind": "text"}]}
    assert definitions._fits(cases, [{"id": ["1"], "value": "a"}]) is False


def test_outputs_take_the_ids_a_definition_may_hold_as_the_editor_does():
    from flowyard import nodes

    switch = nodes.REGISTRY["switch"]
    assert switch.outputs_of({"cases": [{"id": "²", "value": ""}, {"id": "0", "value": ""}, {"id": "7", "value": ""}]}) \
        == ("7", "other")


def test_params_already_in_version_2_are_kept_whatever_the_version_says():  # review of plans 64-67, I2
    """A step pasted from an older editor and then given rows, or an API client's without type_version: its rows win,
    the boxes of version 1 go."""
    assert converted("sort", {"order": [{"field": "name", "direction": "desc"}], "field1": "total"}) == {
        "order": [{"field": "name", "direction": "desc"}]}
    assert converted("summarize", {"sums": [{"operation": "sum", "field": "total"}], "operation1": "count"}) == {
        "sums": [{"operation": "sum", "field": "total"}]}
    assert converted("switch", {"value": "x", "cases": [{"id": "1", "value": "a"}, {"id": "7", "value": "b"}],
                                "case1": "old"}) == {"value": "x", "cases": [
        {"id": "1", "operator": "equals", "value": "a"}, {"id": "7", "operator": "equals", "value": "b"}]}
    assert converted("postgres", {"query": "q %s", "parameters": [{"value": "{{ json.id }}"}]}) == {
        "query": "q %s", "parameters": [{"value": "{{ json.id }}"}]}


def test_sql_parameters_of_one_expression_are_kept_as_one():  # review of plans 64-67, I3
    assert converted("postgres", {"query": "q %s, %s", "parameters": "{{ json.ids }}"}) == {
        "query": "q %s, %s", "parameters": [], "parameters_list": "{{ json.ids }}"}


@pytest.mark.parametrize("bare", [{}, {"params": None}])
def test_a_step_without_parameters_has_none(bare):
    """A program, a person or an AI leaves them out where there is nothing to set: no window opened on such a step."""
    step = {"id": "h", "name": "Call", "type": "httpRequest", "position": [0, 0], **bare}
    assert upgrade({"nodes": [step, "odd"], "edges": []})["nodes"] == [{**step, "params": {}}, "odd"]


def _shared():
    import json
    from pathlib import Path

    return json.loads((Path(__file__).resolve().parents[1] / "frontend/src/stepVersions.cases.json")
                      .read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", _shared()["cases"])
def test_the_server_converts_as_the_editor_does(case):  # review of plans 64-67: one set of cases
    kind, before, after, *version = case
    assert converted(kind, before, *version) == after
