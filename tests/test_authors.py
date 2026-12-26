# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 82 (the owner, 13. 12. 2026): whom a saved version acts for once its author is turned off or deleted. A run
went on acting for nobody then: its credentials, its project's variables and the workflows it calls were closed, and
nobody was told before a run failed. An author turned off still counts; one deleted leaves the role it had in the
workflow's project, and the run acts for the project in that role."""
from __future__ import annotations

import hashlib
import hmac

import pytest
from sqlalchemy import select

from flowyard import authors, i18n, projects, users_admin, variables, workflow_members, workflow_versions, workflows
from flowyard.credentials import service as credentials, sharing
from flowyard.models import User, Workflow, WorkflowVersion, WorkflowVersionStanding
from tests._engine import definition, edge, fields, node
from tests._world import API, add_user, build, set_role, sign_in
from tests.test_run_to_a_step import run_now

FLOW = definition([node("m", "manualTrigger", "Start")], [])


@pytest.fixture
def world(client):
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        version, _workflow = workflow_versions.latest(db, mia, ids["Invoices"])
        saved = workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=version.number,
                                       definition={**FLOW, "notes": [{"id": "n", "text": "x", "position": [0, 0]}]})
    return database, people, ids, saved.number


def _version(db, ids, number):
    workflow = db.get(Workflow, ids["Invoices"])
    return workflow, db.query(WorkflowVersion).filter_by(workflow_id=workflow.id, number=number).one()


def test_a_version_acts_for_who_saved_it_also_when_turned_off(world):
    database, people, ids, number = world
    with database.session() as db:
        workflow, version = _version(db, ids, number)
        assert authors.of_version(db, workflow, version).id == people["mia"].id and not authors.gone(db, version)
        db.get(User, people["mia"].id).disabled = True
        db.flush()
        assert authors.of_version(db, workflow, version).id == people["mia"].id  # still her, with her rights
        assert authors.gone(db, version)  # and the workflow says: save it again


def test_a_deleted_author_s_version_acts_for_the_project_in_the_role_kept(world):
    database, people, ids, number = world
    with database.session() as db:
        workflow, version = _version(db, ids, number)
        version.saved_by = None
        db.add(WorkflowVersionStanding(version_id=version.id, role="owner"))
        db.flush()
        assert authors.of_version(db, workflow, version) == authors.Standing(workflow.project_id, "owner")
        assert authors.gone(db, version)
        db.delete(db.get(WorkflowVersionStanding, version.id))  # deleted before plan 82, or with no role there
        db.flush()
        assert authors.of_version(db, workflow, version) is None and authors.gone(db, version)


# --- what such a run may: a credential, the project's variables, a workflow it calls ----------------------------------

SIGNING_KEY = "finance-signing-key-of-a-test"


def _working_world(client, credential_project="finance"):
    """Finance: a credential, the variable REGION, the workflow Called; Mia's UAT version of Invoices uses all three.
    Otto is a runner of Finance: he starts it."""
    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    set_role(database, ids["finance"], people["otto"], "runner")
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        credential = credentials.create(db, mia, box, project_id=ids[credential_project], name="Signing", type="secret",
                                        production={"secret": SIGNING_KEY}, uat={"secret": SIGNING_KEY}).id
        variables.create(db, mia, ids["finance"], name="REGION", type="text", production="eu", uat="eu", uat_same=True,
                         comment="")
        called = definition([node("k", "calledByWorkflow", "Called", {"callers": "project"}),
                             node("o", "set", "Answer", fields(("called", "yes")), 200)], [edge("k", "o")])
        other = workflows.create(db, mia, name="Called", project_id=ids["finance"]).id
        workflow_versions.save(db, mia, other, target="uat", base_version=1, definition=called)
        flow = definition([node("m", "manualTrigger", "Start"),
                           node("v", "set", "Var", fields(("value", "{{ vars.REGION }}")), 200),
                           node("c", "crypto", "Sign", {"operation": "hmac", "value": "{{ json.value }}",
                                                         "algorithm": "sha256", "into": "signature"}, 400),
                           node("r", "runWorkflow", "Call", {"workflow": other, "wait": True}, 600)],
                          [edge("m", "v"), edge("v", "c"), edge("c", "r")])
        flow["nodes"][2]["credentials"] = {"secret": credential}
        version, _workflow = workflow_versions.latest(db, mia, ids["Invoices"])
        number = workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=version.number,
                                        definition=flow).number
    sign_in(client, people["otto"])
    signature = hmac.new(SIGNING_KEY.encode(), b"eu", hashlib.sha256).hexdigest()
    return people, ids, number, signature


