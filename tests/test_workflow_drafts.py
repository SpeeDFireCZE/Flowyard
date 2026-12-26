# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner, 7. 12.: a workflow being worked on may be left without saving it to UAT or production; the editor
keeps what was changed as a draft of its own, one for each person, and brings it back when the workflow is opened
again. A save to UAT or production, or Discard, ends the draft."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from flowyard import instance_settings, workflow_drafts
from flowyard.db import added
from flowyard.projects import Invalid
from flowyard.roles import Forbidden
from tests._engine import definition, edge, node
from tests._world import API, sign_in
from tests.test_saving import TRIGGER, flow, hook
from tests.test_workflow_roles import build_roles_world, grant, world  # noqa: F401 - the fixture


def test_a_draft_is_kept_for_its_maker_only_and_a_save_ends_it(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        assert workflow_drafts.get(db, people["mia"], ids["Invoices"]) is None
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=flow(hook("orders")))
        db.commit()
        kept = workflow_drafts.get(db, people["mia"], ids["Invoices"])
        assert kept.base_version == 1 and kept.definition["nodes"][0]["params"]["path"] == "orders"
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=flow(TRIGGER))  # again
        db.commit()
        assert workflow_drafts.get(db, people["mia"], ids["Invoices"]).definition["nodes"][0]["id"] == "t"
        assert workflow_drafts.get(db, people["owner"], ids["Invoices"]) is None  # never another's
    with database.session() as db:
        from flowyard import workflow_versions

        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=flow(TRIGGER))
        db.commit()
        assert workflow_drafts.get(db, people["mia"], ids["Invoices"]) is None


def test_who_may_not_edit_keeps_no_draft_nor_does_what_is_no_flow(database, world):  # noqa: F811
    people, ids = world
    with database.session() as db:
        viewer = people["otto"]
        grant(database, ids["Invoices"], "viewer", user=viewer)
        with pytest.raises(Forbidden):
            workflow_drafts.put(db, viewer, ids["Invoices"], base_version=1, definition=flow(TRIGGER))
        with pytest.raises(Invalid):
            workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=["no", "flow"])


def test_the_api_of_a_draft(client):
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    path = f"/api/v1/workflows/{ids['Invoices']}/draft"
    assert client.get(path).json() == {"draft": None}
    put = client.put(path, json={"base_version": 1, "definition": flow(hook("orders"))}, headers=API)
    assert put.status_code == 200
    found = client.get(path).json()["draft"]
    assert found["base_version"] == 1 and found["definition"]["nodes"][0]["id"] == "w" and found["updated_at"]
    assert client.delete(path, headers=API).status_code == 204
    assert client.get(path).json() == {"draft": None}


def test_a_draft_is_nobody_else_s_through_the_api(client):
    """The rights of the three routes of a draft (tests/test_rights_matrix.py leaves them here): who does not see the
    workflow is answered 404 by every one; who sees it but may not edit keeps none (403); an editor never sees another
    person's draft, and Discard drops only their own."""
    database = client.app.state.database
    people, ids = build_roles_world(database)
    path = f"/api/v1/workflows/{ids['Invoices']}/draft"
    sign_in(client, people["mia"])
    assert client.put(path, json={"base_version": 1, "definition": flow(hook("orders"))}, headers=API).status_code == 200
    sign_in(client, people["otto"])  # Invoices is not his
    assert client.get(path).status_code == 404
    assert client.put(path, json={"base_version": 1, "definition": flow(TRIGGER)}, headers=API).status_code == 404
    assert client.delete(path, headers=API).status_code == 404
    grant(database, ids["Invoices"], "viewer", user=people["otto"])
    assert client.get(path).json() == {"draft": None}
    assert client.put(path, json={"base_version": 1, "definition": flow(TRIGGER)}, headers=API).status_code == 403
    sign_in(client, people["admin"])  # may edit every workflow
    assert client.get(path).json() == {"draft": None}  # mia's stays hers
    assert client.delete(path, headers=API).status_code == 204
    sign_in(client, people["mia"])
    assert client.get(path).json()["draft"]["definition"]["nodes"][0]["id"] == "w"


@pytest.mark.parametrize("base", [0, 2 ** 31, 9999999999])
def test_a_draft_s_version_is_a_version_number(client, base):
    """Review of 7. 12.: a base version past PostgreSQL's integer was a server error: refused as any wrong field."""
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    answer = client.put(f"/api/v1/workflows/{ids['Invoices']}/draft",
                        json={"base_version": base, "definition": flow(TRIGGER)}, headers=API)
    assert answer.status_code == 422


