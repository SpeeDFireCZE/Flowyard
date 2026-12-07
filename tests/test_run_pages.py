# SPDX-License-Identifier: AGPL-3.0-or-later
"""The runs on a workflow's page and the page of a run (design of runs, B7, B12; plan 12, Task 7),
without JavaScript: the list, Run and Cancel for a runner and up, each step with its data, what was
cut, and the files."""
from __future__ import annotations

import html
import io

import pytest

from flowyard import workflow_versions
from flowyard.models import Execution, Workflow, utcnow
from flowyard.runs import records
from tests._engine import definition, edge, fields, node
from tests._world import build, set_role, sign_in
from tests.conftest import form_token
from tests.test_forms import Page
from tests.test_no_inline_js import inline_problems

FLOW = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", "1")), 200)],
                  [edge("m", "s")])
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def text_of(response) -> str:
    return html.unescape(response.text)


def _run(client, ids, people, *, status="success", steps=(), files=()):
    database, store = client.app.state.database, client.app.state.files
    with database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat",
                             trigger_type="manualTrigger", start_node_id="m", definition=FLOW, version_number=None,
                             triggered_by=people["mia"].id)
        run.status = status
        refs = [store.put(db, io.BytesIO(content), execution_id=run.id, name=name, mime=mime, max_bytes=10**6,
                          run_left=10**6) for name, mime, content in files]
        for position, (node_id, name, extra) in enumerate(steps):
            row = {"position": position, "node_id": node_id, "node_name": name, "node_type": "set",
                   "status": "success", "started_at": utcnow(), "finished_at": utcnow(), "duration_ms": 12,
                   "input": [], "input_count": 0, "input_shown": 0, "outputs": {"main": []},
                   "output_counts": {"main": 0}, "outputs_shown": {"main": 0}, "error": None}
            row.update(extra)
            records.add_step(db, run.id, row)
        return run.id, refs


def test_the_workflow_s_page_lists_its_runs_newest_first_with_filters(client, world):
    people, ids = world
    first, _ = _run(client, ids, people, status="error")
    second, _ = _run(client, ids, people)
    sign_in(client, people["mia"])
    page = text_of(client.get(f"/workflows/{ids['Invoices']}"))
    assert page.index(f"/workflows/{ids['Invoices']}/runs/{second}") < page.index(f"/workflows/{ids['Invoices']}/runs/{first}")
    only = text_of(client.get(f"/workflows/{ids['Invoices']}?runs_status=error"))
    assert f"/runs/{first}\"" in only and f"/runs/{second}\"" not in only
    assert inline_problems(client.get(f"/workflows/{ids['Invoices']}").text) == []


def test_the_workflow_s_page_opens_its_runs_and_insights_from_its_head(client, world):
    """Plan 17, Task 4 (the owner): Runs (a window since plan 28b) and Insights (of this workflow) are
    buttons in the page's head, Run beside them for a runner; the list of runs stays for a browser
    without JavaScript only, and the card of the last 7 days is gone with its script."""
    people, ids = world
    workflow = ids["Invoices"]
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], workflow, target="uat", base_version=1, definition=FLOW)
    _run(client, ids, people)
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")

    def head_of(person):
        sign_in(client, person)
        page = client.get(f"/workflows/{workflow}").text
        return page, page[page.index('<div class="page-actions">'):page.index("<dialog")]

    page, head = head_of(people["mia"])
    assert '<button type="button" class="btn" data-dialog="runs-window" aria-haspopup="dialog">Runs</button>' in head  # plan 28b
    assert f'<a class="btn" href="/insights?workflow={workflow}">Insights</a>' in head
    assert f'action="/workflows/{workflow}/runs"' in head and page.count(f'action="/workflows/{workflow}/runs"') == 1
    assert 'title="Run starts the version in UAT; the editor runs what you see in it."' in head  # review, minor 9
    assert page.index('<noscript class="runs-noscript">') < page.index('id="runs-title"')
    assert "last-days-title" not in page and "/static/js/runs.js" not in page
    page, head = head_of(people["otto"])
    assert 'data-dialog="runs-window"' in head and f'href="/insights?workflow={workflow}"' in head
    assert f'action="/workflows/{workflow}/runs"' not in page