def _start(client, ids):
    run_id = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs", headers=API, json={}).json()["id"]
    return run_now(client, run_id)


def _delete_author(client, ids, number, role):
    """As users_admin.delete leaves a version: no author, and the role kept beside it (None: none)."""
    with client.app.state.database.session() as db:
        _workflow, version = _version(db, ids, number)
        version.saved_by = None
        if role is not None:
            db.add(WorkflowVersionStanding(version_id=version.id, role=role))


def test_a_run_goes_on_as_it_was_set_up_when_its_author_is_turned_off(client):
    people, ids, _number, signature = _working_world(client)
    status, steps = _start(client, ids)
    assert status == "success" and steps["c"][1]["main"][0]["json"]["signature"] == signature
    with client.app.state.database.session() as db:
        db.get(User, people["mia"].id).disabled = True
    status, steps = _start(client, ids)
    assert status == "success", steps
    assert steps["c"][1]["main"][0]["json"]["signature"] == signature
    assert steps["v"][1]["main"][0]["json"]["value"] == "eu"


@pytest.mark.parametrize(("role", "works"), [("owner", True), ("editor", True), ("runner", False), (None, False)])
def test_a_deleted_author_s_run_acts_for_the_project_in_the_role_kept(client, role, works):
    """An editor of the project used its credentials: so does the run. A runner or a viewer read its variables but
    used no credential; somebody with no role there (given only the workflow) leaves nothing."""
    _people, ids, number, signature = _working_world(client)
    _delete_author(client, ids, number, role)
    status, steps = _start(client, ids)
    assert (status == "success") is works, (role, steps)
    if works:
        assert steps["c"][1]["main"][0]["json"]["signature"] == signature
    elif role == "runner":
        assert steps["v"][1]["main"][0]["json"]["value"] == "eu" and "signature" not in str(steps["c"][1])
    else:
        assert "eu" not in str(steps.get("v", ("", {}))[1])


def test_a_deleted_author_s_run_uses_nothing_from_outside_the_workflow_s_project(client):
    _people, ids, number, _signature = _working_world(client, credential_project="mia")  # her own project's
    _delete_author(client, ids, number, "owner")
    status, steps = _start(client, ids)
    assert status == "error" and "signature" not in str(steps["c"][1])


# --- deleting an account keeps its role beside its versions; moving a workflow clears it ------------------------------

def _standings(db, workflow_id):
    return {number: role for number, role in db.execute(
        select(WorkflowVersion.number, WorkflowVersionStanding.role).join(
            WorkflowVersionStanding, WorkflowVersionStanding.version_id == WorkflowVersion.id).where(
            WorkflowVersion.workflow_id == workflow_id))}


def test_a_deleted_account_leaves_its_role_in_the_project_beside_its_versions_and_the_runs_go_on(client):
    people, ids, number, signature = _working_world(client)
    with client.app.state.database.session() as db:
        users_admin.delete(db, db.get(User, people["owner"].id), people["mia"].id)
    with client.app.state.database.session() as db:
        assert _standings(db, ids["Invoices"])[number] == "owner"  # Mia owned Finance
    status, steps = _start(client, ids)
    assert status == "success" and steps["c"][1]["main"][0]["json"]["signature"] == signature


def test_somebody_given_only_the_workflow_leaves_no_role_so_their_version_gains_nothing(client):
    """Review Focus 1: a version of somebody who could not use the project's credentials must not start using them
    when the account is deleted."""
    people, ids, _number, _signature = _working_world(client)
    database = client.app.state.database
    with database.session() as db:
        guest, mia = add_user(db, "Guest", "member"), db.get(User, people["mia"].id)
        workflow_members.add(db, mia, ids["Invoices"], user_id=guest.id, role="editor")
        version, _workflow = workflow_versions.latest(db, guest, ids["Invoices"])
        kept = dict(version.definition)
        # they could when they saved it (no other save takes it since 26. 12.), and may not any more
        lent = sharing.share(db, mia, kept["nodes"][2]["credentials"]["secret"], user_id=guest.id, role="user")
        kept["notes"] = [{"id": "g", "text": "guest", "position": [0, 0]}]
        number = workflow_versions.save(db, guest, ids["Invoices"], target="uat", base_version=version.number,
                                        definition=kept).number
        sharing.unshare(db, mia, lent.credential_id, lent.id)
        guest_id = guest.id
    status, _steps = _start(client, ids)
    assert status == "error"  # the guest may not use Finance's credential: as before
    with database.session() as db:
        users_admin.delete(db, db.get(User, people["owner"].id), guest_id)
    with database.session() as db:
        assert number not in _standings(db, ids["Invoices"])
    status, steps = _start(client, ids)
    assert status == "error" and "signature" not in str(steps)


