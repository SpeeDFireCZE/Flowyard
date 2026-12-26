# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 60, Task 3: Try. One operation of a draft runs once on the server, now, as a run would (the step's hosts on
every hop, the instance's allowed hosts, the sandbox), with a credential the admin may use; the answer says what each
block sent and got and the items that would go out. No run is kept; the credential's secret never shows."""
from __future__ import annotations

import copy

import pytest
from sqlalchemy import func, select

from flowyard.credentials import service
from flowyard.custom_steps import trying
from flowyard.models import AuditEvent, CustomStepDraft, Execution
from flowyard.projects import Invalid
from tests._world import API, build, sign_in
from tests.test_custom_step_runtime import SEEN, api  # noqa: F401 - the fake API's fixture
from tests.test_custom_step_runtime import _step as _registered


def _data(api, allowed=("127.0.0.1",)):  # noqa: F811 - the fake API's fixture
    data = copy.deepcopy(_registered(api, allowed).data)
    from flowyard import nodes

    nodes.REGISTRY.pop(f"custom:{data['id']}@{data['version']}", None)  # a draft is registered nowhere
    return data


@pytest.fixture
def world(client, monkeypatch):
    from flowyard import instance_settings

    monkeypatch.setattr(instance_settings, "http_allowed_hosts", lambda _db: ["127.0.0.1", "127.0.0.2"])
    import re

    from flowyard.custom_steps import format as step_format

    # the fake API listens on 127.0.0.x; a step file names hosts, so the test lets its addresses be one
    monkeypatch.setattr(step_format, "HOST", re.compile(step_format.HOST.pattern + r"|127\.0\.0\.\d+"))
    people, ids = build(client.app.state.database)
    yield people, ids
    with client.app.state.database.session() as db:
        db.query(CustomStepDraft).delete()
        db.commit()


NAMES = iter(range(1, 1000))


def _credential(client, people, ids, *, kind="bearer", owner="owner", project="owner", workflow=None, secret="s3cret"):
    values = {"token": secret} if kind == "bearer" else {"user": "u", "password": secret}
    with client.app.state.database.session() as db:
        made = service.create(db, people[owner], client.app.state.secret_box, project_id=ids[project],
                              name=f"Shop {kind} {next(NAMES)}", type=kind, production=values, uat=values,
                              production_hosts="127.0.0.1", uat_hosts="127.0.0.1",
                              for_whole_project=workflow is None, workflow_id=workflow)
        db.commit()
        return made.id


def _try(client, people, data, operation, params, credential_id=None, item=None):
    with client.app.state.database.session() as db:
        return trying.try_operation(db, client.app.state.database, client.app.state.secret_box, people["owner"], data, operation, params,
                                    item or {"who": "ada"}, credential_id)


def test_try_shows_what_each_block_sent_and_got_and_the_items(client, world, api):  # noqa: F811 - the fake API's fixture
    people, ids = world
    SEEN.clear()
    found = _try(client, people, _data(api), "purge", {"zone": "z7"})
    assert found["error"] is None, found
    assert [one["use"] for one in found["blocks"]] == ["http", "script"]
    sent = found["blocks"][0]["sent"]
    assert sent["method"] == "POST" and sent["url"].endswith("/zones/z7/purge")
    assert sent["body"] == {"everything": True, "for": "ada"}
    assert found["blocks"][0]["got"]["status"] == 200
    assert found["items"] == [{"done": True, "id": "purge-1", "zone": "z7"}]


def test_the_credential_s_secret_is_masked_in_the_trace(client, world, api):  # noqa: F811 - the fake API's fixture
    people, ids = world
    SEEN.clear()
    found = _try(client, people, _data(api), "list", {}, _credential(client, people, ids))
    assert found["error"] is None, found
    assert SEEN[0]["auth"] == "Bearer s3cret"  # sent for real
    assert "s3cret" not in str(found)
    assert found["items"] == [{"id": "z1", "name": "one"}, {"id": "z2", "name": "two"}]


