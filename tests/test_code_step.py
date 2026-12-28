# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step Code (plan 37; spec 2026-12-04 Akamai and Code, B): JavaScript on QuickJS over the items, once for all
or for each, with the steps' data and the environment; no files, network or modules; limits of time and memory."""
from __future__ import annotations

import pytest

from flowyard.engine import walk
from flowyard.nodes import code as code_step
from tests._engine import context, definition, edge, fields, node
from tests._speed import slower

ITEMS = [{"json": {"name": "Ada", "amount": 7}}, {"json": {"name": "Bob", "amount": 3}}]


def _run(code, mode="all", items=ITEMS, **params):
    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Fetch", fields(("x", "41")), 100),
                       node("c", "code", "Code", {"code": code, "mode": mode, **params}, 200)],
                      [edge("m", "s"), edge("s", "c")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[dict(one) for one in items], context=context(),
                       on_step=records.append)
    return outcome, records[-1]


def _out(record):
    return [one["json"] for one in record.outputs["main"]]


def test_once_for_all_items_maps_the_list():
    outcome, record = _run("return items.filter(i => i.amount > 5).map(i => ({who: i.name, twice: i.amount * 2}));")
    assert outcome.status == "success" and _out(record) == [{"who": "Ada", "twice": 14}]


def test_for_each_item_returns_one_many_or_none():
    _outcome, record = _run("if (item.name === 'Bob') return null;"
                            "return index === 0 ? [{n: 1}, {n: 2}] : {n: 3};", mode="each")
    assert _out(record) == [{"n": 1}, {"n": 2}]
    _outcome, record = _run("return {...item, seen: index};", mode="each")
    assert _out(record) == [{"name": "Ada", "amount": 7, "x": "41", "seen": 0},
                            {"name": "Bob", "amount": 3, "x": "41", "seen": 1}]


def test_steps_and_env_are_there():
    _outcome, record = _run("return [{fetched: steps['Fetch'][0].x, env}];")
    assert _out(record) == [{"fetched": "41", "env": "uat"}]


def test_a_non_object_is_refused_in_words():
    outcome, _record = _run("return [1, 2];")
    assert outcome.status == "error" and outcome.error_message == code_step.NOT_AN_OBJECT
    outcome, _record = _run("return 5;")
    assert outcome.status == "error" and outcome.error_message == code_step.NOT_A_LIST


def test_a_thrown_error_says_its_line():
    outcome, _record = _run("const a = 1;\nthrow new Error('no money');")
    assert outcome.status == "error" and outcome.error_message == code_step.FAILED
    assert outcome.error_values["detail"] == "Error: no money" and outcome.error_values["line"] == 2


def test_time_and_memory_limits_end_it_in_words():
    outcome, _record = _run("while (true) {}", time_limit=1)
    assert outcome.status == "error" and outcome.error_message == code_step.TOO_LONG
    outcome, _record = _run("let a = []; while (true) a.push('x'.repeat(1000000));")
    assert outcome.status == "error" and outcome.error_message == code_step.TOO_MUCH_MEMORY


@pytest.mark.parametrize("probe", ["typeof std", "typeof os", "typeof fetch", "typeof require", "typeof process",
                                   "typeof XMLHttpRequest", "typeof setTimeout"])
def test_the_code_has_no_files_network_or_modules(probe):
    _outcome, record = _run(f"return [{{found: {probe}}}];")
    assert _out(record) == [{"found": "undefined"}]


def test_an_import_is_refused():
    outcome, _record = _run("return import('os').then(() => [{loaded: true}]);")
    assert outcome.status == "error"


def test_files_stay_with_their_items():
    items = [{"json": {"n": 1}, "binary": {"data": {"id": "f1", "name": "a.pdf", "mime": "application/pdf",
                                                     "size": 3, "sha256": "0" * 64}}}]
    _outcome, record = _run("return {...item, more: true};", mode="each", items=items)
    assert record.outputs["main"][0]["binary"]["data"]["id"] == "f1"


def test_the_definitions_check_the_limits():
    from flowyard import definitions

    def problems(params):
        flow = definition([node("m", "manualTrigger", "Start"), node("c", "code", "Code", params, 200)],
                          [edge("m", "c")])
        return [problem.message for problem in definitions.check(flow, full=True)[0]]

    assert problems({"code": "return items;"}) == []
    assert problems({"code": "// a long one\n" + "x;" * 25_000 + "return items;"}) == []  # past a text's 10 000
    assert problems({"code": "return items;", "time_limit": 61}) and problems({"code": "x" * 100_001})


def test_the_editor_gets_a_code_area():
    from flowyard import nodes

    described = next(one for one in nodes.describe() if one["type"] == "code")
    area = next(param for param in described["params"] if param["name"] == "code")
    assert area["code"] == "javascript" and area["lines"] == 12 and "return items" in area["default"]