def test_two_keeps_at_once_end_with_one_draft(database, world, monkeypatch):  # noqa: F811
    """Security review of 7. 12.: two PUTs of one person at once both found no draft and the second insert was a
    server error (the unique key). The one that comes second replaces what the first made."""
    people, ids = world
    others = []

    def first(db, row):  # the other request, between this one's look and its insert
        if not others:
            others.append(True)
            with database.session() as other:
                workflow_drafts.put(other, people["mia"], ids["Invoices"], base_version=1, definition=flow(TRIGGER))
        return added(db, row)

    if database.backend == "sqlite":  # one writer at a time there: the first is over before the second begins
        with database.session() as db:
            workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=flow(TRIGGER))
    else:
        monkeypatch.setattr(workflow_drafts, "added", first)
    with database.session() as db:
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=flow(hook("orders")))
    with database.session() as db:
        assert workflow_drafts.get(db, people["mia"], ids["Invoices"]).definition["nodes"][0]["id"] == "w"


# --- the workflow open twice (audit of 24. 12. 2026, area A12) ----------------------------------------------------------

def _page(name, revision, knows=None):
    return {"name": name, "revision": revision, "knows": knows}


@pytest.fixture
def drafts(client):
    """What an open page of the editor asks: keep(content's path, page), what is kept, and drop(page)."""
    people, ids = build_roles_world(client.app.state.database)
    sign_in(client, people["mia"])
    address = f"/api/v1/workflows/{ids['Invoices']}/draft"

    class Drafts:
        workflow = ids["Invoices"]

        def keep(self, path, page):
            body = {"base_version": 1, "definition": flow(hook(path)), "page": page}
            return client.put(address, json=body, headers=API)

        def kept(self):
            found = client.get(address).json()["draft"]
            return found and (found["definition"]["nodes"][0]["params"]["path"], found["revision"])

        def drop(self, page):
            return client.delete(address, params={"page": page["name"], **{key: page[key] for key in ("revision", "knows")
                                                                            if page[key] is not None}}, headers=API)
    return Drafts()


def test_a_page_never_writes_over_what_another_one_kept(drafts):
    """The last one that sent kept its work, the other's went without a word."""
    assert drafts.keep("desk", _page("desk", 1)).json() == {"kept": True, "revision": "desk:1"}
    refused = drafts.keep("phone", _page("phone", 1))  # opened before the desk kept anything
    assert (refused.status_code, refused.json()) == (409, {"error": "changed_elsewhere", "revision": "desk:1"})
    assert drafts.kept() == ("desk", "desk:1")
    assert drafts.keep("phone", _page("phone", 2, knows="desk:1")).status_code == 200  # opened, or chosen, after it
    assert drafts.keep("desk", _page("desk", 2, knows="desk:1")).status_code == 409 and drafts.kept() == ("phone", "phone:2")
    assert drafts.drop(_page("desk", 3, knows="desk:1")).status_code == 204 and drafts.kept() == ("phone", "phone:2")
    assert drafts.drop(_page("phone", 3, knows="phone:2")).status_code == 204 and drafts.kept() is None


def test_the_numbers_of_two_pages_may_meet(client, drafts):
    """Each page counts for itself: a phone left open with its third change wrote over the third change made at the desk
    after a save there, and neither said a word."""
    drafts.keep("phone", _page("phone", 3))
    body = {"target": "uat", "base_version": 1, "definition": flow(TRIGGER), "page": _page("desk", 1, knows="phone:3")}
    assert client.post(f"/api/v1/workflows/{drafts.workflow}/save", json=body, headers=API).status_code == 200
    assert drafts.kept() is None and drafts.keep("desk", _page("desk again", 3)).status_code == 200
    assert drafts.keep("phone", _page("phone", 4, knows="phone:3")).status_code == 409
    assert drafts.kept() == ("desk", "desk again:3")


def test_the_editor_of_1_2_2_names_no_page(drafts):
    """Open in a tab over an update, it goes on as it did, and no page of now takes its work for its own."""
    assert drafts.keep("old", None).json() == {"kept": True} and drafts.kept() == ("old", ":0")
    assert drafts.keep("desk", _page("desk", 1, knows=":0")).status_code == 200
    assert drafts.keep("older", None).status_code == 200 and drafts.kept() == ("older", ":2")
    assert drafts.keep("desk", _page("desk", 2, knows="desk:1")).status_code == 409


