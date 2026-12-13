# SPDX-License-Identifier: AGPL-3.0-or-later
"""Action on failure on the start step (spec 2026-11-28-flowyard-action-on-failure-design.md; plan 17,
Task 6): its shape in the definition, who chose a workflow (the server, never the client), a flow
saved unchanged by one who cannot see the chosen workflow, Duplicate, and the editor's choices."""
from __future__ import annotations

import copy

import pytest

from flowyard import definitions, trash, users_admin, workflow_members, workflow_versions, workflows
from flowyard.models import User, Workflow, WorkflowVersion
from tests._engine import definition, edge, fields, node
from tests._world import API, add_user, build, set_role, sign_in

ON_ERROR = definition([node("e", "errorTrigger", "On error"), node("s", "set", "Say", fields(("said", "yes")), 200)],
                      [edge("e", "s")])


def flow(action=None, *, extra=()):
    """Start (By hand) → Divide, a step On error "oops" → Tell; the start step's action `action`."""
    start = node("m", "manualTrigger", "Start")
    if action is not None:
        start["settings"] = {"on_failure": action}
    return definition([start, node("d", "set", "Divide", fields(("x", "1")), 200),
                       node("oops", "errorTrigger", "Oops", None, 0, 200),
                       node("t", "set", "Tell", fields(("said", "no")), 200, 200), *extra],
                      [edge("m", "d"), edge("oops", "t")])


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    database = client.app.state.database
    with database.session() as db:
        ids["Handler"] = workflows.create(db, people["mia"], name="Handler", project_id=ids["finance"]).id
    for key in ("Handler", "Notes"):  # Notes: Mia's own, which Otto does not see
        with database.session() as db:
            workflow_versions.save(db, people["mia"], ids[key], target="production", base_version=1, definition=ON_ERROR)
    set_role(database, ids["finance"], people["otto"], "editor")
    return client, people, ids


def save(client, person, workflow_id, content, target="uat"):
    with client.app.state.database.session() as db:
        base = db.query(WorkflowVersion).filter_by(workflow_id=workflow_id).count()
        return workflow_versions.save(db, person, workflow_id, target=target, base_version=base, definition=content)


def start_action(client, workflow_id, environment="uat"):
    with client.app.state.database.session() as db:
        workflow = db.get(Workflow, workflow_id)
        version = workflow.uat_version if environment == "uat" else workflow.production_version
        return next(n for n in version.definition["nodes"] if n["id"] == "m").get("settings", {}).get("on_failure")


def refused(call) -> list[tuple]:
    with pytest.raises(workflow_versions.DefinitionRefused) as raised:
        call()
    return [(problem.node_id, problem.field, problem.message) for problem in raised.value.problems]


def test_the_shapes_of_an_action_on_failure():
    def errors(action, *, on="m"):
        content = flow()
        target = next(n for n in content["nodes"] if n["id"] == on)
        target["settings"] = {"on_failure": action}
        found, _ = definitions.check(content, full=False)
        return [(problem.node_id, problem.field, problem.message) for problem in found]

    assert errors({"run": "step", "node": "oops"}) == []
    assert errors({"run": "workflow", "workflow": 5}) == []
    assert errors({"run": "workflow", "workflow": 5, "set_by": 3}) == []
    for bad in ("x", None, {}, {"run": "step"}, {"run": "step", "node": 5}, {"run": "workflow", "workflow": "5"},
                {"run": "workflow", "workflow": True}, {"run": "nothing"}, {"run": "workflow"},
                {"run": "step", "node": "oops", "more": 1}):
        assert errors(bad) == [("m", "on_failure", definitions.BAD_VALUE)], bad
    assert errors({"run": "step", "node": "oops"}, on="d") == [("d", "on_failure", definitions.BAD_VALUE)]
    assert errors({"run": "step", "node": "oops"}, on="oops") == [("oops", "on_failure", definitions.BAD_VALUE)]
    assert errors({"run": "step", "node": "t"}) == [("m", "on_failure", definitions.MISSING_ERROR_STEP)]
    assert errors({"run": "step", "node": "gone"}) == [("m", "on_failure", definitions.MISSING_ERROR_STEP)]
    assert definitions.MISSING_ERROR_STEP == "The chosen step On error is not in the workflow."


def test_a_step_on_error_that_is_gone_refuses_the_save(world):
    client, people, ids = world
    content = flow({"run": "step", "node": "oops"})
    content["nodes"] = [n for n in content["nodes"] if n["id"] != "oops"]
    content["edges"] = [e for e in content["edges"] if e["from"] != "oops"]
    assert refused(lambda: save(client, people["mia"], ids["Invoices"], content)) == \
        [("m", "on_failure", definitions.MISSING_ERROR_STEP)]
    save(client, people["mia"], ids["Invoices"], flow({"run": "step", "node": "oops"}), target="production")
    assert start_action(client, ids["Invoices"], "production") == {"run": "step", "node": "oops"}


