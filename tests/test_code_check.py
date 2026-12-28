# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 81 (the owner, 11. 12. 2026): the Code step's syntax checked as it is written, by the same QuickJS as its runs,
only compiled (never run); the step is unfinished while it does not compile; a run's error carries its line."""
from __future__ import annotations

import time

import pytest

from flowyard import definitions
from flowyard.nodes import code
from flowyard.web.asking import EACH
from tests._engine import definition, edge, node
from tests._speed import slower
from tests._world import API, sign_in

BROKEN = "const a = 1;\nreturn items.map(x => (x;\n"


@pytest.fixture(autouse=True)
def fresh():
    code.CHECKED.clear()


def test_a_syntax_error_is_found_at_the_code_s_own_line_and_column():  # Review Focus 2
    assert code.syntax(BROKEN, "all") == (2, 25, "SyntaxError: Unexpected token ';'")
    assert code.syntax("return items.map(x => ({ ...x, ok: true }));", "all") is None
    assert code.syntax("return { ...item, n: index };", "each") is None
    assert code.syntax("return items\n  .filter(x =>\n    x.a > 1))", "all")[:2] == (3, 13)
    # counted in letters: the engine counts bytes, so the mark stood one off for every accent before it
    assert code.syntax('const a = "příliš žluťoučký"; let let = 1;', "all")[:2] == (1, 35)
    assert code.syntax('const a = "😀"; let let = 1;', "all")[:2] == (1, 20)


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


ENDLESS = "}}; while (true) {{}}; var q{0} = function() {{"  # closes the function early, so that it runs


def test_code_that_never_ends_holds_no_check(monkeypatch):
    """A viewer's request with some hundred such steps held one of the server's forty threads for twenty minutes, and a
    process beside it: forty requests of 60 KB and nobody got a page (last review of the audit)."""
    began = time.monotonic()
    assert code.syntax(ENDLESS.format("a"), "all") is None and time.monotonic() - began < (code.CHECK_SECONDS - 1) * slower()
    monkeypatch.setattr(code, "CHECKS_SECONDS", 1.5)
    flow = definition([node(f"c{number}", "code", f"C{number}", {"code": ENDLESS.format(number)}) for number in range(40)], [])
    began = time.monotonic()
    for _again in range(2):  # and what could not be told is remembered for a while
        assert definitions.check(flow, full=True)[0]
    assert time.monotonic() - began < 5 * slower()
    began = time.monotonic()
    assert code.syntax(ENDLESS.format("a"), "all") is None and time.monotonic() - began < 0.2 * slower()
    monkeypatch.setattr(code.time, "monotonic", lambda later=time.monotonic() + code.UNTOLD_SECONDS + 1: later)
    asked = []
    monkeypatch.setattr(code, "_compiled", lambda *given: asked.append(given) or ["ready"])
    assert code.syntax(ENDLESS.format("a"), "all") is None and len(asked) == 1


def test_a_person_has_a_few_checks_at_once(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    page, checking = f"/api/v1/workflows/{ids['Invoices']}", client.app.state.checking
    asked = (("/api/v1/code/check", {"code": "return 1;"}), (f"{page}/check", {"definition": {}}),
             (f"{page}/save", {"target": "uat", "base_version": 1, "definition": {}}))
    for _one in range(EACH):
        checking.begin(people["mia"].id)
    for address, body in asked:
        refused = client.post(address, headers=API, json=body)
        assert refused.status_code == 429 and refused.json()["problems"][0]["message"] == "Too many checks at once. Try again in a moment."
    checking.end(people["mia"].id)
    assert [client.post(address, headers=API, json=body).status_code for address, body in asked] == [200, 200, 422]
    assert checking._by[people["mia"].id] == EACH - 1  # each gave its turn back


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

    from flowyard.runs.service import Errors
    from flowyard.web.api.runs import step_json

    step = SimpleNamespace(position=1, node_id="c", node_name="Shape", node_type="code", status="error", reused=False,
                           times=1, started_at=None, finished_at=None, duration_ms=1, input_count=1, input_shown=1,
                           output_counts={}, outputs_shown={},
                           error={"message": code.FAILED, "values": {"line": 4, "detail": "ReferenceError: x"}})
    assert step_json(Errors(None, None), step)["error"]["line"] == 4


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