def test_try_reaches_no_host_off_the_list_nor_by_a_redirect(client, world, api):  # noqa: F811 - the fake API's fixture
    people, ids = world
    SEEN.clear()
    data = _data(api)
    found = _try(client, people, data, "list", {"base": api.replace("127.0.0.1", "127.0.0.2")},
                 _credential(client, people, ids))
    assert found["error"] and "127.0.0.2" in found["error"] and SEEN == []
    found = _try(client, people, data, "list", {"base": api + "/hop"}, _credential(client, people, ids))
    assert found["error"] and [one["host"] for one in SEEN] == ["127.0.0.1"]


def test_a_credential_of_another_kind_a_workflow_s_own_or_one_not_usable_is_refused(client, world, api):  # noqa: F811 - the fake API's fixture
    people, ids = world
    data = _data(api)
    for refused in (_credential(client, people, ids, kind="basic"),
                    _credential(client, people, ids, workflow=ids["Plan"]),
                    _credential(client, people, ids, owner="mia", project="mia")):
        with pytest.raises(Invalid):
            _try(client, people, data, "list", {}, refused)
    with pytest.raises(Invalid):
        _try(client, people, data, "nothing-like-it", {})
    broken = dict(data, operations=[])
    with pytest.raises(Invalid):
        _try(client, people, broken, "list", {})


def test_try_leaves_no_run_and_is_audited(client, world, api):  # noqa: F811 - the fake API's fixture
    people, ids = world
    sign_in(client, people["owner"])
    from tests.test_custom_step_drafts_api import _new

    draft_id = _new(client)
    client.put(f"/api/v1/custom-steps/drafts/{draft_id}", json={"data": _data(api), "revision": 1}, headers=API)
    answer = client.post(f"/api/v1/custom-steps/drafts/{draft_id}/try", headers=API,
                         json={"operation": "purge", "params": {"zone": "z1"}, "item": {"who": "ada"},
                               "credential_id": None})
    assert answer.status_code == 200, answer.text
    assert answer.json()["items"][0]["zone"] == "z1"
    with client.app.state.database.session() as db:
        assert db.scalar(select(func.count()).select_from(Execution)) == 0
        event = db.scalars(select(AuditEvent).where(AuditEvent.action == "custom_step.tried")).one()
        assert event.details == {"id": "test.shop", "version": "1.0.0", "operation": "purge"}


def test_the_credentials_offered_are_the_admin_s_of_the_kind(client, world, api):  # noqa: F811 - the fake API's fixture
    people, ids = world
    mine = _credential(client, people, ids)
    _credential(client, people, ids, kind="basic")
    _credential(client, people, ids, workflow=ids["Plan"])
    sign_in(client, people["owner"])
    from tests.test_custom_step_drafts_api import _new

    draft_id = _new(client)
    client.put(f"/api/v1/custom-steps/drafts/{draft_id}", json={"data": _data(api), "revision": 1}, headers=API)
    offered = client.get(f"/api/v1/custom-steps/drafts/{draft_id}/credentials", headers=API).json()
    assert [one["id"] for one in offered["credentials"]] == [mine]


def test_a_secret_across_the_cut_of_a_long_value_never_shows(client, world, api):  # noqa: F811 - the fake API's fixture
    """Review of plan 60, C1: a value of the trace is cut at TRACE_CHARS; a secret across the cut was left half
    shown (the draft's author sets the length before it). It is masked whole first, then cut."""
    from flowyard.custom_steps import runtime

    people, ids = world
    data = _data(api)
    import json

    secret = "a-long-test-secret-for-try"
    credential = _credential(client, people, ids, secret=secret)
    shown = json.dumps({"method": "GET", "url": api + "/zones", "query": [["pad", ""]],
                        "headers": [["Authorization", f"Bearer {secret}"]], "body": None}, ensure_ascii=False)
    pad = runtime.TRACE_CHARS - shown.index(secret) - 6  # the cut falls 6 characters into the secret
    data["operations"][0]["blocks"][0]["query"] = [{"name": "pad", "value": "x" * pad}]
    found = _try(client, people, data, "list", {}, credential)
    assert "a-long-te" not in json.dumps(found), json.dumps(found)[-200:]