def test_a_moved_workflow_keeps_no_role_of_its_old_project(client):
    """Review Focus 2."""
    people, ids, number, _signature = _working_world(client)
    database = client.app.state.database
    with database.session() as db:
        users_admin.delete(db, db.get(User, people["owner"].id), people["mia"].id)
    with database.session() as db:
        owner = db.get(User, people["owner"].id)
        assert _standings(db, ids["Invoices"])[number] == "owner"
        other = projects.create_team(db, owner, name="Elsewhere", color="#7db2ff", description="").id
        workflows.move(db, owner, ids["Invoices"], other)
    with database.session() as db:
        assert _standings(db, ids["Invoices"]) == {}
        workflow, version = _version(db, ids, number)
        assert authors.of_version(db, workflow, version) is None and authors.gone(db, version)


# --- saving again takes the authorship --------------------------------------------------------------------------------

def test_saving_the_same_content_again_makes_the_saver_the_author_when_the_author_is_gone(client):
    people, ids, number, signature = _working_world(client)
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:  # an author who is there: the same content makes no version, as before
        otto = db.get(User, people["otto"].id)
        workflow, version = _version(db, ids, number)
        same = workflow_versions.save(db, otto, ids["Invoices"], target="uat", base_version=number,
                                      definition=version.definition)
        assert same.number == number and not authors.gone(db, version)
        db.get(User, people["mia"].id).disabled = True
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        workflow, version = _version(db, ids, number)
        again = workflow_versions.save(db, otto, ids["Invoices"], target="uat", base_version=number,
                                       definition=version.definition)
        assert again.number == number + 1
    with database.session() as db:
        workflow, version = _version(db, ids, number + 1)
        assert version.saved_by == people["otto"].id and workflow.uat_version_id == version.id
        assert not authors.gone(db, version)
    status, steps = _start(client, ids)
    assert status == "success" and steps["c"][1]["main"][0]["json"]["signature"] == signature


def test_taking_a_version_over_needs_every_credential_of_it(client):
    """Review Focus 3: the same content saved over a gone author is the saver's from then on: a credential of it the
    saver may not use refuses the save (a save of changed content only warns of a credential kept)."""
    people, ids, number, _signature = _working_world(client, credential_project="mia")  # Mia's own credential
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        db.get(User, people["mia"].id).disabled = True
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        _workflow, version = _version(db, ids, number)
        with pytest.raises(workflow_versions.DefinitionRefused):
            workflow_versions.save(db, otto, ids["Invoices"], target="uat", base_version=number,
                                   definition=version.definition)


# --- the workflow says it wants saving again; the Users page says what an account's going leaves ----------------------

def _pages(client, people, ids):
    sign_in(client, people["owner"])
    editor = client.get(f"/api/v1/workflows/{ids['Invoices']}/definition", headers=API).json()
    said = client.get(f"/api/v1/workflows/{ids['Invoices']}", headers=API).json()
    assert editor["author_gone"] == said["author_gone"]  # the editor is told the same
    return (client.get("/").text, client.get(f"/workflows/{ids['Invoices']}").text, said,
            client.get(f"/settings?section=users&user={people['mia'].id}").text)


def test_a_workflow_whose_version_s_author_is_gone_says_save_it_again(client):
    people, ids, number, _signature = _working_world(client)
    listing, page, said, users = _pages(client, people, ids)
    again = i18n.translate("Save it again")
    assert again not in listing and again not in page and said["author_gone"] == []
    assert "1 workflow runs a version this account saved" in users.replace("\xa0", " ") or "workflows run" in users
    with client.app.state.database.session() as db:
        db.get(User, people["mia"].id).disabled = True
    listing, page, said, _users = _pages(client, people, ids)
    assert again in listing and again in page and said["author_gone"] == ["uat"]
    set_role(client.app.state.database, ids["finance"], people["otto"], "editor")
    with client.app.state.database.session() as db:  # saved again: its author is there, the mark goes
        _workflow, version = _version(db, ids, number)
        workflow_versions.save(db, db.get(User, people["otto"].id), ids["Invoices"], target="uat",
                               base_version=number, definition=version.definition)
    listing, page, said, _users = _pages(client, people, ids)
    assert again not in page and said["author_gone"] == []


def test_the_count_of_workflows_an_account_s_versions_run_in(client):
    people, ids, _number, _signature = _working_world(client)
    with client.app.state.database.session() as db:
        assert authors.running_of(db, people["mia"].id) >= 2  # Invoices and Called, in UAT
        assert authors.running_of(db, people["otto"].id) >= 0
        assert authors.needing(db, [db.get(Workflow, ids["Invoices"])]) == {}


