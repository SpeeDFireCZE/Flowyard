# SPDX-License-Identifier: AGPL-3.0-or-later
"""Projects, their variables, members, keys and the trash when two things happen at once, or something is gone (audit of
24. 12. 2026)."""
from __future__ import annotations

import re
import threading

import pytest
from sqlalchemy import event, select

from flowyard import (api_keys, project_members, projects, trash, users_admin, variables, workflow_tags, workflows)
from flowyard.credentials import service as credentials
from flowyard.models import ApiKey, AuditEvent, Credential, Project, ProjectMember, ProjectVariable, User, Workflow
from flowyard.projects import Invalid, NotFound
from tests._world import API, set_role, sign_in

pytestmark = pytest.mark.database


def _variable(database, person, project_id, **values):
    given = {"name": "last_id", "type": "number", "production": "100", "uat": "", "uat_same": True,
             "comment": "the newest order read", **values}
    with database.session() as db:
        return variables.create(db, person, project_id, **given).id


def _send(client, address, **fields):
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/projects").text)[1]
    return client.post(address, data={"csrf_token": token, **fields}, follow_redirects=False)


def _stored(database, variable_id):
    with database.session() as db:
        one = db.get(ProjectVariable, variable_id)
        return None if one is None else (one.production, one.uat, one.uat_same, one.comment)


def _form(client, project_id, variable_id):
    page = client.get(f"/projects/{project_id}?variable={variable_id}").text
    return _form_of(page, f"/projects/{project_id}/variables/{variable_id}")


def _form_of(page, address):
    """The fields of a variable's form as the page draws them."""
    form = page[page.index(f'action="{address}"'):]
    form = form[:form.index("</form>")]
    found = dict(re.findall(r'<input type="hidden" name="(shown\w*)" value="([^"]*)"', form))
    found |= dict(re.findall(r'<textarea[^>]*name="(\w+)"[^>]*>\n?([^<]*)<', form))
    found["variable_name"] = re.search(r'name="variable_name"[^>]*value="([^"]*)"', form)[1]
    found["variable_type"] = re.search(r'<option value="(\w+)" selected', form)[1]
    if re.search(r'name="variable_uat_same"[^>]*checked', form):
        found["variable_uat_same"] = "1"
    return found


# --- variables ----------------------------------------------------------------------------------------------------------------

def _run_writes(database, ids, person, value, environment="production"):
    with database.session() as db:
        variables.write(db, db.get(Workflow, ids["Invoices"]), "last_id", value, "number", environment, author_id=person.id)


def test_who_mends_a_comment_puts_no_old_value_back(world):
    """The dialog sends every field: the runs' 250 became 100 again, and the workflow took the same orders once more."""
    client, people, ids = world
    database, mia = client.app.state.database, people["mia"]
    variable = _variable(database, mia, ids["finance"])
    address = f"/projects/{ids['finance']}/variables/{variable}"
    sign_in(client, mia)
    drawn = _form(client, ids["finance"], variable)
    _run_writes(database, ids, mia, 250)
    _run_writes(database, ids, mia, 7, "uat")
    assert _send(client, address, **{**drawn, "variable_comment": "of the shop"}).status_code == 303
    assert _stored(database, variable) == (250, 7, False, "of the shop")
    # both changed it: the person is told, and decides
    refused = _send(client, address, **{**drawn, "variable_production": "90"})
    assert refused.status_code == 422 and "it is now 250" in refused.text
    assert _stored(database, variable)[0] == 250
    again = _form_of(refused.text, address)
    assert again["variable_production"] == "90" and _send(client, address, **again).status_code == 303
    assert _stored(database, variable)[0] == 90
    # nothing changed: nothing written, nothing recorded
    with database.session() as db:
        before = db.scalar(select(AuditEvent.id).order_by(AuditEvent.id.desc()).limit(1))
    same = _send(client, address, **_form(client, ids["finance"], variable))
    assert same.headers["location"].endswith("saved=nothing_changed#variables")
    with database.session() as db:
        assert db.scalar(select(AuditEvent.id).order_by(AuditEvent.id.desc()).limit(1)) == before


@pytest.mark.parametrize(("field", "values"), [
    ("variable_production", {"variable_type": "json", "variable_production": '{"a": 1e999}'}),
    ("variable_production", {"variable_type": "json", "variable_production": "NaN"}),
    ("variable_production", {"variable_type": "json", "variable_production": "[" * 30_000 + "]" * 30_000}),
    ("variable_comment", {"variable_comment": "a\x00b"}),
])
def test_a_value_no_database_takes_is_refused_at_its_field(world, field, values):
    client, people, ids = world
    sign_in(client, people["mia"])
    answer = _send(client, f"/projects/{ids['finance']}/variables", **{
        "variable_name": "odd", "variable_type": "text", "variable_production": "x", "variable_uat_same": "1", **values})
    assert answer.status_code == 422 and f'id="field-{field}-new-error"' in answer.text


