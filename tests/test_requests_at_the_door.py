# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a request may take from the server before anybody knows who sends it, and what of the database it holds (audit of
24. 12. 2026): bodies of two lengths, names of charsets, a million wrong items; one connection a request, given back before
the answer goes out; a full pool that signs nobody out."""
from __future__ import annotations

import concurrent.futures
import encodings
import io
import re
import resource
import socket
import time
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from flowyard import charsets
from flowyard.models import Credential, Workflow
from flowyard.runs import records
from tests._engine import definition, node
from tests._live import served
from tests._speed import slower
from tests._world import API, build, sign_in

pytestmark = pytest.mark.database
ROOT = Path(__file__).resolve().parents[1]


# --- bodies ------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("address", "kind"), [("/api/v1/projects", "application/json"),
                                               ("/login", "multipart/form-data; boundary=x")])
def test_a_body_with_both_lengths_is_refused_unread(client, address, kind):
    """Content-Length: 5 let it in, and the server then read the chunks without end: HTTP says that the chunks win."""
    head = (f"POST {address} HTTP/1.1\nHost: localhost\nX-Flowyard: 1\nContent-Type: {kind}\nContent-Length: 5\n"
            "Transfer-Encoding: chunked\nConnection: close\n\n")
    piece = b"%x\r\n%s\r\n" % (2**20, b"x" * 2**20)
    with served(client.app) as live:
        assert live.raw(head, [b'5\r\n{"a":\r\n', *[piece] * 8]).startswith(b"HTTP/1.1 411 ")
        assert live.raw(head.replace("Content-Length: 5\n", "")).startswith(b"HTTP/1.1 411 ")
        honest = head.replace("Transfer-Encoding: chunked\n", "").replace(": 5", ": 13")
        assert live.raw(honest, [b'{"name": "x"}']).split(b" ")[1] in (b"401", b"403", b"400")  # read, and nobody's


def test_a_charset_nobody_knows_leaves_nothing_in_the_memory(client):
    """Python keeps every name it was asked for and does not know: 60 KB a request, from anybody, for ever."""
    for number in range(5):
        for name in (f"strange-{number}", f"utf--{'-' * number}8", "x" * 60_000):
            client.get("/static/favicon.svg", headers={"Content-Type": f"multipart/form-data; boundary=x; charset={name}"})
            charsets.known(name)
    kept = [name for name in encodings._cache if "strange" in str(name) or "--" in str(name) or len(str(name)) > 100]
    assert kept == []
    assert client.post("/login", content=b"--x--\r\n", headers={
        "Content-Type": "multipart/form-data; boundary=x; charset=strange"}).status_code == 415


@pytest.mark.parametrize(("address", "body"), [
    ("/api/v1/api-keys", b'{"name": "x", "scopes": [%s1]}' % (b"1," * 900_000)),
    ("/api/v1/workflows/1", b'{"tags": [%s1]}' % (b"1," * 900_000)),
    ("/api/v1/me/api-keys", b"{%s}" % b",".join(b'"k%d":1' % number for number in range(150_000))),
    ("/api/v1/credentials", b'{"project": 1, "name": "x", "type": "bearer", "production": {%s}}'
     % b",".join(b'"k%d":1' % number for number in range(150_000))),
])
def test_a_body_of_wrong_items_is_a_few_problems_not_a_million(world, address, body):
    """One request of 2 MB took a gigabyte and three seconds in which nobody was served."""
    client, people, _ids = world
    sign_in(client, people["otto"])
    before, began = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, time.process_time()  # not the machine's load
    answer = client.request("PATCH" if "workflows" in address else "POST", address, content=body,
                            headers={**API, "Content-Type": "application/json"})
    assert answer.status_code == 422 and len(answer.json()["problems"]) <= 20
    assert time.process_time() - began < 2.5 * slower() and resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before < 120_000


def test_a_page_s_form_that_is_too_large_gets_a_page(world):
    client, people, _ids = world
    sign_in(client, people["mia"])
    large = {"file": ("x.json", b"x" * 2_200_000)}
    answer = client.post("/workflows/import", files=large)
    assert answer.status_code == 413 and answer.headers["content-type"].startswith("text/html")
    assert "larger than 2 MB" in answer.text and 'class="sidebar"' in answer.text  # a page of Flowyard's, in one's language
    api = client.post("/api/v1/projects", content=b" " * 2_200_000, headers={**API, "Content-Type": "application/json"})
    assert (api.status_code, api.json()) == (413, {"error": "too_large"})


# --- the database ---------------------------------------------------------------------------------------------------------------

def _hold(database):
    """Every connection of the pool, lent."""
    if database.backend != "postgresql":
        pytest.skip("the pool of PostgreSQL")
    return [database.engine.connect() for _ in range(database.engine.pool.size())]


def test_a_file_asked_for_in_many_ways_is_remembered_once():
    """/css/././app.css is /css/app.css: each way of writing it was kept for good, and three thousand of them were 109 MB."""
    from flowyard.web import base

    plain = base.version_of("/static/css/app.css")
    before = len(base._VERSIONS)
    assert plain and {base.version_of(f"/static/{'./' * number}css/../css/{'./' * number}app.css") for number in range(50)} == {plain}
    assert len(base._VERSIONS) == before


def test_what_begins_with_a_dot_is_no_page_s_file(tmp_path):
    """Vite writes beside the editor's build which version it is of, and anybody read it."""
    from flowyard.web import _PageFiles

    for name in ("editor/.vite/version.txt", "editor/app.js", ".hidden"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("1.2.3")
    app = Starlette(routes=[Mount("/static", _PageFiles(directory=str(tmp_path)))])
    with TestClient(app) as files:
        assert [files.get(f"/static/{name}").status_code for name in ("editor/app.js", "editor/.vite/version.txt", "editor/x/../.vite/version.txt", ".hidden")] == [200, 404, 404, 404]


def test_more_pages_at_once_than_the_pool_has_connections(world):
    """Each page held one and waited for a second, its side panel's: a dozen stopped the whole instance for ten seconds."""
    client, people, _ids = world
    database = client.app.state.database
    if database.backend != "postgresql":
        pytest.skip("the pool of PostgreSQL")
    with served(client.app) as live:
        signed_in = {"Cookie": f"flowyard_session={live.cookie(people['mia'])['flowyard_session']}"}

        def one(_number):
            began = time.monotonic()
            with live.client() as browser:
                answer = browser.get("/projects", headers=signed_in)
            return time.monotonic() - began, answer.status_code, "menu-projects" in answer.text

        many = database.engine.pool.size() * 3
        with concurrent.futures.ThreadPoolExecutor(many) as threads:
            found = list(threads.map(one, range(many)))
    assert {(status, projects) for _took, status, projects in found} == {(200, True)}
    assert max(took for took, _status, _projects in found) < 9 * slower()


def test_a_file_nobody_reads_holds_no_connection(world):
    """The request's session ended only after its answer: as many slow downloads as the pool has, and nobody was served."""
    client, people, ids = world
    database, files = client.app.state.database, client.app.state.files
    if database.backend != "postgresql":
        pytest.skip("the pool of PostgreSQL")
    with database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat", trigger_type="manualTrigger",
                             start_node_id="m", definition=definition([node("m", "manualTrigger", "Start")], []),
                             version_number=None, triggered_by=None)
        ref = files.put(db, io.BytesIO(b"x" * 20 * 2**20), execution_id=run.id, name="a.bin", mime="application/octet-stream",
                        max_bytes=2**30, run_left=2**30)
        run_id = run.id
    slow = []
    with served(client.app) as live:
        cookie = live.cookie(people["mia"])["flowyard_session"]
        try:
            for _ in range(4):
                one = socket.socket()
                one.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                one.connect(("127.0.0.1", live.port))
                one.sendall(f"GET /api/v1/runs/{run_id}/files/{ref.id} HTTP/1.1\r\nHost: localhost\r\n"
                            f"Cookie: flowyard_session={cookie}\r\n\r\n".encode())
                slow.append(one)
            assert all(one.recv(12) == b"HTTP/1.1 200" for one in slow)
            time.sleep(0.5)
            assert database.pool_status()["in_use"] == 0
        finally:
            for one in slow:
                one.close()