def test_run_and_cancel_are_for_a_runner_and_up(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=FLOW)
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    sign_in(client, people["otto"])
    assert f'action="/workflows/{ids["Invoices"]}/runs"' not in client.get(f"/workflows/{ids['Invoices']}").text
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    page = client.get(f"/workflows/{ids['Invoices']}").text
    assert f'action="/workflows/{ids["Invoices"]}/runs"' in page
    answer = client.post(f"/workflows/{ids['Invoices']}/runs",
                         data={"csrf_token": form_token(client, f"/workflows/{ids['Invoices']}")})
    assert answer.status_code == 303
    location = answer.headers["location"]
    assert location.startswith(f"/workflows/{ids['Invoices']}/runs/") and "saved=run_started" in location
    run_page = text_of(client.get(location))
    assert "Run started." in run_page and "Cancel" in run_page and "Waits for a worker" in run_page
    run_id = int(location.split("/runs/")[1].split("?")[0])
    answer = client.post(f"/workflows/{ids['Invoices']}/runs/{run_id}/cancel",
                         data={"csrf_token": form_token(client, location.split("?")[0])})
    assert answer.status_code == 303
    with client.app.state.database.session() as db:
        assert db.get(Execution, run_id).status == "canceled"


def test_a_workflow_without_a_trigger_says_so_on_its_page(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    answer = client.post(f"/workflows/{ids['Invoices']}/runs",
                         data={"csrf_token": form_token(client, f"/workflows/{ids['Invoices']}")})
    assert answer.status_code == 422
    assert "The workflow needs a trigger: a step that starts it." in text_of(answer)


def test_the_page_of_a_run_shows_each_step_with_its_data_and_what_was_cut(client, world):
    """Review Focus 5 included: one item larger than what is kept."""
    people, ids = world
    run_id, _ = _run(client, ids, people, steps=[
        ("m", "Start", {"node_type": "manualTrigger", "outputs": {"main": [{"json": {"who": "Ada<b>"}}]},
                        "output_counts": {"main": 1}, "outputs_shown": {"main": 1}}),
        ("s", "Set", {"input": [{"json": {"n": i}} for i in range(3)], "input_count": 1234, "input_shown": 3,
                      "outputs": {"main": []}, "output_counts": {"main": 1}, "outputs_shown": {"main": 0},
                      "status": "error", "error": {"message": "The answer was HTTP {status}: {snippet}",
                                                   "values": {"status": 404, "snippet": "gone"}, "item": 2,
                                                   "attempt": 3}}),
    ])
    sign_in(client, people["otto"])
    assert client.get(f"/workflows/{ids['Invoices']}/runs/{run_id}").status_code == 404
    sign_in(client, people["mia"])
    response = client.get(f"/workflows/{ids['Invoices']}/runs/{run_id}?step=m")
    page = text_of(response)
    assert inline_problems(response.text) == []
    assert "Ada<b>" in page and "Ada<b>" not in response.text  # escaped
    page = text_of(client.get(f"/workflows/{ids['Invoices']}/runs/{run_id}?step=s"))
    assert "3 of 1234 shown" in page
    assert "0 of 1 shown" in page
    assert "The answer was HTTP 404: gone" in page and "item 3" in page and "attempt 3" in page
    Page(response.text).assert_in_page_links_land()


def test_files_have_a_download_and_pictures_a_preview_never_an_svg(client, world):
    people, ids = world
    run_id, refs = _run(client, ids, people, files=[("a.png", "image/png", PNG), ("b.svg", "image/svg+xml", b"<svg/>")])
    png, svg = refs
    _run_step = [("m", "Start", {"outputs": {"main": [{"json": {}, "binary": {"one": png.to_json(), "two": svg.to_json()}}]},
                                 "output_counts": {"main": 1}, "outputs_shown": {"main": 1}})]
    with client.app.state.database.session() as db:
        records.add_step(db, run_id, {"position": 0, "node_id": "m", "node_name": "Start", "node_type": "manualTrigger",
                                      "status": "success", "started_at": utcnow(), "finished_at": utcnow(),
                                      "duration_ms": 1, "input": [], "input_count": 0, "input_shown": 0,
                                      **_run_step[0][2]})
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}/runs/{run_id}?step=m").text
    base = f"/workflows/{ids['Invoices']}/runs/{run_id}/files"
    assert f'href="{base}/{png.id}"' in page and f'href="{base}/{svg.id}"' in page
    assert f'src="{base}/{png.id}?inline=1"' in page and f'src="{base}/{svg.id}?inline=1"' not in page
    picture = client.get(f"{base}/{png.id}?inline=1")
    assert picture.headers["content-disposition"].startswith("inline;") and picture.content == PNG
    drawing = client.get(f"{base}/{svg.id}?inline=1")
    assert drawing.headers["content-disposition"].startswith("attachment;")
    assert drawing.headers["content-security-policy"] == "default-src 'none'; sandbox"