def _meanwhile(monkeypatch, module, name, then):
    """`then` once, right after the first call of `name`: another request, between the check and the write."""
    real = getattr(module, name)

    def called(*given, **more):
        found = real(*given, **more)
        monkeypatch.setattr(module, name, real)
        then()
        return found

    monkeypatch.setattr(module, name, called)


def test_one_name_taken_twice_at_once(world, monkeypatch):
    client, people, ids = world
    database, mia = client.app.state.database, people["mia"]
    _meanwhile(monkeypatch, variables, "_name_problems", lambda: _variable(database, mia, ids["finance"]))
    with database.session() as db, pytest.raises(Invalid) as refused:
        variables.create(db, mia, ids["finance"], name="last_id", type="text", production="x", uat="", uat_same=True, comment="")
    assert refused.value.problems[0].message == variables.NAME_TAKEN
    # two runs whose steps make the same variable: the second writes into the first one's
    other = {"name": "seen", "type": "number", "production": "1"}
    _meanwhile(monkeypatch, variables, "_name_problems", lambda: _variable(database, mia, ids["finance"], **other))
    with database.session() as db:
        assert variables.write(db, db.get(Workflow, ids["Invoices"]), "seen", 5, "number", "production", author_id=mia.id) == 5
    with database.session() as db:
        assert db.scalar(select(ProjectVariable.production).where(ProjectVariable.name == "seen")) == 5


def test_a_variable_that_goes_while_it_is_saved_is_not_found(world, monkeypatch):
    client, people, ids = world
    database, mia = client.app.state.database, people["mia"]
    variable = _variable(database, mia, ids["finance"])

    def gone():
        with database.session() as db:
            variables.delete(db, mia, variable)

    _meanwhile(monkeypatch, variables, "_changeable", gone)
    with database.session() as db, pytest.raises(NotFound):
        variables.update(db, mia, variable, comment="too late")


def test_variables_of_a_project_in_the_trash_stay_as_they_were(world):
    client, people, ids = world
    database, mia = client.app.state.database, people["mia"]
    variable = _variable(database, mia, ids["finance"])
    with database.session() as db:
        workflows.delete(db, mia, ids["Invoices"])
        projects.delete(db, mia, ids["finance"])
    sign_in(client, mia)
    address = f"/projects/{ids['finance']}/variables/{variable}"
    fields = {"variable_name": "last_id", "variable_type": "number", "variable_production": "1", "variable_uat_same": "1"}
    assert _send(client, address, **fields).status_code == _send(client, address + "/delete").status_code == 404
    assert _stored(database, variable)[0] == 100


def test_a_workflow_that_left_the_project_is_named_there_no_more(world):
    """Its new name too stood on the old project's page, for people who do not see it."""
    client, people, ids = world
    database, mia = client.app.state.database, people["mia"]
    with database.session() as db:
        variables.write(db, db.get(Workflow, ids["Invoices"]), "seen", "1", "text", "production", author_id=mia.id)
    sign_in(client, mia)
    assert "Invoices" in client.get(f"/projects/{ids['finance']}").text.split('data-variable="')[1]
    with database.session() as db:
        workflows.move(db, mia, ids["Invoices"], ids["mia"])
        workflows.update(db, mia, ids["Invoices"], name="Offer to buy Globex", description="", tags=[])
    assert "Globex" not in client.get(f"/projects/{ids['finance']}").text


def test_a_page_asks_once_for_everybody_s_role(world):
    client, people, ids = world
    database, mia = client.app.state.database, people["mia"]
    sign_in(client, mia)
    seen = []
    event.listen(database.engine, "before_cursor_execute", lambda *given: seen.append(given[2]))

    def asked():
        seen.clear()
        assert client.get(f"/projects/{ids['finance']}").status_code == 200
        return len(seen)

    for number in range(2):
        _variable(database, mia, ids["finance"], name=f"one_{number}")
    asked()  # the first look keeps what later ones find (the session's last use)
    few = asked()
    for number in range(10):
        _variable(database, mia, ids["finance"], name=f"more_{number}")
    assert asked() == few  # a query for each variable before


# --- who may, at the moment of the change ----------------------------------------------------------------------------------------