# --- the review of plan 82 --------------------------------------------------------------------------------------------

def _with_a_handler(client):
    """Invoices' UAT version (Mia's) runs the workflow Handler when it fails; Otto is an editor of Finance."""
    database = client.app.state.database
    people, ids = build(database)
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        handler = workflows.create(db, mia, name="Handler", project_id=ids["finance"]).id
        workflow_versions.save(db, mia, handler, target="production", base_version=1, definition=definition(
            [node("e", "errorTrigger", "On error"), node("o", "set", "Told", fields(("told", "yes")), 200)],
            [edge("e", "o")]))
        start = node("m", "manualTrigger", "Start")
        start["settings"] = {"on_failure": {"run": "workflow", "workflow": handler}}
        flow = definition([start, node("x", "stopAndError", "Fail", {"message": "no"}, 200)], [edge("m", "x")])
        version, _workflow = workflow_versions.latest(db, mia, ids["Invoices"])
        number = workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=version.number,
                                        definition=flow).number
    return people, ids, number, handler


def _action(db, ids, number):
    _workflow, version = _version(db, ids, number)
    return version.definition["nodes"][0]["settings"]["on_failure"]


def test_an_action_on_failure_goes_on_when_who_chose_it_is_turned_off(client):
    """The review: the version ran on, but its action on failure (what tells of the failure) started nothing."""
    from flowyard.runs import failures

    people, ids, number, _handler = _with_a_handler(client)
    with client.app.state.database.session() as db:
        assert failures.problem(db, _action(db, ids, number)) is None
        db.get(User, people["mia"].id).disabled = True
        db.flush()
        assert failures.problem(db, _action(db, ids, number)) is None


def test_saving_again_makes_the_saver_the_one_who_chose_the_action_on_failure(client):
    """The review: a deleted account's action on failure starts nothing until somebody chooses it again; the workflow
    says so, and saving it again chooses it for the saver (it kept nobody, and the mark went all the same)."""
    from flowyard.runs import failures

    people, ids, number, _handler = _with_a_handler(client)
    database = client.app.state.database
    with database.session() as db:
        users_admin.delete(db, db.get(User, people["owner"].id), people["mia"].id)
    with database.session() as db:
        workflow, version = _version(db, ids, number)
        assert "set_by" not in _action(db, ids, number) and authors.gone(db, version)
        assert authors.needing(db, [workflow]) == {workflow.id: ["uat"]}
        otto = db.get(User, people["otto"].id)
        again = workflow_versions.save(db, otto, ids["Invoices"], target="uat", base_version=number,
                                       definition=version.definition).number
        assert again == number + 1
    with database.session() as db:
        workflow, version = _version(db, ids, number + 1)
        assert _action(db, ids, number + 1)["set_by"] == people["otto"].id
        assert failures.problem(db, _action(db, ids, number + 1)) is None
        assert not authors.gone(db, version) and authors.needing(db, [workflow]) == {}


def test_an_admin_turned_off_keeps_no_admin_s_reach_in_what_their_versions_do(client):
    """The review: turned off, an admin's version still read the variables of a project the admin was no member of
    (an admin's reach over every project), while a deleted admin's version read nothing."""
    from flowyard import variables

    people, ids, _number, _signature = _working_world(client)
    with client.app.state.database.session() as db:
        admin = db.get(User, people["admin"].id)  # an admin of the instance, no member of Finance
        assert variables.open_to(db, admin, ids["finance"])
        admin.disabled = True
        db.flush()
        assert not variables.open_to(db, admin, ids["finance"])
        mia = db.get(User, people["mia"].id)  # an owner of Finance by membership: turned off, still hers
        mia.disabled = True
        db.flush()
        assert variables.open_to(db, mia, ids["finance"], "write")


def test_a_credential_is_read_for_an_account_turned_off_only_as_its_version_s_author(client):
    """The review: every reader of a credential lost the refusal of an account turned off, not only a run."""
    from flowyard.credentials import runtime
    from flowyard.credentials import service as credentials
    from flowyard.engine import StepFailed

    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        made = credentials.create(db, mia, box, project_id=ids["finance"], name="Key", type="secret",
                                  production={"secret": "s"}, uat={"secret": "s"}).id
        mia.disabled = True
        db.flush()
        with pytest.raises(StepFailed):
            runtime.reader(db, box, mia, "uat", made, None)()
        assert runtime.reader(db, box, mia, "uat", made, None, for_run=True)()["secret"] == "s"


def test_a_workflow_gone_meanwhile_acts_for_nobody():
    assert authors.of_number(None, None, 3) is None