def test_the_number_of_a_page_leaves_room_for_the_next(drafts):
    assert drafts.keep("a", _page("desk", 2 ** 31 - 1)).status_code == 422
    assert [drafts.keep(path, page).status_code for path, page in (("a", _page("desk", 2 ** 30)), ("b", None))] == [200, 200]


def test_a_save_that_knows_of_no_draft_ends_none(client, drafts):
    """The editor could not read yesterday's draft yet, said so, and its save deleted it."""
    drafts.keep("yesterday", _page("phone", 5))
    body = {"target": "uat", "base_version": 1, "definition": flow(TRIGGER), "page": _page("desk", 0)}
    assert client.post(f"/api/v1/workflows/{drafts.workflow}/save", json=body, headers=API).status_code == 200
    assert drafts.kept() == ("yesterday", "phone:5")


def test_a_save_of_what_a_program_wrote_and_nobody_changed_makes_no_version(client, drafts):
    """It wrote 30.0, which a browser reads as 30, and left out parameters there were none of: a version without a name,
    whose author was whoever pressed Save, and a run has its author's rights."""
    from flowyard.models import WorkflowVersion

    calls = {**node("h", "httpRequest", "Call"), "params": {"timeout_seconds": 30.0, "url": "https://example.com"}}
    bare = {key: value for key, value in node("n", "noOp", "End").items() if key != "params"}
    written = definition([TRIGGER, calls, bare], [edge("t", "h"), edge("h", "n")])
    with client.app.state.database.session() as db:
        first = db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == drafts.workflow))
        db.add(WorkflowVersion(workflow_id=drafts.workflow, number=2, definition=written, saved_by=first.saved_by))
    read = json.loads(json.dumps(written).replace("30.0", "30"))
    read["nodes"][2]["params"] = {}
    answer = client.post(f"/api/v1/workflows/{drafts.workflow}/save", headers=API,
                         json={"target": "uat", "base_version": 2, "definition": read})
    assert answer.status_code == 200 and answer.json()["version"] == 2


def test_what_comes_late_from_the_same_page_goes_nowhere(drafts):
    """The page closes with a change on its way and sends the newest: they may come in either order."""
    assert drafts.keep("newest", _page("desk", 3)).status_code == 200
    assert drafts.keep("older", _page("desk", 2)).status_code == 409 and drafts.kept() == ("newest", "desk:3")


def test_a_draft_that_is_gone_is_made_again(drafts):
    """Another page saved or dropped it: this one's changes are kept nowhere else (and an UPDATE of a row deleted
    meanwhile was a server error)."""
    drafts.keep("first", _page("desk", 1))
    assert drafts.drop(_page("desk", 2, knows="desk:1")).status_code == 204
    assert drafts.keep("again", _page("phone", 2, knows="desk:1")).status_code == 200 and drafts.kept() == ("again", "phone:2")


def test_a_save_ends_the_draft_of_its_page_only(client, drafts):
    drafts.keep("phone", _page("phone", 1))
    body = {"target": "uat", "base_version": 1, "definition": flow(TRIGGER)}
    saved = client.post(f"/api/v1/workflows/{drafts.workflow}/save", json={**body, "page": _page("desk", 1)}, headers=API)
    assert saved.status_code == 200 and drafts.kept() == ("phone", "phone:1")
    body["base_version"] = saved.json()["version"]
    assert client.post(f"/api/v1/workflows/{drafts.workflow}/save", json={**body, "page": _page("phone", 2, knows="phone:1")},
                       headers=API).status_code == 200
    assert drafts.kept() is None


def test_the_version_a_draft_stands_on_is_kept(database, world):  # noqa: F811
    """The upkeep deleted it: the work could be neither merged nor saved."""
    from flowyard import workflow_versions
    from flowyard.models import WorkflowVersion
    from flowyard.runs import upkeep

    people, ids = world
    with database.session() as db:
        instance_settings.set(db, "runs.versions_kept", "2")
        for number in range(1, 6):
            workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=number,
                                   definition=flow(hook(f"orders-{number}")))
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=2, definition=flow(TRIGGER))
    upkeep.delete_old_versions(database)
    with database.session() as db:
        assert set(db.scalars(select(WorkflowVersion.number).where(WorkflowVersion.workflow_id == ids["Invoices"]))) == {2, 5, 6}