# --- the review of plan 37 -------------------------------------------------------------------------------------

def test_a_getter_that_never_ends_is_stopped_by_its_time_limit():
    """C1: JSON.stringify of the answer ran past the limit with the GIL held: the whole process froze."""
    import time

    began = time.monotonic()
    outcome, _record = _run("return [{get x() { while (true) {} }}];", time_limit=1)
    assert outcome.status == "error" and outcome.error_message == code_step.TOO_LONG
    assert time.monotonic() - began < 10 * slower()


def test_the_time_limit_is_the_wall_clock_not_the_process_s_cpu():
    """I2: other busy threads made the limit come early."""
    import threading

    stop = threading.Event()

    def busy():
        while not stop.is_set():
            sum(range(1000))

    threads = [threading.Thread(target=busy, daemon=True) for _ in range(3)]
    for one in threads:
        one.start()
    try:
        outcome, record = _run("const end = Date.now() + 1500; while (Date.now() < end) {} return [{done: true}];",
                               time_limit=4)
    finally:
        stop.set()
    assert outcome.status == "success" and _out(record) == [{"done": True}]


def test_once_for_all_items_can_keep_the_input_s_files():
    """I3: the code never saw the files, so it could not keep them."""
    items = [{"json": {"n": 1}, "binary": {"data": {"id": "f1", "name": "a.pdf", "mime": "application/pdf",
                                                     "size": 3, "sha256": "0" * 64}}}]
    _outcome, record = _run("return items.map((item, i) => ({json: {...item, kept: true}, binary: files[i]}));",
                            items=items)
    out = record.outputs["main"][0]
    assert out["json"] == {"n": 1, "x": "41", "kept": True} and out["binary"]["data"]["sha256"] == "0" * 64


def test_a_forged_file_is_never_kept():
    items = [{"json": {"n": 1}, "binary": {"data": {"id": "f1", "name": "a.pdf", "mime": "application/pdf",
                                                     "size": 3, "sha256": "0" * 64}}}]
    _outcome, record = _run("return [{json: {}, binary: {data: {id: 'other', name: 'x'}, "
                            "renamed: {...files[0].data, name: 'evil.exe'}}}];", items=items)
    assert record.outputs["main"][0]["binary"] == {"renamed": items[0]["binary"]["data"]}


def test_for_each_item_starts_its_sandbox_once(monkeypatch):
    """I4: the steps' data went to the engine again for every item."""
    import subprocess

    from flowyard.nodes import apart

    started = []
    real = subprocess.Popen

    def counted(*args, **kwargs):
        started.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(apart.subprocess, "Popen", counted)
    items = [{"json": {"n": number}} for number in range(20)]
    outcome, record = _run("return {n: item.n * 2};", mode="each", items=items)
    assert outcome.status == "success" and len(record.outputs["main"]) == 20 and len(started) == 1


def test_too_many_items_are_refused_before_they_cross():
    """I5: the answer grew past the engine's memory on the way to Python."""
    outcome, _record = _run("return Array(100001).fill({a: 1});")
    assert outcome.status == "error" and outcome.error_message == code_step.TOO_MANY


def test_a_promise_or_nothing_is_refused_in_words():
    outcome, _record = _run("return (async () => [{a: 1}])();")
    assert outcome.status == "error" and outcome.error_message == code_step.ASYNC
    outcome, _record = _run("return undefined;", mode="each")
    assert outcome.status == "error" and outcome.error_message == code_step.NOT_AN_OBJECT


def test_a_thrown_text_and_a_message_that_reads_like_a_limit():
    outcome, _record = _run("throw 'no money';")
    assert outcome.error_message == code_step.FAILED_SOMEWHERE and outcome.error_values["detail"] == "no money"
    outcome, _record = _run("throw new Error('the job was interrupted by the user');")
    assert outcome.error_message == code_step.FAILED


def test_other_steps_texts_keep_their_limit():
    """I6: a code area's own limit lifted every multi-line text's."""
    from flowyard import definitions

    flow = definition([node("m", "manualTrigger", "Start"),
                       node("q", "postgres", "Query", {"query": "select 1 -- " + "x" * 20_000}, 200)], [edge("m", "q")])
    assert definitions.TOO_LONG in [problem.message for problem in definitions.check(flow, full=False)[0]]


def test_a_turned_off_code_step_needs_no_valid_limit():
    from flowyard import definitions

    flow = definition([node("m", "manualTrigger", "Start"),
                       node("c", "code", "Code", {"code": "return items;", "time_limit": 99}, 200,
                            settings={"disabled": True})], [edge("m", "c")])
    assert definitions.check(flow, full=True)[0] == []