def test_the_server_sets_who_chose_the_workflow_and_ignores_the_client(world):
    client, people, ids = world
    save(client, people["mia"], ids["Invoices"], flow({"run": "workflow", "workflow": ids["Handler"],
                                                       "set_by": people["owner"].id}))
    assert start_action(client, ids["Invoices"]) == {"run": "workflow", "workflow": ids["Handler"],
                                                     "set_by": people["mia"].id}
    # Otto saves it unchanged and sends himself as the chooser: Mia stays.
    save(client, people["otto"], ids["Invoices"], flow({"run": "workflow", "workflow": ids["Handler"],
                                                        "set_by": people["otto"].id}))
    assert start_action(client, ids["Invoices"])["set_by"] == people["mia"].id


def test_one_who_cannot_see_the_chosen_workflow_saves_the_flow_unchanged(world):
    client, people, ids = world
    chosen = {"run": "workflow", "workflow": ids["Notes"], "set_by": people["mia"].id}
    save(client, people["mia"], ids["Invoices"], flow(chosen))
    with client.app.state.database.session() as db:
        seen = copy.deepcopy(workflow_versions.latest(db, people["otto"], ids["Invoices"])[0].definition)
    seen["nodes"][1]["params"]["fields"][0]["value"] = "2"  # Otto changes another step
    save(client, people["otto"], ids["Invoices"], seen)
    assert start_action(client, ids["Invoices"]) == chosen
    # ...but he cannot choose it himself, on another start step or after none
    save(client, people["otto"], ids["Invoices"], flow())
    assert refused(lambda: save(client, people["otto"], ids["Invoices"], flow(chosen))) == \
        [("m", "on_failure", workflows.NOT_FOR_ERRORS)]


def test_one_who_may_not_run_a_workflow_cannot_choose_it(world):
    client, people, ids = world
    with client.app.state.database.session() as db:  # Otto reads Notes, may not run it
        workflow_members.add(db, people["mia"], ids["Notes"], user_id=people["otto"].id, role="viewer")
    for person, chosen in ((people["otto"], ids["Notes"]), (people["mia"], ids["Invoices"]),  # itself
                           (people["mia"], ids["Plan"])):  # Olivia's, unseen; and no step On error
        action = {"run": "workflow", "workflow": chosen}
        assert refused(lambda: save(client, person, ids["Invoices"], flow(action))) == \
            [("m", "on_failure", workflows.NOT_FOR_ERRORS)], chosen
    with client.app.state.database.session() as db:  # a workflow without the step in production
        other = workflows.create(db, people["mia"], name="Plain", project_id=ids["finance"]).id
    assert refused(lambda: save(client, people["mia"], ids["Invoices"],
                                flow({"run": "workflow", "workflow": other}))) == \
        [("m", "on_failure", workflows.NOT_FOR_ERRORS)]


def test_duplicate_keeps_the_action_only_for_one_who_may_run_it(world):
    client, people, ids = world
    second = node("w", "webhookTrigger", "Hook", {"path": "dup-hook"}, 0, 400,
                  settings={"on_failure": {"run": "step", "node": "oops"}})
    save(client, people["mia"], ids["Invoices"], flow({"run": "workflow", "workflow": ids["Notes"]}, extra=(second,)))

    def copied_by(person):
        with client.app.state.database.session() as db:
            copy_id = workflows.duplicate(db, person, ids["Invoices"]).id
        with client.app.state.database.session() as db:
            nodes = {n["id"]: n for n in db.get(Workflow, copy_id).uat_version.definition["nodes"]}
            return nodes["m"].get("settings", {}).get("on_failure"), nodes["w"]["settings"]["on_failure"]

    assert copied_by(people["mia"]) == ({"run": "workflow", "workflow": ids["Notes"], "set_by": people["mia"].id},
                                        {"run": "step", "node": "oops"})
    assert copied_by(people["otto"]) == (None, {"run": "step", "node": "oops"})