def test_an_answer_says_it_is_stored_only_once_it_is(world, monkeypatch):
    """The API of credentials said 201 and only then committed: a database that went away lost what it had confirmed."""
    from sqlalchemy.orm import Session

    client, people, ids = world
    sign_in(client, people["mia"])
    real = Session.commit

    def seen(session, _context, _instances):
        session.info["made"] = session.info.get("made") or any(isinstance(one, Credential) for one in session.new)

    def lost(self):
        if self.info.get("made"):
            raise OperationalError("COMMIT", None, Exception("connection refused"))
        return real(self)

    monkeypatch.setattr(Session, "commit", lost)
    event.listen(Session, "before_flush", seen)
    try:
        answer = client.post("/api/v1/credentials", headers=API, json={
            "project": ids["finance"], "name": "C", "type": "bearer", "production": {"token": "x"},
            "production_hosts": "api.example.com"})
    finally:
        event.remove(Session, "before_flush", seen)
        monkeypatch.setattr(Session, "commit", real)
    assert (answer.status_code, answer.json()) == (503, {"error": "busy"})
    with client.app.state.database.session() as db:
        assert db.query(Credential).count() == 0


def test_a_busy_database_signs_nobody_out(world, monkeypatch):
    """A full pool sent signed-in people to the sign-in page, threw their form away, and called good keys unknown."""
    from flowyard import db as databases
    from flowyard.web import base

    client, people, _ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    monkeypatch.setattr(databases, "POOL_TIMEOUT_SECONDS", 1)
    if database.backend == "postgresql":
        database.reconfigure(pool_size=3, pooled=True)
        held = _hold(database)
    else:
        held = []

        def locked(**_more):
            raise OperationalError("SELECT 1", None, Exception("database is locked"))

        monkeypatch.setattr(database, "_sessions", locked)
    try:
        answers = [client.get("/projects", follow_redirects=False), client.get("/api/v1/me"),
                   client.post("/projects", data={"project_name": "typed for an hour"}, follow_redirects=False)]
        client.cookies.clear()
        answers.append(client.get("/api/v1/workflows", headers={"Authorization": "Bearer fy_something"}))
        nobody = client.get("/static/favicon.svg")
    finally:
        for one in held:
            one.close()
    assert [(one.status_code, one.headers.get("retry-after")) for one in answers] == [(503, base.BUSY_RETRY_AFTER)] * 4
    assert answers[1].json() == answers[3].json() == {"error": "busy"} and "Try again in a moment" in answers[0].text
    assert nobody.status_code == 200


