# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 67 (the owner, 8. 12.): a field's choices loaded from the service with the step's credential — by an editor of
the workflow who may use the credential, with its UAT values, through the guard with the administrator's allowed
hosts; nothing stored; a failure said in words, never a secret."""
from __future__ import annotations

import json

import pytest

from flowyard import instance_settings
from flowyard.credentials import service
from tests._world import API, build, sign_in
from tests.fakes import imap


@pytest.fixture
def mailbox():
    box = imap.Mailbox()
    box.folders["Archiv/Účty"] = imap.Folder()
    server, port = imap.start(box)
    yield box, port
    server.shutdown()
    server.server_close()


def _world(client, port, host="127.0.0.1", allow=True):
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        credential = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                                    name="Mailbox", type="imap", uat_uses_production=True,
                                    production={"host": host, "port": str(port), "security": "none",
                                                "user": imap.USER, "password": imap.PASSWORD}).id
        if allow:  # the fake server is on this machine: an internal host the administrator allowed
            instance_settings.set(db, "runs.http_allowed_hosts", "127.0.0.1")
        db.commit()
    return people, ids, credential


def _ask(client, ids, credential, step="emailTrigger", param="folder", params=None):
    query = {"workflow": ids["Invoices"], "type": step, "param": param, "credential": credential,
             "params": json.dumps(params or {})}
    return client.get("/api/v1/lookups", params=query, headers=API)


def test_an_editor_gets_the_mailbox_s_folders(client, mailbox):
    people, ids, credential = _world(client, mailbox[1])
    sign_in(client, people["mia"])
    answer = _ask(client, ids, credential)
    assert answer.status_code == 200, answer.text
    assert [one["value"] for one in answer.json()["choices"]] == ["Archiv/Účty", "Done", "INBOX"]
    assert _ask(client, ids, credential, param="move_to").status_code == 200


def test_who_may_not_edit_or_use_it_is_refused_and_nothing_is_asked(client, mailbox):  # Review Focus 1
    box, port = mailbox
    people, ids, credential = _world(client, port)
    sign_in(client, people["otto"])  # sees nothing of the finance project
    assert _ask(client, ids, credential).status_code == 404
    assert not [line for line in box.log if line.startswith("LIST")]


def test_a_field_that_loads_nothing_is_refused(client, mailbox):
    people, ids, credential = _world(client, mailbox[1])
    sign_in(client, people["mia"])
    assert _ask(client, ids, credential, param="mark").status_code == 422
    assert _ask(client, ids, credential, step="noSuchStep").status_code == 422


def test_a_mailbox_on_an_internal_address_is_refused_by_the_guard(client, mailbox):  # Review Focus 2
    box, port = mailbox
    people, ids, credential = _world(client, port, allow=False)
    sign_in(client, people["mia"])
    answer = _ask(client, ids, credential)
    assert answer.status_code == 422 and "127.0.0.1" in answer.text and not box.log


def test_a_wrong_password_is_said_without_it(client, mailbox):
    box, port = mailbox
    box.password = "not-the-one"
    people, ids, credential = _world(client, port)
    sign_in(client, people["mia"])
    answer = _ask(client, ids, credential)
    assert answer.status_code == 422 and imap.PASSWORD not in answer.text


# --- review of plans 64-67 (I5): the route's refusals, each before anything is asked -------------------------------

def test_a_viewer_of_the_workflow_is_refused(client, mailbox):  # Review Focus 1
    from tests._world import set_role

    box, port = mailbox
    people, ids, credential = _world(client, port)
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    sign_in(client, people["otto"])
    assert _ask(client, ids, credential).status_code == 403 and not box.log


def test_a_credential_they_may_not_use_or_of_another_workflow_is_refused(client, mailbox):
    from flowyard import workflows
    from tests._world import set_role

    box, port = mailbox
    people, ids, _credential = _world(client, port)
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "editor")
    values = {"host": "127.0.0.1", "port": str(port), "security": "none", "user": imap.USER, "password": imap.PASSWORD}
    with database.session() as db:
        mias = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["mia"], name="Mia's",
                              type="imap", uat_uses_production=True, production=values).id
        other = workflows.create(db, people["mia"], name="Other", project_id=ids["finance"]).id
        bound = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Bound",
                               type="imap", uat_uses_production=True, for_whole_project=False, workflow_id=other,
                               production=values).id
        db.commit()
    sign_in(client, people["otto"])
    assert _ask(client, ids, mias).status_code == 422  # not one he may use
    sign_in(client, people["mia"])
    assert _ask(client, ids, bound).status_code == 422  # bound to another workflow (plan 24)
    assert not [line for line in box.log if line.startswith("LIST")]


def test_a_credential_of_a_kind_the_step_does_not_take_is_refused_unread(client, mailbox, monkeypatch):
    from flowyard.credentials import runtime

    people, ids, _credential = _world(client, mailbox[1])
    with client.app.state.database.session() as db:
        token = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Bot",
                               type="telegram", production={"token": "123456:ABC-def-not-a-real-one"},
                               uat_uses_production=True).id
        db.commit()
    read = []
    monkeypatch.setattr(runtime, "values_for", lambda *args, **kwargs: read.append(args) or (_ for _ in ()).throw(
        AssertionError("its values were read")))
    sign_in(client, people["mia"])
    answer = _ask(client, ids, token)
    assert answer.status_code == 422 and "kind" in answer.text and read == []


def test_akamai_s_groups_ask_for_the_contract_first(client):  # Review Focus 3 at the route
    people, ids, _credential = _world(client, 1)
    with client.app.state.database.session() as db:
        akamai = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Ak",
                                type="akamai", uat_uses_production=True,
                                production={"host": "akab-x.luna.akamaiapis.net", "client_token": "akab-ct",
                                            "client_secret": "c2VjcmV0", "access_token": "akab-at"}).id
        db.commit()
    sign_in(client, people["mia"])
    answer = _ask(client, ids, akamai, step="akamai", param="group_id")
    assert answer.status_code == 422 and "Contract ID" in answer.text


def test_a_service_s_refused_host_is_said_in_words(client):  # review of plans 64-67, I4
    from flowyard import instance_settings

    people, ids, _credential = _world(client, 1, allow=False)
    with client.app.state.database.session() as db:
        gateway = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                                 name="Gateway", type="ai_gateway", uat_uses_production=True,
                                 production={"base_url": "http://127.0.0.1:9/v1", "api_key": "gateway-key-of-test"}).id
        instance_settings.set(db, "runs.http_allowed_hosts", "")
        db.commit()
    sign_in(client, people["mia"])
    answer = _ask(client, ids, gateway, step="ai", param="model")
    assert answer.status_code == 422 and "blocked" not in answer.text.split('"message":"')[1][:12]
    assert "127.0.0.1" in answer.text and "gateway-key-of-test" not in answer.text