def test_an_oauth2_token_that_cannot_be_renewed_is_said_not_a_500(client, world, api, monkeypatch):  # noqa: F811
    """Review of plan 60, M4: the renewal of an OAuth2 credential's token failed outside the refusal of Try."""
    from flowyard.credentials import oauth2
    from flowyard.engine import StepFailed

    people, ids = world
    data = dict(_data(api), credential={"kind": "oauth2"})
    with client.app.state.database.session() as db:
        made = service.create(db, people["owner"], client.app.state.secret_box, project_id=ids["owner"],
                              name="Shop oauth", type="oauth2",
                              production={"grant": "client_credentials", "token_url": "https://auth.example.com/t",
                                          "client_id": "c", "client_secret": "s3cret-client"},
                              production_hosts="127.0.0.1", uat_uses_production=True)
        db.commit()
        credential = made.id

    def refused(*_args, **_kwargs):
        raise StepFailed("The token could not be renewed.")

    monkeypatch.setattr(oauth2, "access_token", refused)
    with pytest.raises(Invalid):
        _try(client, people, data, "list", {}, credential)


# --- audit of 24. 12. 2026 ------------------------------------------------------------------------------------------

def _tried(client, people, data, operation, **more):
    """Try as the maker's page asks for it: over the API."""
    from flowyard.custom_steps import drafts

    with client.app.state.database.session() as db:
        draft_id = drafts.new(db, people["owner"], data).id
        db.commit()
    sign_in(client, people["owner"])
    answer = client.post(f"/api/v1/custom-steps/drafts/{draft_id}/try", headers=API, json={"operation": operation, **more})
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_step_that_breaks_says_what_broke_as_a_run_does(client, world, api, monkeypatch):  # noqa: F811
    """The page said "server error", and nothing of it was in the audit log."""
    from flowyard.custom_steps import runtime

    people, _ids = world
    monkeypatch.setattr(runtime, "_http", lambda *_given: {}["no such key"])
    found = _tried(client, people, _data(api), "list")
    assert found["error"] == "The step broke unexpectedly: KeyError: 'no such key'" and found["items"] == []
    with client.app.state.database.session() as db:
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "custom_step.tried")) == 1


@pytest.mark.parametrize(("raw", "kept"), [
    (b'{"a": NaN}', {"a": None}), (b'{"a": 1e999}', {"a": None}), (b'{"a": "\\ud83d"}', {"a": "\ufffd"})])
def test_an_answer_no_page_can_be_sent_is_shown_as_a_run_keeps_it(client, world, api, monkeypatch, raw, kept):  # noqa: F811
    from tests.test_custom_step_runtime import _Api

    people, _ids = world
    monkeypatch.setattr(_Api, "do_POST", lambda self: (self.content(), self.answer(200, raw)))
    data = _data(api)
    data["scripts"]["tidy"] = "return answer.body;"
    data["operations"][1]["blocks"] = [data["operations"][1]["blocks"][0], {"use": "items", "from": "{{ answer.body }}"}]
    found = _tried(client, people, data, "purge", params={"zone": "z1"})
    assert found["error"] is None and found["items"] == [kept] and found["blocks"][0]["got"]["body"] == kept


def test_a_file_an_api_gives_is_shown_in_try_as_in_a_run(client, world, api):  # noqa: F811
    people, _ids = world
    data = _data(api)
    data["operations"] = [{"name": "get", "label": "Get", "blocks": [{"use": "http", "url": api + "/report.pdf"}]}]
    found = _tried(client, people, data, "get")
    assert found["error"] is None and found["items"][0]["body"]["base64"] == "JVBERi0xLjf/ACU="
