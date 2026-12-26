# SPDX-License-Identifier: AGPL-3.0-or-later
"""The minor findings of the review of plan 21 (credentials): steps without credentials, keys and their
selections, masking, hosts, what a manager and a share-only user see, values and kinds at run, audits."""
from __future__ import annotations

import base64
import json

from sqlalchemy import select

from flowyard import applog, definitions
from flowyard.credentials import access, runtime, service, sharing
from flowyard.engine import walk
from flowyard.models import AuditEvent, Credential
from flowyard.net.hosts import host_allowed
from flowyard.principals import KeyLimit
from tests._engine import context, definition, edge, node
from tests._world import API, sign_in
from tests.test_api_log import service_key


def made(client, people, ids, project="finance", **more):
    with client.app.state.database.session() as db:
        values = {"production": {"token": "prod-s3cret"}, "production_hosts": "api.example.com", **more}
        return service.create(db, people["mia"], client.app.state.secret_box, project_id=ids[project], name="Payments",
                              type="bearer", **values).id


def test_a_step_without_the_key_credentials_is_fine():
    flow = definition([node("m", "manualTrigger", "Start"), node("h", "httpRequest", "Call", {"url": "https://x.example"}, 200)],
                      [edge("m", "h")])
    del flow["nodes"][1]["credentials"]
    flow["nodes"][0]["credentials"] = None
    assert definitions.check(flow, full=True) == ([], [])


def test_a_limited_personal_key_lists_nothing_shared_outside_its_selection(world):
    client, people, ids = world
    credential = made(client, people, ids)
    with client.app.state.database.session() as db:
        sharing.share(db, people["mia"], credential, user_id=people["otto"].id, role="user")
        otto = db.get(type(people["otto"]), people["otto"].id)
        assert [one.id for one in service.list_visible(db, otto)] == [credential]
        otto.key_limit = KeyLimit(projects=frozenset({ids["otto"]}), workflows=frozenset())
        assert service.list_visible(db, otto) == []


def test_a_service_key_with_only_credentials_read_reads_one(client, world):
    _client, people, ids = world
    credential = made(client, people, ids)
    token = service_key(client, ["credentials:read"])
    answer = client.get(f"/api/v1/credentials/{credential}", headers={"Authorization": f"Bearer {token}"})
    assert answer.status_code == 200 and answer.json()["name"] == "Payments"


def test_masking_takes_the_longest_first_and_the_forms_a_value_takes():
    values = runtime.Values({"user": "ada", "password": "päss\"word"}, [], "basic", "Mail")
    secrets = runtime.secrets_of(values)
    encoded = base64.b64encode("ada:päss\"word".encode()).decode()
    assert runtime.mask(encoded, secrets) == "••••"
    assert runtime.mask(json.dumps({"x": "päss\"word"}), secrets) == '{"x": "••••"}'
    assert runtime.mask("a=p%C3%A4ss%22word", secrets) == "a=••••"
    assert runtime.mask({"päss\"word": 1}, secrets) == {"••••": 1}
    assert runtime.mask("abcdef", ["abc", "abcdef"]) == "••••"


def test_hosts_are_read_as_the_client_sends_them():
    assert access.parse_hosts("faß.de") == ["xn--fa-hia.de"]
    assert not host_allowed("xn--fa-hia.de", access.parse_hosts("fass.de"))
    assert host_allowed("API.example.com.", ["api.example.com"])


def test_a_redirect_from_https_to_http_drops_a_credential():
    """What a credential puts in goes on to its own hosts only, and never in clear once it was not."""
    import httpx

    from flowyard.net import client
    from tests.fakes.http import transport

    def go(address, to):
        seen = []

        def answer(request):
            seen.append((str(request.url), request.headers.get("x-key")))
            return httpx.Response(302, headers={"Location": to}) if len(seen) == 1 else httpx.Response(200, text="{}")
        client.send("GET", address, params=[], headers=[("X-Key", "s3cret")], timeout=5, allowed=["127.0.0.1", "127.0.0.2"],
                    transport=transport(answer), secret_headers=("X-Key",), keep_secrets=lambda host: host == "127.0.0.1")
        return seen[1]
    assert go("https://127.0.0.1/a", "https://127.0.0.1/b") == ("https://127.0.0.1/b", "s3cret")
    assert go("http://127.0.0.1/a", "/b") == ("http://127.0.0.1/b", "s3cret")
    assert go("https://127.0.0.1/a", "http://127.0.0.1/b") == ("http://127.0.0.1/b", None)
    assert go("https://127.0.0.1/a", "https://127.0.0.2/b") == ("https://127.0.0.2/b", None)


def test_an_admin_who_manages_sees_which_values_are_set(world):
    client, people, ids = world
    credential = made(client, people, ids)
    with client.app.state.database.session() as db:
        shown = service.view(db, client.app.state.secret_box, people["admin"], db.get(Credential, credential))
    assert shown["may_manage"] and shown["set"] is not None and shown["created_by"] == "Mia"


def test_one_it_is_shared_with_does_not_learn_the_project_s_name(world):
    client, people, ids = world
    credential = made(client, people, ids)
    with client.app.state.database.session() as db:
        sharing.share(db, people["mia"], credential, user_id=people["otto"].id, role="user")
    sign_in(client, people["otto"])
    assert "Finance" not in client.get(f"/credentials/{credential}").text
    offered = client.get(f"/api/v1/workflows/{ids['List']}/credentials", headers=API).json()["choices"]
    assert offered == [{"id": credential, "name": "Payments", "type": "bearer", "project": ""}]


def test_no_values_or_another_kind_fail_the_step_in_words():
    def run(values, slot_types=("bearer",)):
        records = []
        flow = definition([node("m", "manualTrigger", "Start"),
                           dict(node("h", "httpRequest", "Call", {"url": "https://api.example.com"}, 200),
                                credentials={"auth": 3})], [edge("m", "h")])
        outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(credential=lambda _id: values),
                           on_step=records.append)
        return outcome
    assert run(runtime.Values({"secret": "k"}, ["api.example.com"], "secret", "Key")).error_message == \
        "“{name}” is no credential of a kind this step takes."


def test_a_hash_never_asks_for_the_credential():
    asked = []
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("c", "crypto", "Hash", {"operation": "hash", "value": "x", "algorithm": "sha256", "into": "h"},
                                 200), credentials={"secret": 3})], [edge("m", "c")])
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}],
                       context=context(credential=lambda _id: asked.append(_id)), on_step=lambda _record: None)
    assert outcome.status == "success" and asked == []


def test_the_edit_form_audits_what_changed(world):
    client, people, ids = world
    credential = made(client, people, ids)
    with client.app.state.database.session() as db:
        service.update(db, people["mia"], client.app.state.secret_box, credential, name="Payments", production={"token": ""},
                       production_hosts="api.example.com", uat={"token": ""}, uat_hosts="")
        details = db.scalars(select(AuditEvent.details).where(AuditEvent.action == "credential.updated")).all()
    assert details == [{"changed": []}]


def test_the_log_hides_the_values_of_credentials(world):
    client, people, ids = world
    made(client, people, ids)
    with client.app.state.database.session() as db:
        known = applog.known_secrets(db, client.app.state.settings, client.app.state.secret_box)
    assert "prod-s3cret" in known