def test_the_page_of_a_run_carries_the_data_of_one_step_at_most(client, world):
    """Review of plan 12, I3: the page and its live part carried every step's data (8 MiB for ten
    steps of 450 KB), fetched again every 2 s. Without ?step= only the failed step's data."""
    people, ids = world
    big = {"outputs": {"main": [{"json": {"text": "x" * 1000}}]}, "output_counts": {"main": 1},
           "outputs_shown": {"main": 1}}
    run_id, _ = _run(client, ids, people, status="error",
                     steps=[(f"s{n}", f"Step {n}", big) for n in range(5)])
    with client.app.state.database.session() as db:
        db.get(Execution, run_id).error_node_id = "s3"
    sign_in(client, people["mia"])
    base = f"/workflows/{ids['Invoices']}/runs/{run_id}"
    assert client.get(base).text.count('class="run-item"') == 1  # the failed step's
    assert client.get(base + "?step=s1").text.count('class="run-item"') == 1
    assert client.get(base + "?fragment=run").status_code == 404  # no live part any more (plan 16): the editor reads the run
    page = client.get(base).text
    assert all(f'href="{base}?step=s{n}#step-s{n}"' in page for n in (0, 1, 2, 4))  # s3's data are there
    assert client.get(base + "?step=nothing").status_code == 200


def test_cancel_goes_with_the_run_and_an_ended_run_says_so(client, world):
    """Review of plan 12, M3: Cancel stayed after the run ended, and its use said "Run stopped."."""
    people, ids = world
    run_id, _ = _run(client, ids, people, status="success")
    sign_in(client, people["mia"])
    base = f"/workflows/{ids['Invoices']}/runs/{run_id}"
    assert f'action="{base}/cancel"' not in client.get(base).text
    answer = client.post(base + "/cancel", data={"csrf_token": form_token(client, f"/workflows/{ids['Invoices']}")})
    assert answer.status_code == 303 and "saved=run_ended" in answer.headers["location"]
    api = client.post(f"/api/v1/runs/{run_id}/cancel", json={}, headers={"X-Flowyard": "1"})
    assert api.status_code == 422 and api.json()["problems"][0]["message"] == "The run had already ended."
    queued, _ = _run(client, ids, people, status="queued")
    assert f'action="/workflows/{ids["Invoices"]}/runs/{queued}/cancel"' in \
        client.get(f"/workflows/{ids['Invoices']}/runs/{queued}").text