def test_every_route_opens_the_database_the_one_way():
    """A dependency with `yield` ends after the answer unless its scope is the function's, and two scopes in one request are
    two sessions: every route takes web/base.py's."""
    found = [f"{path.relative_to(ROOT)}:{number}" for path in sorted((ROOT / "flowyard").rglob("*.py"))
             for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             if re.search(r"Depends\(\s*(?:base\.)?get_db", line)]
    assert len(found) == 1 and found[0].startswith("flowyard/web/base.py:")


# --- what a browser keeps, a monitor asks, and a person sees ---------------------------------------------------------------------

def _kept(answer) -> bool:
    return "immutable" in answer.headers.get("cache-control", "")


def test_a_browser_keeps_a_file_only_under_its_own_version(client, tmp_path, monkeypatch):
    """During an update the new script came under the old version's address, and a file not there yet was kept too: for a
    year."""
    from flowyard.web import base

    address = base.asset("/static/js/app.js")
    assert _kept(client.get(address)) and not _kept(client.get("/static/js/app.js?v=ffffffffffff"))
    assert not _kept(client.get("/static/js/app.js"))
    missing = client.get("/static/editor/assets/index-NotHere.js")
    assert missing.status_code == 404 and not _kept(missing)
    (tmp_path / "js").mkdir()
    (tmp_path / "js" / "app.js").write_text("old()")
    monkeypatch.setattr(base, "STATIC_DIR", tmp_path)
    before = base.asset("/static/js/app.js")
    (tmp_path / "js" / "app.js").write_text("the new one()")
    assert base.asset("/static/js/app.js") != before != address
    assert not _kept(client.get(before))  # the old version's address no longer names what is there


def test_an_address_with_accents_is_taken_as_browsers_send_it(make_client):
    from flowyard.config import parse_allowed_hosts, parse_public_origin

    assert parse_public_origin("https://žena.example:8443/") == "https://xn--ena-b3a.example:8443"
    assert parse_public_origin("https://[::1]:8460") == "https://[::1]:8460"
    assert parse_allowed_hosts("Žena.example, flow.example.") == ("xn--ena-b3a.example", "flow.example")
    client = make_client(public_origin=parse_public_origin("https://žena.example"))
    people, _ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    answer = client.post("/api/v1/projects", json={"name": "Trips"}, headers={**API, "Origin": "https://xn--ena-b3a.example"})
    assert answer.status_code == 201


def test_head_is_get_without_its_body(world):
    """A monitor that asks with HEAD, as some do, called Flowyard down for ever: 405 on every page."""
    client, _people, ids = world
    for address, status in (("/healthz", 200), ("/login", 200), ("/projects", 303), ("/api/v1/me", 401), ("/nothing", 404)):
        answer = client.head(address, follow_redirects=False)
        assert (answer.status_code, answer.content) == (status, b""), address
    assert client.head("/webhook/whatever").status_code == 405  # a GET may run a workflow: a look never does
    with served(client.app) as live:
        assert live.raw("HEAD /login HTTP/1.1\nHost: localhost\nConnection: close\n\n").endswith(b"\r\n\r\n")


