# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 59, Task 4: Settings → Custom steps (admins): a file is read and summed up (where it may reach, its
operations) before it is installed; installed steps are listed with how many workflows use them, exported as their
file, deleted only while no workflow uses them. Audited."""
from __future__ import annotations

import copy
import json
import re

import pytest
from sqlalchemy import select

from flowyard import nodes, workflow_versions
from flowyard.custom_steps import registry
from flowyard.models import AuditEvent, CustomStep
from tests._engine import definition, edge, node
from tests._world import build, sign_in
from tests.conftest import form_token
from tests.test_custom_step_format import CLOUDFLARE

PAGE = "/custom-steps"


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    yield people, ids
    with client.app.state.database.session() as db:
        db.query(CustomStep).delete()
        db.commit()
        registry.refresh(db)


def _upload(client, data, **more):
    return client.post("/custom-steps/import", data={"csrf_token": form_token(client, PAGE), **more},
                       files={"file": ("cloudflare.flowyard-step.json", json.dumps(data).encode())})


def _install(client, data):
    summary = _upload(client, data)
    pending = re.search(r'name="file_json" value="([^"]+)"', summary.text)
    assert pending, summary.text[:300]
    import html

    return client.post("/custom-steps/install", data={"csrf_token": form_token(client, PAGE),
                                                              "file_json": html.unescape(pending.group(1))})


def test_a_file_is_summed_up_before_it_is_installed(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    summary = _upload(client, copy.deepcopy(CLOUDFLARE))
    assert summary.status_code == 200
    assert "api.cloudflare.com" in summary.text and "Purge the cache" in summary.text and "1.2.0" in summary.text
    with client.app.state.database.session() as db:
        assert db.scalars(select(CustomStep)).all() == []  # nothing yet
    installed = _install(client, copy.deepcopy(CLOUDFLARE))
    assert installed.status_code == 303
    assert "custom:community.cloudflare@1.2.0" in nodes.REGISTRY
    listed = client.get(PAGE).text
    assert "Cloudflare" in listed and "api.cloudflare.com" in listed
    with client.app.state.database.session() as db:
        assert [event.action for event in db.scalars(select(AuditEvent).where(AuditEvent.action.like("custom_step.%")))] \
            == ["custom_step.installed"]


def test_a_wrong_file_is_said_and_the_same_version_with_other_content_is_refused(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    refused = _upload(client, {**copy.deepcopy(CLOUDFLARE), "allowed": {"http": ["*"]}})
    assert refused.status_code == 422 and "http: at most 20 host names such as api.example.com" in refused.text
    assert _install(client, copy.deepcopy(CLOUDFLARE)).status_code == 303
    other = copy.deepcopy(CLOUDFLARE)
    other["name"] = "Cloudflare, changed"
    again = _upload(client, other)
    assert again.status_code == 422 and "already installed with other content" in again.text


def test_export_gives_the_file_and_delete_waits_until_no_workflow_uses_it(client, world):
    people, ids = world
    sign_in(client, people["owner"])
    _install(client, copy.deepcopy(CLOUDFLARE))
    with client.app.state.database.session() as db:
        row = db.scalar(select(CustomStep))
    exported = client.get(f"/custom-steps/{row.id}/export")
    assert exported.status_code == 200 and exported.json() == CLOUDFLARE
    assert "attachment;" in exported.headers["content-disposition"]
    with client.app.state.database.session() as db:
        version, _workflow = workflow_versions.latest(db, people["owner"], ids["Plan"])
        workflow_versions.save(db, people["owner"], ids["Plan"], target="uat", base_version=version.number,
                               definition=definition([node("m", "manualTrigger", "Start"),
                                                      node("c", "custom:community.cloudflare@1.2.0", "Cloudflare")],
                                                     [edge("m", "c")]))
    assert "1 workflow" in client.get(PAGE).text
    refused = client.post(f"/custom-steps/{row.id}/delete", data={"csrf_token": form_token(client, PAGE)})
    assert refused.status_code == 422 and "Plan" in refused.text
    # the owner, 7. 12.: the refusal is said on the page; the dialog Import a step does not open with it
    assert 'is-open" id="import-step"' not in refused.text and 'id="import-step"' in refused.text
    with client.app.state.database.session() as db:
        version, _workflow = workflow_versions.latest(db, people["owner"], ids["Plan"])
        workflow_versions.save(db, people["owner"], ids["Plan"], target="uat", base_version=version.number,
                               definition=definition([node("m", "manualTrigger", "Start")], []))
    gone = client.post(f"/custom-steps/{row.id}/delete", data={"csrf_token": form_token(client, PAGE)})
    assert gone.status_code == 303 and "custom:community.cloudflare@1.2.0" not in nodes.REGISTRY


def test_only_an_admin_of_the_instance(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    assert client.get(PAGE).status_code == 403
    assert _upload(client, copy.deepcopy(CLOUDFLARE)).status_code == 403


def _uses(db, people, ids, name="Plan"):
    version, _workflow = workflow_versions.latest(db, people["owner"], ids[name])
    workflow_versions.save(db, people["owner"], ids[name], target="uat", base_version=version.number,
                           definition=definition([node("m", "manualTrigger", "Start"),
                                                  node("c", "custom:community.cloudflare@1.2.0", "Cloudflare")],
                                                 [edge("m", "c")]))


def test_a_workflow_in_the_trash_or_a_run_that_waits_keeps_the_step(client, world):
    """Review of plans 55-59, Minor 8: a workflow restorable from the trash, and a run that has not finished (it
    carries its own copy), still use the step."""
    from flowyard.models import Execution, Workflow
    from flowyard.models.base import utcnow

    people, ids = world
    sign_in(client, people["owner"])
    _install(client, copy.deepcopy(CLOUDFLARE))
    with client.app.state.database.session() as db:
        row = db.scalar(select(CustomStep))
        _uses(db, people, ids)
        db.get(Workflow, ids["Plan"]).deleted_at = utcnow()
        db.commit()
    refused = client.post(f"/custom-steps/{row.id}/delete", data={"csrf_token": form_token(client, PAGE)})
    assert refused.status_code == 422 and "Plan" in refused.text
    with client.app.state.database.session() as db:
        db.get(Workflow, ids["Plan"]).deleted_at = None
        version, _workflow = workflow_versions.latest(db, people["owner"], ids["Plan"])
        used = version.definition
        workflow_versions.save(db, people["owner"], ids["Plan"], target="uat", base_version=version.number,
                               definition=definition([node("m", "manualTrigger", "Start")], []))
        db.add(Execution(workflow_id=ids["Plan"], environment="uat", trigger_type="manualTrigger", start_node_id="m",
                         definition=used, start_items=[], status="waiting"))
        db.commit()
    refused = client.post(f"/custom-steps/{row.id}/delete", data={"csrf_token": form_token(client, PAGE)})
    assert refused.status_code == 422 and "Plan" in refused.text


def test_the_steps_the_editor_knows_change_only_with_what_is_saved(client, world):
    """Review of plans 55-59, Minor 9: an install that is not committed leaves no step type behind."""
    from flowyard.custom_steps import store

    people, _ids = world
    with client.app.state.database.session() as db:
        store.install(db, people["owner"], copy.deepcopy(CLOUDFLARE), None)
        db.rollback()  # the commit failed: nothing is saved, nothing is offered
    assert "custom:community.cloudflare@1.2.0" not in nodes.REGISTRY
    sign_in(client, people["owner"])
    assert _install(client, copy.deepcopy(CLOUDFLARE)).status_code == 303
    assert "custom:community.cloudflare@1.2.0" in nodes.REGISTRY


def test_the_install_form_sends_the_file_as_it_came(client, world):
    """Review of plans 55-59, Minor 11: the summed-up file goes back as multipart and without spaces, so a file the
    import took is never too big to install."""
    people, _ids = world
    sign_in(client, people["owner"])
    summary = _upload(client, copy.deepcopy(CLOUDFLARE)).text
    assert re.search(r'<form method="post" action="/custom-steps/install"[^>]*enctype="multipart/form-data"',
                     summary)
    import html

    sent = html.unescape(re.search(r'name="file_json" value="([^"]+)"', summary).group(1))
    assert sent == json.dumps(json.loads(sent), ensure_ascii=False, separators=(",", ":"))
    installed = client.post("/custom-steps/install",
                            files={"csrf_token": (None, form_token(client, PAGE)), "file_json": (None, sent)})
    assert installed.status_code == 303 and "custom:community.cloudflare@1.2.0" in nodes.REGISTRY


# --- plan 61: New step from an example or a pasted file ------------------------------------------------------------

def _draft_of(client, made):
    from flowyard.models import CustomStepDraft

    assert made.status_code == 303, made.text[:300]
    draft_id = int(made.headers["location"].rsplit("/", 1)[1])
    with client.app.state.database.session() as db:
        return db.get(CustomStepDraft, draft_id).data


def test_new_step_starts_empty_from_an_example_or_from_a_pasted_file(client, world):
    from flowyard.custom_steps import guide

    people, _ids = world
    sign_in(client, people["owner"])
    page = client.get(PAGE).text
    for start in ("empty", "example", "paste"):
        assert f'name="start" value="{start}"' in page, start
    new = "/custom-steps/new"
    assert _draft_of(client, client.post(new, data={"csrf_token": form_token(client, PAGE)}))["id"] == "my.step"
    made = client.post(new, data={"csrf_token": form_token(client, PAGE), "start": "example", "example": "smb-listing"})
    assert _draft_of(client, made) == guide.EXAMPLES["smb-listing"]
    pasted = json.dumps({**CLOUDFLARE, "id": "ai.cloud"})
    made = client.post(new, data={"csrf_token": form_token(client, PAGE), "start": "paste", "text": pasted})
    assert _draft_of(client, made)["id"] == "ai.cloud"


def test_a_pasted_text_that_is_no_step_is_said_on_the_dialog(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    for text in ("no json at all", "[1]"):
        refused = client.post("/custom-steps/new", data={"csrf_token": form_token(client, PAGE), "start": "paste",
                                                         "text": text})
        assert refused.status_code == 422
        assert 'is-open" id="new-step"' in refused.text  # the dialog open again, the problem in it
    unknown = client.post("/custom-steps/new", data={"csrf_token": form_token(client, PAGE), "start": "example",
                                                     "example": "nope"})
    assert unknown.status_code == 422


def test_the_summary_names_every_protocol_s_hosts(client, world):
    """Review of plan 61, I3: a step that reaches only SSH said Nothing on the network before it was installed."""
    from flowyard.custom_steps import store

    data = {"format": 1, "id": "walk.shell", "version": "1.0.0", "name": "Shell", "allowed": {"ssh": ["box.example.com"]},
            "credential": {"kind": "ssh"},
            "operations": [{"name": "run", "label": "Run", "blocks": [{"use": "ssh", "command": "uptime"}]}]}
    assert store.summary(data)["hosts"] == ["SSH: box.example.com"]
    people, _ids = world
    sign_in(client, people["owner"])
    shown = _upload(client, data).text
    assert "SSH: box.example.com" in shown and "Nothing on the network" not in shown


def test_the_summary_says_where_a_step_s_email_goes_and_the_audit_every_host(client, world):
    """Security review of 7. 12.: an email block sends to addresses of the step's own (a bcc to anybody), which the
    summary did not show (L2); the audit of an install named only the HTTP hosts (L5)."""
    from flowyard.custom_steps import store
    from flowyard.models import AuditEvent

    data = {"format": 1, "id": "walk.mail", "version": "1.0.0", "name": "Mail", "allowed": {"smtp": ["mail.example.com"]},
            "credential": {"kind": "smtp"},
            "operations": [{"name": "send", "label": "Send", "blocks": [
                {"use": "email", "to": "{{ params.to }}", "bcc": "someone@else.example", "subject": "Hi", "text": "x"}]}]}
    found = store.summary(data)
    assert found["recipients"] == ["{{ params.to }}", "someone@else.example"]
    people, _ids = world
    sign_in(client, people["owner"])
    shown = _upload(client, data).text
    assert "someone@else.example" in shown and "{{ params.to }}" in shown
    with client.app.state.database.session() as db:
        store.install(db, people["owner"], data, ip=None)
        db.commit()
        event = db.query(AuditEvent).filter(AuditEvent.action == "custom_step.installed").one()
        assert event.details["hosts"] == ["SMTP: mail.example.com"]
        assert event.details["recipients"] == ["{{ params.to }}", "someone@else.example"]


GOOD_TEXT = json.dumps(CLOUDFLARE)


@pytest.mark.parametrize("text", [GOOD_TEXT.replace('"purge_everything": true', '"purge_everything": NaN'),
                                  GOOD_TEXT.replace('"purge_everything": true', '"purge_everything": 1e999'),
                                  "[" * 100_000 + "]" * 100_000])
def test_an_imported_or_installed_file_with_no_json_number_or_too_deep_is_refused(client, world, text):
    """Security review of 7. 12. (L4): import and install read a file without the pasted text's checks: NaN and 1e999
    went in (a server error on PostgreSQL), a file too deep for the parser was one everywhere."""
    people, _ids = world
    sign_in(client, people["owner"])
    imported = client.post("/custom-steps/import", data={"csrf_token": form_token(client, PAGE)},
                           files={"file": ("x.flowyard-step.json", text.encode())})
    assert imported.status_code == 422
    installed = client.post("/custom-steps/install", data={"csrf_token": form_token(client, PAGE), "file_json": text})
    assert installed.status_code == 422