def test_a_save_says_which_environments_are_on(client, drafts):
    """Production turned off in an incident stays off, and the editor said it was on."""
    save, switch = f"/api/v1/workflows/{drafts.workflow}/save", f"/api/v1/workflows/{drafts.workflow}/switches"
    body = {"target": "production", "base_version": 1, "definition": flow(TRIGGER)}
    saved = client.post(save, json=body, headers=API).json()
    assert (saved["uat_on"], saved["production_on"]) == (False, True)
    assert client.patch(switch, json={"production": False}, headers=API).status_code == 200
    body.update(base_version=saved["version"], definition=flow(hook("orders")))
    saved = client.post(save, json=body, headers=API).json()
    assert (saved["version"], saved["production_on"]) == (3, False)


def test_an_expression_that_names_nobody_is_said():
    """A step renamed or removed: the call went to another address, and the run was a success."""
    from flowyard import definitions, step_names

    cases = json.loads((Path(__file__).resolve().parents[1] / "frontend/src/stepNames.cases.json").read_text(encoding="utf-8"))
    for text, code, names, _after in cases["cases"]:
        assert list(step_names.named(text, code=code)) == names, text
    reads = {"fields": [{"name": "id", "value": '{{ steps["Order"][0].id }}'}, {"name": "steps", "value": "steps.Order"}]}
    script = {"code": 'return [{n: steps["Start"].length, m: steps["Gone"]}];'}
    nodes = [node("m", "manualTrigger", "Start"), node("a", "set", "Address", reads), node("c", "code", "Code", script)]
    for full in (True, False):
        errors, warnings = definitions.check(definition(nodes, [edge("m", "a"), edge("a", "c")]), full=full)
        assert errors == [] and [(one.node_id, one.field, one.message, one.values) for one in warnings] == [
            ("a", "fields", definitions.NO_SUCH_NAME, {"name": "Order"}), ("c", "code", definitions.NO_SUCH_NAME, {"name": "Gone"})]


def test_a_structure_keeps_the_outputs_its_connections_leave():
    """The file of a Switch of five cases, put in again, had a connection nobody saw and no save took."""
    from flowyard import definitions, workflow_files

    cases = [{"id": str(number), "operator": "contains", "value": f"secret {number}"} for number in (1, 2, 7)]
    nodes = [node("m", "manualTrigger", "Start"), node("s", "switch", "By country", {"value": "x", "cases": cases, "other": False}),
             node("n", "noOp", "End")]
    whole = definition(nodes, [edge("m", "s"), edge("s", "n", "7")])
    kept = workflow_files.exported(whole, structure_only=True)
    assert kept["nodes"][1]["params"] == {"other": False, "cases": [{"id": str(number), "operator": "equals", "value": ""}
                                                                    for number in (1, 2, 7)]}
    assert definitions.check(kept, full=False)[0] == [] and "secret" not in json.dumps(kept)


@pytest.mark.parametrize("odd", [{"nodes": ["runWorkflow"], "edges": []}, {"nodes": [{"id": "a", "type": "set"}], "edges": []},
                                 {"nodes": [{"id": "a", "name": "A", "type": ["set"]}], "edges": []}, {"nodes": [], "edges": ["x"]},
                                 {"nodes": [{"id": "a", "name": "A", "type": "set", "params": []}], "edges": []}, {"nodes": []}])
def test_a_draft_is_a_flow_if_an_unfinished_one(database, world, odd):  # noqa: F811
    """What goes over the drafts (the deletion of an account, of a workflow for good) reads their steps: one draft of a
    text for a step, and nothing could be deleted any more."""
    people, ids = world
    with database.session() as db, pytest.raises(Invalid):
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=1, definition=odd)


def test_an_odd_draft_kept_from_before_stops_no_deletion(database, world):  # noqa: F811
    from flowyard.models import WorkflowDraft, utcnow
    from flowyard.runs import approvals, failure_actions

    people, ids = world
    odd = {"nodes": ["runWorkflow", "on_failure", f"user-{people['otto'].id}", 7, {"id": "a", "params": f"user-{people['otto'].id}"}]}
    with database.session() as db:
        db.add(WorkflowDraft(workflow_id=ids["Invoices"], user_id=people["mia"].id, base_version=1, definition=odd, updated_at=utcnow()))
        db.flush()
        failure_actions.forget(db, workflow_id=ids["Invoices"])
        failure_actions.forget(db, user_id=people["otto"].id)
        approvals.forget(db, user_id=people["otto"].id)
        assert db.query(WorkflowDraft).one().definition == odd