def test_odd_addresses_are_no_500(client, world):
    """Review of plan 12, M4."""
    people, ids = world
    run_id, _ = _run(client, ids, people)
    sign_in(client, people["mia"])
    assert client.get(f"/workflows/{ids['Invoices']}?runs_page=" + "9" * 5000).status_code == 200
    # a control character in the path is refused at the door since the audit of 5. 12. (400); in the query it is data
    assert client.get(f"/api/v1/runs/{run_id}/steps/a%00b", headers={"X-Flowyard": "1"}).status_code == 400
    assert client.get(f"/api/v1/runs/{run_id}/steps/a%20b%7Bc", headers={"X-Flowyard": "1"}).status_code == 404
    assert client.get(f"/workflows/{ids['Invoices']}/runs/{run_id}?step=a%00b").status_code == 200


def test_the_list_names_who_started_a_run_and_refreshes_without_javascript(client, world):
    """Review of plan 12, M9 (B7: a run started by hand names the person)."""
    people, ids = world
    _run(client, ids, people)
    sign_in(client, people["mia"])
    page = text_of(client.get(f"/workflows/{ids['Invoices']}"))
    assert "Manual trigger, Mia" in page
    assert f'href="/workflows/{ids["Invoices"]}#runs"' in client.get(f"/workflows/{ids['Invoices']}").text


# -- plan 16, Task 5: a run's address opens the editor on the tab Runs -------------------------------
def test_a_run_s_address_is_the_editor_on_the_tab_runs_and_the_breakdown_is_only_without_javascript(client, world,
                                                                                                    monkeypatch):
    """Review Focus 5 of plan 16: a reader too, read only; the breakdown only in <noscript>."""
    from flowyard.web import editor
    from tests._world import set_role

    monkeypatch.setattr(editor, "built", lambda: {"js": "assets/editor.js", "css": []})
    people, ids = world
    big = {"outputs": {"main": [{"json": {"text": "seen"}}]}, "output_counts": {"main": 1}, "outputs_shown": {"main": 1}}
    run_id, _ = _run(client, ids, people, status="error", steps=[("s1", "Step one", big)])
    with client.app.state.database.session() as db:
        db.get(Execution, run_id).error_node_id = "s1"
    base = f"/workflows/{ids['Invoices']}/runs/{run_id}"
    sign_in(client, people["mia"])
    page = client.get(base).text
    assert 'class="editor-page"' in page and f'data-workflow="{ids["Invoices"]}"' in page
    assert 'data-read-only="false"' in page
    hidden = page[page.index('<noscript class="run-noscript">'):page.index("</noscript>", page.index('<noscript class="run-noscript">'))]
    assert 'class="run-item"' in hidden and "Step one" in hidden
    assert page.count('class="run-item"') == 1  # nowhere else
    assert client.get(f"/workflows/{ids['Invoices']}/editor?run={run_id}").status_code == 200
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    sign_in(client, people["otto"])
    assert 'data-read-only="true"' in client.get(base).text
    assert client.get(f"/workflows/{ids['Notes']}/runs/{run_id}").status_code == 404  # a run of another workflow


def test_without_a_built_editor_a_run_s_address_shows_the_breakdown(client, world, monkeypatch):
    from flowyard.web import editor

    monkeypatch.setattr(editor, "built", lambda: None)
    people, ids = world
    run_id, _ = _run(client, ids, people, status="success", steps=[("s1", "Step one", {})])
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}/runs/{run_id}").text
    assert "Step one" in page and '<noscript class="run-noscript">' not in page