def test_what_fails_while_the_server_stops_is_still_told(settings, monkeypatch):
    """The notifications ended first: a backup that failed in those seconds was told a day later."""
    from fastapi.testclient import TestClient

    from flowyard import tasks
    from flowyard.notifications import events
    from flowyard.runs import workers
    from flowyard.web import create_app

    order = []
    for owner, name in ((tasks.TaskRunner, "stop"), (workers.Workers, "stop"), (events, "stop")):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name, lambda *given, _real=real, _who=owner.__name__, **more: (
            order.append(_who.rsplit(".", 1)[-1]), _real(*given, **more))[1])
    with TestClient(create_app(settings)):
        order.clear()
    assert order.index("events") > max(order.index("TaskRunner"), order.index("Workers"))


def test_whether_an_update_may_run_is_asked_once_not_for_every_page(world, monkeypatch):
    """Six processes of git for each page of an admin while a new release waited."""
    from flowyard import instance_settings, updates
    from flowyard.web import navigation

    client, people, _ids = world
    asked = []
    with client.app.state.database.session() as db:
        instance_settings.set(db, updates.LATEST_KEY, "9.9.9")
    monkeypatch.setattr(updates, "why_no_update", lambda *_given, **_more: asked.append(1))
    sign_in(client, people["admin"])
    for _ in range(3):
        assert "9.9.9" in client.get("/projects").text
    assert len(asked) == 1 and navigation.WHY_KEPT >= 60


def test_a_form_sent_after_the_session_ended_comes_back_to_its_page(client):
    """Its own address takes only a form: sign-in led to "Error 405, Something went wrong", for 109 of 114 forms."""
    def next_of(**headers):
        return client.post("/projects/2/variables", headers=headers, follow_redirects=False).headers["location"]

    assert next_of(Referer="http://testserver/projects/2?tab=1") == "/login?next=/projects/2%3Ftab%3D1"
    assert next_of() == next_of(Referer="https://evil.example/projects/2") == next_of(Referer="http://testserver//evil") \
        == "/login?next=/"
    assert client.get("/projects/2?tab=1", follow_redirects=False).headers["location"] == "/login?next=/projects/2%3Ftab%3D1"


def test_an_old_tab_s_form_says_to_reload_the_page(world):
    client, people, _ids = world
    sign_in(client, people["admin"])
    answer = client.post("/projects", data={"project_name": "Trips", "csrf_token": "of another session"})
    assert answer.status_code == 403 and "Reload the page and try again" in answer.text


def test_the_api_writes_its_answers_off_the_event_loop(world, monkeypatch):
    """FastAPI wrote them on it: two megabytes of a step's data, and nobody else was served for half a second."""
    import asyncio

    from starlette.responses import JSONResponse

    client, people, ids = world
    sign_in(client, people["mia"])
    where, real = [], JSONResponse.render

    def render(self, content):
        try:
            asyncio.get_running_loop()
            where.append("the loop")
        except RuntimeError:
            where.append("a thread")
        return real(self, content)

    monkeypatch.setattr(JSONResponse, "render", render)
    for address in ("/api/v1/projects", f"/api/v1/workflows/{ids['Invoices']}/definition"):
        assert client.get(address).status_code == 200
    made = client.post("/api/v1/projects", json={"name": "Trips"}, headers=API)
    assert made.status_code == 201 and where == ["a thread"] * 3


def test_only_json_is_json(world):
    """NaN and 1e999 in an API body are no JSON: PostgreSQL refused to store them, as a 500."""
    client, people, ids = world
    sign_in(client, people["mia"])
    address = f"/api/v1/workflows/{ids['Invoices']}/draft"
    for odd in ("NaN", "-Infinity", "1e999", "[" * 100_000):
        answer = client.put(address, content='{"base_version": 1, "definition": {"nodes": [], "x": ' + odd + "}}",
                            headers={**API, "Content-Type": "application/json"})
        assert answer.status_code in (400, 422), odd
    ok = client.put(address, json={"base_version": 1, "definition": {"nodes": [], "edges": []}}, headers=API)
    assert ok.status_code == 200


def test_a_read_that_writes_waits_while_the_database_moves(world):
    from flowyard import maintenance

    client, people, ids = world
    sign_in(client, people["mia"])
    assert maintenance.try_begin("test")
    try:
        for address in (f"/workflows/{ids['Invoices']}/export", f"/api/v1/workflows/{ids['Invoices']}/export"):
            assert client.get(address).status_code == 503
        page = client.get(f"/projects/{ids['finance']}")
        assert page.status_code == 200 and "fy-pr-" not in page.text  # its key is made on the new database
    finally:
        maintenance.end()
    assert "fy-pr-" in client.get(f"/projects/{ids['finance']}").text