def test_an_owner_taken_out_takes_nobody_out(world, monkeypatch):
    client, people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "owner")
    with database.session() as db:
        rows = {row.user_id: row.id for row in db.scalars(select(ProjectMember).where(
            ProjectMember.project_id == ids["finance"], ProjectMember.user_id.is_not(None)))}
    real = project_members._lock_owners

    def while_he_waits(db, project_id, member_id):
        monkeypatch.setattr(project_members, "_lock_owners", real)
        with database.session() as other:
            project_members.remove(other, other.get(User, people["owner"].id), ids["finance"], rows[people["otto"].id])
        return real(db, project_id, member_id)

    monkeypatch.setattr(project_members, "_lock_owners", while_he_waits)
    with database.session() as db, pytest.raises(NotFound):
        project_members.remove(db, db.get(User, people["otto"].id), ids["finance"], rows[people["mia"].id])
    with database.session() as db:
        assert db.get(ProjectMember, rows[people["mia"].id]) is not None


def test_a_workflow_moved_into_a_deleted_account_s_project_keeps_it(world, monkeypatch):
    client, people, ids = world
    database = client.app.state.database
    if database.backend != "postgresql":
        pytest.skip("SQLite: one writer at a time")
    olivia = people["owner"]
    with database.session() as db:
        users_admin.delete(db, db.get(User, olivia.id), people["otto"].id)

    def moved_in():
        with database.session() as other:
            workflows.move(other, other.get(User, olivia.id), ids["Plan"], ids["otto"])

    with database.session() as db:
        real = projects._has_workflows
        monkeypatch.setattr(projects, "_has_workflows", lambda session, project_id: (
            real(session, project_id) if project_id != ids["otto"] else _once(monkeypatch, real, moved_in, session, project_id)))
        workflows.move(db, db.get(User, olivia.id), ids["List"], ids["owner"])
    with database.session() as db:
        assert db.get(Project, ids["otto"]).deleted_at is None
        workflows.get_visible(db, db.get(User, olivia.id), ids["Plan"])


def _once(monkeypatch, real, then, session, project_id):
    found = real(session, project_id)
    monkeypatch.setattr(projects, "_has_workflows", real)
    then()
    return found


def test_a_tag_that_goes_while_it_is_given_is_given(world, monkeypatch):
    client, people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    real, threads = workflow_tags._held, []

    def let_go():
        with database.session() as other:
            workflows.update(other, other.get(User, people["owner"].id), ids["Invoices"], name="Invoices", description="",
                             tags=["shared"])

    def while_given(db, which):
        found = real(db, which)
        if not threads:
            threads.append(threading.Thread(target=let_go))
            threads[0].start()
            threads[0].join(0.5)  # it waits for the tag this request holds
        return found

    monkeypatch.setattr(workflow_tags, "_held", while_given)
    answer = client.patch(f"/api/v1/workflows/{ids['Notes']}", json={"tags": ["money"]}, headers=API)
    threads[0].join(10)
    assert answer.status_code == 200 and answer.json()["tags"] == ["money"]
    assert client.get(f"/api/v1/workflows/{ids['Notes']}").json()["tags"] == ["money"]
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}").json()["tags"] == ["shared"]


# --- keys --------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["service", "personal"])
def test_saving_a_key_whose_project_is_gone_opens_nothing(world, kind):
    """Save rights with nothing changed gave the key every team project; it had read nothing."""
    client, people, ids = world
    database, owner, mia = client.app.state.database, people["owner"], people["mia"]
    with database.session() as db:
        gone = projects.create_team(db, owner, name="Partner", color=None, description="").id
        db.add(ProjectMember(project_id=gone, user_id=mia.id, role="viewer"))
    with database.session() as db:
        if kind == "service":
            key, token = api_keys.create_service(db, owner, name="K", scopes=["workflows:read"], project_ids=[gone])
        else:
            db.get(User, mia.id).api_keys_override = "allow"
            db.flush()
            key, token = api_keys.create_personal(db, mia, name="K", scopes=["workflows:read"], project_ids=[gone])
        key_id = key.id
    with database.session() as db:
        projects.delete(db, owner, gone)
    with database.session() as db:
        trash.purge(db, owner, "project", gone)

    def reads():
        answer = client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {token}"})
        return [one["name"] for one in answer.json()["items"]]

    assert reads() == []
    sign_in(client, owner if kind == "service" else mia)
    page = client.get(f"/settings?section=api&key_id={key_id}" if kind == "service" else f"/account?key_rights={key_id}").text
    assert "Nothing is left of its selection" in page
    address = f"/settings/api/keys/{key_id}/rights" if kind == "service" else f"/account/api-keys/{key_id}/rights"
    kept = _send(client, address, mode="selected", scopes=["workflows:read"])
    assert kept.headers["location"].endswith("saved=nothing_changed") and reads() == []
    with database.session() as db:
        assert db.get(ApiKey, key_id).limited


