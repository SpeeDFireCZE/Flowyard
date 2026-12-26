# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log → Audit log (plan 84; the owner, 26. 12. 2026): every event has words, who and what it is about are named as
they are called now, the filters, the pages and the download, for the admins alone."""
from __future__ import annotations

import ast
import html
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import insert, select

from flowyard import audit, audit_log, audit_words, instance_settings, projects, workflows
from flowyard.credentials import service as credentials
from flowyard.models import AuditEvent, Project, User, Workflow, utcnow
from flowyard.roles import Forbidden
from flowyard.runs import records
from tests._world import build, sign_in
from tests.test_forms import page_of, rows_of

PAGE = "/settings?section=log&log_kind=audit"


@pytest.fixture
def world(client):
    """The usual people and projects, and an empty audit log."""
    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        db.query(AuditEvent).delete()
    sign_in(client, people["owner"])
    return client, people, ids


def happened(client, action, *, at=None, **more):
    with client.app.state.database.session() as db:
        audit.record(db, action, **more)
        db.flush()
        if at is not None:
            db.scalar(select(AuditEvent).order_by(AuditEvent.id.desc())).at = at


def lines(client, query=""):
    """What the page shows, a row as the texts of its cells."""
    return rows_of(page_of(client, PAGE + query), "log-row")


# --- words ------------------------------------------------------------------------------------------------------------

def recorded():
    """Every action the code records, as it is written: a text, or a pattern of one put together."""
    for path in [*Path("flowyard").rglob("*.py"), Path("manage.py")]:
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(call, ast.Call) and ast.unparse(call.func) == "audit.record" and len(call.args) > 1:
                pieces = {id(part) for one in ast.walk(call.args[1]) if isinstance(one, ast.JoinedStr) for part in one.values}
                for one in ast.walk(call.args[1]):
                    if isinstance(one, ast.JoinedStr):
                        yield path, "".join(re.escape(part.value) if isinstance(part, ast.Constant) else ".+" for part in one.values)
                    elif isinstance(one, ast.Constant) and "." in str(one.value) and id(one) not in pieces:
                        yield path, re.escape(one.value)


def test_every_event_the_code_records_has_words():
    found = list(recorded())
    assert len(found) > 100
    assert {(str(path), action) for path, action in found if not any(re.fullmatch(action, one) for one in audit_words.WORDS)} == set()
    assert set(audit_words.OF_AREA) == set(audit_words.AREAS)


# --- a row ------------------------------------------------------------------------------------------------------------

def test_a_row_says_who_what_and_about_what(world):
    client, people, ids = world
    happened(client, "workflow.saved_to_production", actor=people["mia"], target_type="workflow", target_id=ids["Invoices"],
             details={"version": 5, "title": "Black <Friday>"}, ip="192.0.2.7")
    [row] = lines(client)
    assert row[1:] == ["Mia", "Saved to production", "Workflow Invoices", "version: 5 · name of the version: Black <Friday>",
                       "192.0.2.7"]
    page = client.get(PAGE).text
    assert f'href="/workflows/{ids["Invoices"]}">Invoices' in page and f'title="{people["mia"].email}"' in page
    assert "Black &lt;Friday&gt;" in page and "Time (UTC)" in page and "1 event" in page


def test_names_are_those_of_now_and_what_is_gone_is_named_as_it_was(world):
    client, people, ids = world
    happened(client, "workflow.renamed", actor=people["otto"], target_type="workflow", target_id=ids["Invoices"],
             details={"from": "Bills", "to": "Invoices"})
    happened(client, "workflow.trashed", actor=people["otto"], target_type="workflow", target_id=9999, details={"name": "Old one"})
    happened(client, "project.created", target_type="project", target_id=ids["mia"], details={"kind": "personal", "owner_id": 3})
    happened(client, "credential.updated", actor=people["otto"], target_type="credential", target_id=777, details={"changed": ["user"]})
    with client.app.state.database.session() as db:
        db.delete(db.get(User, people["otto"].id))
    assert [row[1:5] for row in lines(client)] == [
        [people["otto"].email, "Credential changed", "Credential #777", "changed: user"],
        ["Flowyard itself", "Project created", "Project Personal: Mia", "kind: personal"],
        [people["otto"].email, "Workflow moved to the trash", "Workflow Old one", "—"],
        [people["otto"].email, "Workflow renamed", "Workflow Invoices", "Bills → Invoices"]]


@pytest.mark.parametrize(("email", "said"), [
    (None, "Flowyard itself"), ("link", "Somebody with the link"), ("trash", "The trash"), ("manage.py", "manage.py"),
    ("who@example.com", "who@example.com")])
def test_who_acts_without_an_account_is_said(world, email, said):
    client, _people, _ids = world
    happened(client, "user.login_failed", actor_email=email, details={"reason": "unknown"})
    assert lines(client)[0][1:4] == [said, "Sign-in failed", "—"]


@pytest.mark.parametrize(("details", "said"), [
    ({"from": "viewer", "to": "editor", "sessions_ended": 0}, ["viewer → editor", "sign-ins ended: 0"]),
    ({"changed": ["enabled"], "from": {"enabled": False}, "to": {"enabled": True}}, ["on: no → yes"]),
    ({"changes": {"log.max_mb": {"from": 10, "to": 20}, "x": {"to": "defaults"}}}, ["log.max_mb: 10 → 20", "x: — → defaults"]),
    ({"changed": ["name", "color"]}, ["changed: name, color"]),
    ({"added": [{"id": 1, "name": "Ops"}, {"id": 2, "name": "Dev"}], "removed": [], "why": None}, ["added: Ops, Dev"]),
    ({"user": 3, "group": None, "with": "Lena", "role": "user"}, ["with: Lena", "role: user"]), ({"user": "elastic"}, ["user: elastic"]),
    ({"member_id": 3, "principal_id": 4, "kind": "user", "name": "Lena", "role": "editor"}, ["kind: user", "role: editor"]),
    ({"changes": ["odd"], "from": None, "to": "cs"}, ["— → cs"]), ({"x": {"a": 1}}, ['x: {"a": 1}']), ({}, []), (None, []),
    ({"hosts": ["a" * 400]}, ["hosts: " + "a" * 293 + "…"])])
def test_details_read_as_what_changed(details, said):
    assert audit_log.details_of(details) == said


def test_an_event_of_another_version_is_shown_by_its_code(world):
    client, people, _ids = world
    with client.app.state.database.session() as db:
        db.execute(insert(AuditEvent).values(at=utcnow(), action="moon.landed", actor_id=people["mia"].id, target_type="rocket",
                                             target_id="eagle", details={}))
    assert lines(client)[0][1:4] == ["Mia", "moon.landed", "rocket eagle"]


# --- the filters, the pages, the download -----------------------------------------------------------------------------

def test_the_filters_by_who_what_where_and_when(world):
    client, people, _ids = world
    day = datetime(2026, 12, 24, 12, tzinfo=UTC)
    happened(client, "user.login", actor=people["mia"], ip="10.0.0.5", at=day)
    happened(client, "workflow.created", actor=people["otto"], ip="10.0.1.5", at=day + timedelta(days=1))
    happened(client, "user.login_failed", actor_email=people["mia"].email, ip="192.0.2.1", at=day + timedelta(days=2))

    def found(query):
        return [row[2] for row in lines(client, query)]

    assert found("") == ["Sign-in failed", "Workflow created", "Signed in"]
    assert found("&log_who=MIA") == ["Signed in"] and found("&log_who=otto") == ["Workflow created"]
    assert found("&log_who=" + people["mia"].email.upper()) == ["Sign-in failed", "Signed in"]  # typed, or an account's
    assert found("&log_area=sign_in") == ["Sign-in failed", "Signed in"] and found("&log_area=nonsense") == found("")
    assert found("&log_ip=10.0.") == ["Workflow created", "Signed in"] and found("&log_ip=%25") == []
    assert found("&log_since=2026-12-25") == ["Sign-in failed", "Workflow created"]
    assert found("&log_until=2026-12-25&log_since=2026-12-25") == ["Workflow created"]
    assert found("&log_since=yesterday&log_until=2026-13-40") == found("")
    assert "Nothing matches the filter." in client.get(PAGE + "&log_who=nobody").text


def test_a_day_is_one_of_the_instance_s_time_zone(world):
    client, people, _ids = world
    with client.app.state.database.session() as db:
        instance_settings.set(db, instance_settings.TIME_ZONE_KEY, "Europe/Prague")
    happened(client, "user.login", actor=people["mia"], at=datetime(2026, 12, 24, 23, 30, tzinfo=UTC))  # 0:30 of the 25th
    assert lines(client, "&log_until=2026-12-24") == []
    [row] = lines(client, "&log_since=2026-12-25")
    assert row[0].startswith("12/25/2026, 12:30:00 AM") and "Time (Europe/Prague)" in client.get(PAGE).text


def test_the_pages_keep_the_filter(world):
    client, people, _ids = world
    for _ in range(30):
        happened(client, "user.logout", actor=people["mia"])
    page = html.unescape(client.get(PAGE + "&log_who=mia&log_page=99").text)
    assert "Page 2 of 2" in page and "log_who=mia#audit-log" in page and len(lines(client, "&log_page=2")) == 5
    assert "30 events" in page


def test_the_download_has_every_event_whole(world):
    client, people, ids = world
    for _ in range(30):
        happened(client, "user.logout", actor=people["mia"], ip="10.0.0.5")
    happened(client, "project.member_added", actor=people["owner"], target_type="project", target_id=ids["finance"],
             details={"member_id": 3, "name": "Two\nlines", "role": "editor"})
    answer = client.get("/settings/log/audit/download?log_area=projects")
    assert answer.headers["content-disposition"] == 'attachment; filename="audit-log.txt"'
    head, one = answer.text.splitlines()
    assert head.split("\t") == ["time (UTC)", "who", "email", "event", "about", "id", "name", "client", "details", "who id", "number"]
    assert one.split("\t")[3:-2] == ["project.member_added", "project", str(ids["finance"]), "Finance", "",
                                     '{"member_id": 3, "name": "Two\\nlines", "role": "editor"}']
    with client.app.state.database.session() as db:
        assert db.get(AuditEvent, int(one.split("\t")[-1])).action == "project.member_added"
    assert one.split("\t")[-2] == str(people["owner"].id)
    assert len(client.get("/settings/log/audit/download").text.splitlines()) == 32


# --- who may ----------------------------------------------------------------------------------------------------------

def test_only_an_admin_of_the_instance_reads_it(world):
    client, people, _ids = world
    sign_in(client, people["mia"])
    assert client.get(PAGE).status_code == 403 and client.get("/settings/log/audit/download").status_code == 403
    with client.app.state.database.session() as db, pytest.raises(Forbidden):
        audit_log.page(db, db.get(User, people["mia"].id), audit_log.Filters(), UTC)


def test_what_happens_in_flowyard_is_there(world):
    """The page over events the application wrote itself."""
    client, people, ids = world
    with client.app.state.database.session() as db:
        workflows.create(db, db.get(User, people["mia"].id), name="New one", project_id=ids["finance"])
    [row] = lines(client)
    assert row[1:4] == ["Mia", "Workflow created", "Workflow New one"]
    assert f"{utcnow():%Y}" in row[0]


# --- odd questions (found as it was simplified) -----------------------------------------------------------------------

@pytest.mark.parametrize("query", ["log_until=9999-12-31", "log_since=0001-01-01", "log_who=%00", "log_ip=%00", "log_who=%CC%81",
                                   "log_since=2026-12-24T10:00", "log_page=99999999999999999999"])
def test_a_filter_nobody_would_type_answers_all_the_same(world, query):
    """The ends of the calendar are no days of every time zone, and PostgreSQL takes no NUL."""
    client, people, _ids = world
    with client.app.state.database.session() as db:
        instance_settings.set(db, instance_settings.TIME_ZONE_KEY, "Europe/Prague")
    happened(client, "user.login", actor=people["mia"])
    assert client.get(f"{PAGE}&{query}").status_code == 200 and client.get(f"/settings/log/audit/download?{query}").status_code == 200


def test_a_mark_alone_is_nobody_s_name(world):
    client, people, _ids = world
    happened(client, "user.login", actor=people["mia"])
    assert lines(client, "&log_who=%CC%81") == []  # an accent without its letter was in every name


def test_the_download_leaves_the_details_as_they_are(world):
    client, people, ids = world
    happened(client, "workflow.renamed", actor=people["mia"], target_type="workflow", target_id=ids["Invoices"],
             details={"from": "Two  spaces\tand lines", "to": "x"})
    [_head, one] = client.get("/settings/log/audit/download").text.split("\n")[:-1]
    assert json.loads(one.split("\t")[-3]) == {"from": "Two  spaces\tand lines", "to": "x"}


# --- the review of 26. 12. --------------------------------------------------------------------------------------------

def test_what_else_changed_is_said_beside_the_values(world):
    """A new bind password saved together with another field: the page showed the field alone."""
    client, people, _ids = world
    happened(client, "auth.settings_changed", actor=people["owner"], target_type="settings", target_id="ldap", details={
        "changed": ["name_attribute", "bind password"], "from": {"name_attribute": "cn"}, "to": {"name_attribute": "displayName"}})
    assert lines(client)[0][4] == "name_attribute: cn → displayName · changed: bind password"


def test_where_an_email_went_is_no_change(world):
    client, people, _ids = world
    happened(client, "settings.email_tested", actor=people["owner"], details={"to": "ops@example.com"})
    assert lines(client)[0][4] == "to: ops@example.com"


def test_projects_and_workflows_stand_in_the_details_by_their_names(world):
    client, people, ids = world
    happened(client, "workflow.moved", actor=people["mia"], target_type="workflow", target_id=ids["Invoices"],
             details={"from": ids["mia"], "to": ids["finance"]})
    happened(client, "credential.created", actor=people["mia"], target_type="credential", target_id=99,
             details={"name": "Bank", "type": "bearer", "project": 7777, "workflow": ids["Invoices"]})
    assert [row[3:5] for row in lines(client)] == [["Credential Bank", "type: bearer · project: #7777 · workflow: Invoices"],
                                                  ["Workflow Invoices", "Personal: Mia → Finance"]]
    [_head, _one, moved] = client.get("/settings/log/audit/download").text.splitlines()
    assert json.loads(moved.split("\t")[-3]) == {"from": ids["mia"], "to": ids["finance"]}  # the download has it as it was


def test_what_is_in_the_trash_has_no_link(world):
    client, people, ids = world
    app = client.app.state
    with app.database.session() as db:
        mia = db.get(User, people["mia"].id)
        project = projects.create_team(db, mia, name="Old", color="#7db2ff", description="")
        credential = credentials.create(db, mia, app.secret_box, project_id=project.id, name="Bank", type="bearer",
                                        production={"token": "t"}, production_hosts="api.example.com").id
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat", trigger_type="manualTrigger",
                             start_node_id="m", definition=workflows.EMPTY_DEFINITION, version_number=None, triggered_by=mia.id).id
        project_id = project.id
        db.query(AuditEvent).delete()
    for kind, number in (("workflow", ids["Invoices"]), ("execution", run), ("project", project_id), ("credential", credential)):
        happened(client, "workflow.renamed", target_type=kind, target_id=number)

    def links():
        return re.findall(r'<a href="([^"]+)">(?:Bank|Old|Invoices|#\d+)</a>', client.get(PAGE).text)

    assert links() == [f"/credentials/{credential}", f"/projects/{project_id}", f"/workflows/{ids['Invoices']}/runs/{run}",
                       f"/workflows/{ids['Invoices']}"]
    with app.database.session() as db:
        db.get(Workflow, ids["Invoices"]).deleted_at = db.get(Project, project_id).deleted_at = utcnow()
    assert links() == []


def test_a_password_in_an_address_never_shows(world):
    """An address with a user and a password in it, as httpx takes one, stood readable in the details, in the download and in
    what is sent on."""
    client, people, _ids = world
    happened(client, "backups.place_changed", actor=people["owner"], details={"address": "https://u:hunter22@dav.example/files", "deep": [
        {"at": "ftp://:hunter22@x"}]})
    with client.app.state.database.session() as db:
        kept = db.scalar(select(AuditEvent)).details
        assert kept == {"address": "https://u:***@dav.example/files", "deep": [{"at": "ftp://:***@x"}]}
        db.execute(insert(AuditEvent).values(at=utcnow(), action="log.shipping_changed", details={  # of an older Flowyard
            "url": f"https://u:hunter22@logs.example/{client.app.state.settings.secret_key}"}))
    page, text = client.get(PAGE).text, client.get("/settings/log/audit/download").text
    assert "hunter22" not in page + text and client.app.state.settings.secret_key not in page + text and "logs.example" in page


def test_half_a_character_in_an_event_breaks_neither_the_page_nor_what_is_sent_on(world):
    """A database keeps it as an escape; no page, file or call can write it: the page was a 500, the download broke off, and
    nothing after it was sent on."""
    from tests._logs import Target, feed

    client, people, _ids = world
    happened(client, "user.login", actor=people["mia"], details={"via": "new \ud83d", "among": ["\ud83d"]})
    with client.app.state.database.session() as db:
        assert db.scalar(select(AuditEvent)).details == {"via": "new �", "among": ["�"]}
    target = Target()
    made = feed(client, "audit", target, kind="json")
    made.start()
    with client.app.state.database.session() as db:  # as an older Flowyard wrote it
        db.execute(insert(AuditEvent).values(at=utcnow(), action="user.login", details={"via": "old \ud83d"}))
    made.look()
    assert json.loads(target.documents()[-1]["details"]) == {"via": "old �"}
    assert "old �" in client.get(PAGE).text and "old �" in client.get("/settings/log/audit/download").text
