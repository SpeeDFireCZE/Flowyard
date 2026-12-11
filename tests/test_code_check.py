# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 81 (the owner, 11. 12. 2026): the Code step's syntax checked as it is written, by the same QuickJS as its runs,
only compiled (never run); the step is unfinished while it does not compile; a run's error carries its line."""
from __future__ import annotations

import pytest

from flowyard import definitions
from flowyard.nodes import code
from tests._engine import definition, edge, node
from tests._world import API, build, sign_in

BROKEN = "const a = 1;\nreturn items.map(x => (x;\n"


@pytest.fixture(autouse=True)
def fresh():
    code.CHECKED.clear()


def test_a_syntax_error_is_found_at_the_code_s_own_line_and_column():  # Review Focus 2
    assert code.syntax(BROKEN, "all") == (2, 25, "SyntaxError: Unexpected token ';'")
    assert code.syntax("return items.map(x => ({ ...x, ok: true }));", "all") is None
    assert code.syntax("return { ...item, n: index };", "each") is None
    assert code.syntax("return items\n  .filter(x =>\n    x.a > 1))", "all")[:2] == (3, 13)


def test_the_check_only_compiles_never_runs(tmp_path):  # Review Focus 1
    marker = tmp_path / "ran"
    # a never-ending loop and a throw at the top: compiling is all, so neither happens
    assert code.syntax("while (true) {}\nthrow new Error('ran');", "all") is None
    assert not marker.exists()


def test_the_same_code_is_checked_once(monkeypatch):
    started = []
    real = code._compiled

    def counted(*args):
        started.append(args)
        return real(*args)

    monkeypatch.setattr(code, "_compiled", counted)
    code.syntax(BROKEN, "all")
    code.syntax(BROKEN, "all")
    assert len(started) == 1


def test_a_step_that_does_not_compile_is_unfinished_with_its_line():
    flow = definition([node("m", "manualTrigger", "Start"), node("c", "code", "Shape", {"code": BROKEN})],
                      [edge("m", "c")])
    # only the full check compiles (the editor's and Save to production): a run's or an import's check never starts
    # a process for it (code review of 1.2.0, M1)
    assert not [problem for problem in definitions.check(flow, full=False)[1] if problem.node_id == "c"]
    errors, _none = definitions.check(flow, full=True)
    found = [problem for problem in errors if problem.node_id == "c"]
    assert [(problem.field, problem.message, problem.values) for problem in found] == [
        ("code", code.SYNTAX, {"line": 2, "column": 25, "detail": "SyntaxError: Unexpected token ';'"})]
    flow["nodes"][1]["settings"] = {"disabled": True}  # a step turned off needs nothing
    assert not [problem for problem in definitions.check(flow, full=True)[0] if problem.node_id == "c"]


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def test_the_editor_asks_while_it_is_written_and_the_check_says_the_line(world):
    client, people, ids = world
    assert client.post("/api/v1/code/check", headers=API, json={"code": BROKEN, "mode": "all"}).status_code == 401
    sign_in(client, people["mia"])
    said = client.post("/api/v1/code/check", headers=API, json={"code": BROKEN, "mode": "all"})
    assert said.status_code == 200
    assert said.json()["problem"] == {"line": 2, "column": 25,
                                      "message": "Line 2, column 25: SyntaxError: Unexpected token ';'"}
    fine = client.post("/api/v1/code/check", headers=API, json={"code": "return items;", "mode": "each"})
    assert fine.json() == {"problem": None}
    flow = definition([node("m", "manualTrigger", "Start"), node("c", "code", "Shape", {"code": BROKEN})],
                      [edge("m", "c")])
    checked = client.post(f"/api/v1/workflows/{ids['Invoices']}/check", headers=API, json={"definition": flow})
    [problem] = [one for one in checked.json()["problems"] if one["node_id"] == "c"]
    assert (problem["field"], problem["line"], problem["column"]) == ("code", 2, 25)


def test_a_run_s_error_carries_its_line():
    from types import SimpleNamespace

    from flowyard.web.api.runs import step_json

    step = SimpleNamespace(position=1, node_id="c", node_name="Shape", node_type="code", status="error", reused=False,
                           times=1, started_at=None, finished_at=None, duration_ms=1, input_count=1, input_shown=1,
                           output_counts={}, outputs_shown={},
                           error={"message": code.FAILED, "values": {"line": 4, "detail": "ReferenceError: x"}})
    assert step_json(step)["error"]["line"] == 4


def test_the_editor_knows_quickjs_s_own_globals():
    """The editor marks a name nothing declares (frontend/src/settings/codeMarks.js): its list of the engine's globals
    is QuickJS's own, so no global of the engine is marked and none of a browser is taken for one."""
    import json
    import re
    from pathlib import Path

    import quickjs

    written = Path(__file__).parent.parent / "frontend" / "src" / "settings" / "codeMarks.js"
    listed = re.search(r"export const GLOBALS = (\[.*?\]);", written.read_text(), re.DOTALL)
    engine = json.loads(quickjs.Context().eval("JSON.stringify(Object.getOwnPropertyNames(globalThis).sort())"))
    assert json.loads(listed.group(1)) == engine