def test_the_choices_of_workflows_for_the_editor(world):
    """The workflows one may choose, and what the newest version's start steps chose: its name only
    for one who sees it, and why it would not start now (review of plan 17, I-3)."""
    client, people, ids = world
    save(client, people["mia"], ids["Invoices"], flow({"run": "workflow", "workflow": ids["Notes"]}))
    sign_in(client, people["mia"])
    answer = client.get(f"/api/v1/workflows/{ids['Invoices']}/failure-workflows", headers=API)
    assert answer.status_code == 200
    assert answer.json() == {"choices": sorted([{"id": ids["Handler"], "name": "Handler"},
                                                {"id": ids["Notes"], "name": "Notes"}], key=lambda row: row["name"]),
                             "chosen": {"m": {"workflow": ids["Notes"], "name": "Notes", "problem": None}}}
    sign_in(client, people["otto"])  # Otto does not see Notes: no name, no reason
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/failure-workflows", headers=API).json() == \
        {"choices": [{"id": ids["Handler"], "name": "Handler"}],
         "chosen": {"m": {"workflow": ids["Notes"], "name": None, "problem": None}}}
    assert client.get(f"/api/v1/workflows/{ids['Notes']}/failure-workflows", headers=API).status_code == 404
    with client.app.state.database.session() as db:  # Notes loses its step On error
        workflow_versions.save(db, people["mia"], ids["Notes"], target="production", base_version=2,
                               definition=definition([node("m", "manualTrigger", "Start")], []))
    sign_in(client, people["mia"])
    chosen = client.get(f"/api/v1/workflows/{ids['Invoices']}/failure-workflows", headers=API).json()["chosen"]
    assert chosen == {"m": {"workflow": ids["Notes"], "name": "Notes",
                            "problem": "The workflow chosen for errors has no step On error in production any more."}}


# -- the review of plan 17 ------------------------------------------------------------------------
def test_a_workflow_deleted_for_good_leaves_no_action_naming_its_id(world):
    """I-4: SQLite gives a new row the id of the deleted highest one; an action must not then run it."""
    client, people, ids = world
    save(client, people["mia"], ids["Invoices"], flow({"run": "workflow", "workflow": ids["Handler"]}), target="production")
    with client.app.state.database.session() as db:
        workflows.delete(db, people["mia"], ids["Handler"])
    with client.app.state.database.session() as db:
        trash.purge(db, people["owner"], "workflow", ids["Handler"])
    with client.app.state.database.session() as db:
        definitions_left = [version.definition for version in db.query(WorkflowVersion).filter_by(workflow_id=ids["Invoices"])]
    assert all("on_failure" not in (n.get("settings") or {}) for d in definitions_left for n in d["nodes"])


def test_a_deleted_account_is_no_chooser_any_more(world):
    """I-4: users are deleted for good, and SQLite may give a new account the id; the action stays without one who
    chose it (it starts nothing) while somebody changes other things (minor 3). Plan 82: the workflow then asks to be
    saved again, and whoever saves it unchanged chooses the action anew, if they may."""
    client, people, ids = world
    save(client, people["otto"], ids["Invoices"], flow({"run": "workflow", "workflow": ids["Handler"]}))
    with client.app.state.database.session() as db:
        users_admin.delete(db, db.get(User, people["owner"].id), people["otto"].id)
    assert start_action(client, ids["Invoices"]) == {"run": "workflow", "workflow": ids["Handler"]}
    with client.app.state.database.session() as db:  # Sam edits Invoices alone: he does not see Handler
        sam = add_user(db, "Sam", "member")
        workflow_members.add(db, people["mia"], ids["Invoices"], user_id=sam.id, role="editor")
    seen = flow({"run": "workflow", "workflow": ids["Handler"]})
    seen["nodes"][1]["params"]["fields"][0]["value"] = "3"
    save(client, sam, ids["Invoices"], seen)  # something else changed: the action as it was, nobody's
    assert start_action(client, ids["Invoices"]) == {"run": "workflow", "workflow": ids["Handler"]}
    with pytest.raises(workflow_versions.DefinitionRefused):  # saved again by one who may not choose it: refused
        save(client, sam, ids["Invoices"], seen)
    save(client, people["mia"], ids["Invoices"], seen)  # saved again by one who may: hers from now on
    assert start_action(client, ids["Invoices"]) == {"run": "workflow", "workflow": ids["Handler"],
                                                     "set_by": people["mia"].id}


def test_choosing_and_clearing_an_action_is_in_the_audit_log(world):
    """Review of plan 17, minor 5: as the Workflow on error was (workflow.error_workflow_set)."""
    from sqlalchemy import select

    from flowyard.models import AuditEvent

    client, people, ids = world

    def events():
        with client.app.state.database.session() as db:
            return [(event.target_id, event.details) for event in db.scalars(
                select(AuditEvent).where(AuditEvent.action == "workflow.failure_action_set").order_by(AuditEvent.id))]

    save(client, people["mia"], ids["Invoices"], flow({"run": "workflow", "workflow": ids["Handler"]}))
    save(client, people["otto"], ids["Invoices"], flow({"run": "workflow", "workflow": ids["Handler"]}))  # unchanged
    save(client, people["mia"], ids["Invoices"], flow({"run": "step", "node": "oops"}))
    save(client, people["mia"], ids["Invoices"], flow())
    assert events() == [(str(ids["Invoices"]), {"m": {"run": "workflow", "workflow": ids["Handler"]}}),
                        (str(ids["Invoices"]), {"m": {"run": "step", "node": "oops"}}),
                        (str(ids["Invoices"]), {"m": None})]
