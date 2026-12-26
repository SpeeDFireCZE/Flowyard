# SPDX-License-Identifier: AGPL-3.0-or-later
"""A webhook's caller proves itself (plan 40; spec 2026-12-05 webhook auth): No, Token (plan 28), User and password
(Basic, a credential of the kind basic) or Signature (HMAC of the raw body with a credential of the kind secret)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from flowyard import definitions, webhook_auth
from flowyard.credentials import service
from tests._engine import definition, edge, fields, node
from tests.test_webhooks import deploy, runs


def credential(client, people, ids, kind, values):
    with client.app.state.database.session() as db:
        return service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                              name=f"Caller {kind}", type=kind, production=values, uat=values,
                              production_hosts="example.com", uat_hosts="example.com").id


def hooked(auth, slot=None, credential_id=None, **params):
    hook = node("w", "webhookTrigger", "Hook", {"path": "orders/new", "method": "POST", "respond": "immediately",
                                                "auth": auth, **params})
    if slot:
        hook["credentials"] = {slot: credential_id}
    return definition([hook, node("s", "set", "Set", fields(("seen", "1")), 200)], [edge("w", "s")])


def basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def test_basic_takes_only_its_user_and_password(world):
    client, people, ids = world
    made = credential(client, people, ids, "basic", {"user": "shop", "password": "pa:ss wörd"})
    deploy(client, people, ids, hooked("basic", "basic", made))
    for headers in ({}, basic("shop", "wrong"), basic("other", "pa:ss wörd"), {"Authorization": "Bearer pa:ss"},
                    {"Authorization": "Basic not-base64!"}):
        answer = client.post("/webhook/orders/new", json={}, headers=headers)
        assert (answer.status_code, answer.headers.get("www-authenticate")) == (401, 'Basic realm="Flowyard"'), headers
    assert runs(client) == []
    assert client.post("/webhook/orders/new", json={}, headers=basic("shop", "pa:ss wörd")).status_code == 202
    assert client.post("/webhook-uat/orders/new", json={}, headers=basic("shop", "pa:ss wörd")).status_code == 202
    assert len(runs(client)) == 2


def _signed(secret, body, digest="sha256", encoding="hex", prefix=""):
    mac = hmac.new(secret.encode(), body, getattr(hashlib, digest)).digest()
    return prefix + (mac.hex() if encoding == "hex" else base64.b64encode(mac).decode())


@pytest.mark.parametrize(("digest", "encoding", "prefix", "header"), [
    ("sha256", "hex", "sha256=", "X-Hub-Signature-256"), ("sha256", "base64", "", "X-Shopify-Hmac-Sha256"),
    ("sha1", "hex", "", "X-Signature"), ("sha512", "hex", "", "X-Signature-256")])
def test_a_signature_of_the_raw_body(world, digest, encoding, prefix, header):
    client, people, ids = world
    made = credential(client, people, ids, "secret", {"secret": "whsec_42"})
    deploy(client, people, ids, hooked("hmac", "signature", made, signature_header=header,
                                       signature_algorithm=digest, signature_encoding=encoding,
                                       signature_prefix=prefix))
    body = json.dumps({"order": 7, "name": "Žluťoučký"}).encode()
    right = _signed("whsec_42", body, digest, encoding, prefix)
    sent = {"Content-Type": "application/json"}
    for wrong in ({}, {header: _signed("other", body, digest, encoding, prefix)}, {header: right[:-2]},
                  {header: right + "00"}):
        answer = client.post("/webhook/orders/new", content=body, headers={**sent, **wrong})
        assert answer.status_code == 401, wrong
    answer = client.post("/webhook/orders/new", content=body, headers={**sent, header: right})
    assert answer.status_code == 202
    (run,) = runs(client)
    assert run.status == "queued"


def test_a_signature_checks_a_form_body_too(world):
    client, people, ids = world
    made = credential(client, people, ids, "secret", {"secret": "k"})
    deploy(client, people, ids, hooked("hmac", "signature", made))
    body = b"a=1&b=two"
    headers = {"Content-Type": "application/x-www-form-urlencoded", "X-Signature-256": _signed("k", body)}
    assert client.post("/webhook/orders/new", content=body, headers=headers).status_code == 202


def test_an_unreadable_credential_refuses(world):
    from flowyard.models import Credential

    client, people, ids = world
    made = credential(client, people, ids, "basic", {"user": "a", "password": "b"})
    deploy(client, people, ids, hooked("basic", "basic", made))
    assert client.post("/webhook/orders/new", json={}, headers=basic("a", "b")).status_code == 202
    with client.app.state.database.session() as db:
        db.delete(db.get(Credential, made))
    assert client.post("/webhook/orders/new", json={}, headers=basic("a", "b")).status_code == 503  # not its fault


def test_the_old_switch_still_means_a_token(world):
    from tests.test_webhook_tokens import GUARDED

    client, people, ids = world
    deploy(client, people, ids, GUARDED)
    assert client.post("/webhook/orders/new", json={}).status_code == 401


def test_basic_or_signature_without_a_credential_is_unfinished():
    for auth in ("basic", "hmac"):
        found, _warnings = definitions.check(hooked(auth), full=True)
        assert any(problem.node_id == "w" for problem in found), auth
    assert not definitions.check(hooked("token"), full=True)[0]
    assert not definitions.check(hooked("none"), full=True)[0]


def test_wrong_passwords_are_slowed_down(world, monkeypatch):
    """Audit of 24. 12.: a stranger tried a password as fast as the server answered (600 in 4 s)."""
    from flowyard.web import webhooks

    client, people, ids = world
    made = credential(client, people, ids, "basic", {"user": "a", "password": "b"})
    deploy(client, people, ids, hooked("basic", "basic", made))

    def call(user, password, address):
        monkeypatch.setattr(webhooks, "client_ip", lambda request: address)
        return client.post("/webhook/orders/new", json={}, headers=basic(user, password))

    assert [call("a", "b", "192.0.2.1").status_code for _ in range(15)] == [202] * 15  # right ones never count
    assert [call("a", f"x{number}", "192.0.2.1").status_code for number in range(12)] == [401] * 10 + [429] * 2
    assert call("a", "b", "192.0.2.1").headers["retry-after"] == "60"  # its address waits a minute
    assert call("a", "b", "192.0.2.2").status_code == 202


@pytest.mark.parametrize("odd", [["basic"], {"a": 1}, 7, None])
def test_an_odd_way_is_no_way_and_no_error(odd):
    """A save of such a step answered 500."""
    assert webhook_auth.method_of({"auth": odd}) == "none"
    assert webhook_auth.unfinished({"params": {"auth": odd}, "credentials": {}}) == []


def test_an_odd_unit_of_a_period_is_no_error():
    from flowyard.nodes.services import approval

    for odd in (["days"], {"a": 1}, None, "years"):
        assert approval.problems({"validity": True, "valid_for": 5, "valid_unit": odd}) == []