# --- the trash ------------------------------------------------------------------------------------------------------------------------

def test_a_deleted_account_s_project_has_a_name_in_the_trash(world):
    client, people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        users_admin.delete(db, db.get(User, people["owner"].id), people["admin"].id)
    with database.session() as db:
        assert [one.name for one in trash.list_trash(db, people["owner"])] == ["Personal (deleted user)"]


def test_a_vault_that_does_not_answer_is_asked_once_and_once_all_is_gone(world, monkeypatch):
    """Each further credential waited fifteen seconds with SQLite's write lock held: nobody else could save."""
    from flowyard.models import SecretStore
    from flowyard.net.client import RequestFailed
    from flowyard.secrets import base

    client, people, ids = world
    database, box, owner = client.app.state.database, client.app.state.secret_box, people["owner"]
    with database.session() as db:
        store = SecretStore(name="V", kind="vault", settings={"address": "https://vault.example"}, secret=None)
        db.add(store)
        db.flush()
        for number in range(3):
            made = credentials.create(db, people["mia"], box, project_id=ids["finance"], name=f"C{number}", type="bearer",
                                      production={"token": "x"}, production_hosts="a.example.com",
                                      for_whole_project=number > 0, workflow_id=None if number else ids["Invoices"])
            made.store_id = store.id
            made.refs = {"_mark": f"m{number}", "production": {"token": {"ref": f"m{number}#token", "own": True}}}
    with database.session() as db:
        workflows.delete(db, people["mia"], ids["Invoices"])
        projects.delete(db, people["mia"], ids["finance"])
    asked = []

    def deaf(*_given, **_more):
        held = database.engine.pool.checkedout()
        with database.session() as db:
            asked.append((held, db.get(Project, ids["finance"])))
        raise RequestFailed("timeout", seconds=15)

    monkeypatch.setattr(base.http, "send", deaf)
    monkeypatch.setattr(base, "_silent", {})
    with database.session() as db:
        trash.purge(db, owner, "project", ids["finance"], box=box)
    assert asked == [(0, None)]  # one question, nothing of the database held, the project gone by then
    with database.session() as db:
        assert db.scalars(select(Credential)).all() == []
        left = db.scalars(select(AuditEvent).where(AuditEvent.action == "credential.left_in_vault")).all()
        assert len(left) == 3


def test_one_thing_that_cannot_go_keeps_nothing_else_in_the_trash(world, monkeypatch):
    """The hourly task emptied the trash in one transaction: one error undid all of it, every hour."""
    from datetime import timedelta

    from flowyard.models import utcnow

    client, people, ids = world
    database, mia = client.app.state.database, people["mia"]
    with database.session() as db:
        for name in ("Invoices", "Notes"):
            workflows.delete(db, mia, ids[name])
    with database.session() as db:
        for name in ("Invoices", "Notes"):
            db.get(Workflow, ids[name]).deleted_at = utcnow() - timedelta(days=99)
    real = trash._purge_workflow

    def breaks(db, actor, workflow, *given, **more):
        if workflow.id == ids["Invoices"]:
            raise RuntimeError("a database's own error")
        return real(db, actor, workflow, *given, **more)

    monkeypatch.setattr(trash, "_purge_workflow", breaks)
    gone, failed = trash.empty(database, None, client.app.state.secret_box)
    assert (gone, failed) == (1, ["trash"])
    with database.session() as db:
        assert db.get(Workflow, ids["Notes"]) is None and db.get(Workflow, ids["Invoices"]) is not None


def test_what_a_key_reads_is_what_its_page_says(world):
    """"Workflows" read the data and files of every run; "Runs" read nothing."""
    client, people, ids = world
    database, owner = client.app.state.database, people["owner"]

    def key(*scopes):
        with database.session() as db:
            return {"Authorization": f"Bearer {api_keys.create_service(db, owner, name=' '.join(scopes), scopes=list(scopes))[1]}"}

    runs, flows = key("executions:read"), key("workflows:read")
    address = f"/api/v1/workflows/{ids['Invoices']}/runs"
    assert client.get(address, headers=runs).status_code == 200
    assert (client.get(address, headers=flows).status_code, client.get(address, headers=flows).json()) == \
        (403, {"error": "forbidden", "missing_scope": "executions:read"})
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}", headers=flows).status_code == 200
    assert client.get("/api/v1/workflows", headers=runs).status_code == 403
    assert "once runs exist" not in client.get("/settings?section=api").text