def test_a_run_s_address_names_the_run_and_offers_refresh_without_javascript(client, world, monkeypatch):
    """Review of plan 16, M9: a heading, a title and Refresh; no live part of the old page."""
    from flowyard.web import editor

    monkeypatch.setattr(editor, "built", lambda: {"js": "assets/editor.js", "css": []})
    people, ids = world
    run_id, _ = _run(client, ids, people, status="running", steps=[("s1", "Step one", {})])
    base = f"/workflows/{ids['Invoices']}/runs/{run_id}"
    sign_in(client, people["mia"])
    page = client.get(base).text
    hidden = page[page.index('<noscript class="run-noscript">'):]
    with client.app.state.database.session() as db:  # named by its date and time, not its number (the owner)
        run = db.get(Execution, run_id)
        when = (run.started_at or run.queued_at).strftime("%m/%d/%Y, %I:%M:%S %p")
    assert f"<h1>Run {when}</h1>" in hidden and f'href="{base}">Refresh</a>' in hidden
    assert f"<title>Run {when} · Invoices · Flowyard</title>" in page
    assert "data-live-fragment" not in page


def test_run_of_a_webhook_start_opens_the_editor_listening(client, world):
    """Plan 19, Task 1 (the owner): Run never makes up a call; the editor listens on the test address."""
    people, ids = world
    hooked = definition([node("w", "webhookTrigger", "Hook", {"path": "page/hook", "method": "POST"}),
                         node("s", "set", "Set", fields(("x", "1")), 200)], [edge("w", "s")])
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=hooked)
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}").text
    head = page[page.index('<div class="page-actions">'):page.index("<dialog")]
    assert f'<a class="btn primary" href="/workflows/{ids["Invoices"]}/editor?listen=w">' in head
    assert f'action="/workflows/{ids["Invoices"]}/runs"' not in head


def test_the_listen_link_holds_any_step_id(client, world):
    """Review of plan 19: an id is only length-checked; & or # broke the address."""
    people, ids = world
    hooked = definition([node("a&b#c", "webhookTrigger", "Hook", {"path": "page/odd", "method": "POST"})], [])
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=hooked)
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}").text
    assert f'href="/workflows/{ids["Invoices"]}/editor?listen=a%26b%23c"' in page


def test_the_page_carries_the_run_window_and_its_texts(client, world):
    """Plan 28b (the owner, 30. 11.): Run answers in a window on the page; its words come from the page."""
    people, ids = world
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=FLOW)
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}").text
    assert 'id="run-result"' in page and 'closedby="closerequest"' in page and "data-run-result-text" in page and "data-run-result-link" in page
    for attribute in ("data-text-running", "data-text-success", "data-text-error", "data-text-canceled",
                      "data-text-refused", "data-text-refused-plain", "data-text-failed-plain", "data-text-lost"):
        assert attribute in page, attribute
    assert "The run succeeded ({duration})." in html.unescape(page)
    from flowyard.models import User

    with client.app.state.database.session() as db:  # a text with a placeholder is translated too (walk-through)
        db.get(User, people["mia"].id).language = "cs"
    czech = html.unescape(client.get(f"/workflows/{ids['Invoices']}").text)
    assert "Běh proběhl ({duration})." in czech and "Běh selhal v kroku {step}: {message}" in czech
    assert inline_problems(page) == []


def test_runs_open_in_a_window_framing_the_editor_s_runs(client, world):
    """Plans 28b, 28c (the owner, 3. 12.): Runs opens a window on the page that frames the editor's tab Runs (the list,
    the run's flow and its steps' data), loaded when it opens; Open in the editor over the whole page."""
    people, ids = world
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}").text
    assert 'data-dialog="runs-window"' in page and 'id="runs-window"' in page
    window = page[page.index('id="runs-window"'):]
    window = window[:window.index("</dialog>")]
    assert f'data-src="/workflows/{ids["Invoices"]}/editor?runs=1&amp;embed=1"' in window
    assert '<iframe class="runs-frame"' in window and ' src=' not in window.split("<iframe", 1)[1].split(">", 1)[0]
    assert f'href="/workflows/{ids["Invoices"]}/editor?runs=1"' in window  # Open in the editor
    assert "runs-table" not in window and "&lt;" not in window
    assert inline_problems(page) == []
