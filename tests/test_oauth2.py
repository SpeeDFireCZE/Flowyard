# SPDX-License-Identifier: AGPL-3.0-or-later
"""A generic OAuth2 credential (plan 45; the owner chose it on 4. 12.): the authorization code
(Connect: the provider's page and back, PKCE, the tokens kept encrypted per environment, refreshed when they run
out) or client credentials (a token fetched when a run needs one); HTTP Request sends it as Bearer to its hosts."""
from __future__ import annotations

import base64
import hashlib
import re
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from flowyard.credentials import oauth2, service
from flowyard.models import OAuthToken, utcnow
from flowyard.net.client import Answer
from tests._engine import definition, edge, node
from tests._world import build, sign_in

VALUES = {"grant": "authorization_code", "authorization_url": "https://id.example.com/authorize",
          "token_url": "https://id.example.com/token", "client_id": "flowyard-app", "client_secret": "cl1ent-s3cret",
          "scope": "read write"}


class Provider:
    """A fake token endpoint: what it was asked, and the tokens it gives."""

    def __init__(self):
        self.asked, self.count = [], 0

    def __call__(self, method, url, **given):
        self.asked.append((url, dict(given["data"])))
        self.count += 1
        if given["data"].get("code") == "bad":
            return Answer(400, {}, {"error": "invalid_grant"})
        return Answer(200, {}, {"access_token": f"acc-{self.count}-token", "token_type": "Bearer", "expires_in": 3600,
                                **({"refresh_token": f"ref-{self.count}-token"} if given["data"]["grant_type"]
                                   != "client_credentials" else {})})


@pytest.fixture
def settings(settings):  # noqa: F811 - the provider sends people back to the address people use
    import dataclasses

    return dataclasses.replace(settings, public_origin="https://flow.example")


@pytest.fixture
def world(client, monkeypatch):
    provider = Provider()
    monkeypatch.setattr(oauth2, "_send", provider)
    people, ids = build(client.app.state.database)
    return client, people, ids, provider


def made(client, people, ids, **values):
    with client.app.state.database.session() as db:
        return service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                              name="Provider", type="oauth2", production={**VALUES, **values},
                              uat={**VALUES, **values}, production_hosts="api.example.com",
                              uat_hosts="api.example.com").id


def connect(client, credential_id, environment="production"):
    page = client.get(f"/credentials/{credential_id}").text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    return client.post(f"/credentials/{credential_id}/oauth2/connect", data={"csrf_token": csrf,
                                                                           "environment": environment})


def test_connect_goes_to_the_provider_and_back_with_the_tokens_kept_encrypted(world):
    client, people, ids, provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    gone = connect(client, credential_id)
    assert gone.status_code == 303
    target = urlsplit(gone.headers["location"])
    asked = parse_qs(target.query)
    assert f"{target.scheme}://{target.netloc}{target.path}" == VALUES["authorization_url"]
    assert asked["response_type"] == ["code"] and asked["client_id"] == ["flowyard-app"]
    assert asked["scope"] == ["read write"] and asked["code_challenge_method"] == ["S256"]
    assert asked["redirect_uri"][0].endswith("/credentials/oauth2/callback")
    back = client.get("/credentials/oauth2/callback", params={"state": asked["state"][0], "code": "good"})
    assert back.status_code == 303 and back.headers["location"].startswith(f"/credentials/{credential_id}")
    url, data = provider.asked[-1]
    assert url == VALUES["token_url"] and data["grant_type"] == "authorization_code" and data["code"] == "good"
    verifier = data["code_verifier"]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert asked["code_challenge"] == [challenge] and data["client_secret"] == "cl1ent-s3cret"
    with client.app.state.database.session() as db:
        kept = db.scalar(select(OAuthToken).where(OAuthToken.credential_id == credential_id))
        assert kept.environment == "production" and "acc-1-token" not in kept.access_token
    page = client.get(f"/credentials/{credential_id}").text
    assert "data-oauth-connected" in page and "acc-1-token" not in page


def test_a_state_of_another_person_or_altered_is_refused(world):
    client, people, ids, _provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    state = parse_qs(urlsplit(connect(client, credential_id).headers["location"]).query)["state"][0]
    sign_in(client, people["owner"])
    assert client.get("/credentials/oauth2/callback", params={"state": state, "code": "good"}).status_code == 400
    sign_in(client, people["mia"])
    assert client.get("/credentials/oauth2/callback", params={"state": state[:-4] + "AAAA", "code": "good"}
                      ).status_code == 400
    refused = client.get("/credentials/oauth2/callback", params={"state": state, "code": "bad"})
    assert refused.status_code == 303 and "oauth" in refused.headers["location"]


def test_a_run_sends_the_token_and_refreshes_it_when_it_runs_out(world):
    client, people, ids, provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    state = parse_qs(urlsplit(connect(client, credential_id, "uat").headers["location"]).query)["state"][0]
    client.get("/credentials/oauth2/callback", params={"state": state, "code": "good"})
    with client.app.state.database.session() as db:
        credential = db.get(oauth2.Credential, credential_id)
        values = {**VALUES}
        assert oauth2.access_token(db, client.app.state.secret_box, credential, values, "uat") == "acc-1-token"
        kept = db.scalar(select(OAuthToken).where(OAuthToken.credential_id == credential_id))
        kept.expires_at = utcnow() - timedelta(seconds=1)
        db.flush()
        assert oauth2.access_token(db, client.app.state.secret_box, credential, values, "uat") == "acc-2-token"
    assert provider.asked[-1][1]["grant_type"] == "refresh_token" and provider.asked[-1][1]["refresh_token"] == \
        "ref-1-token"


def test_client_credentials_need_no_connect(world):
    client, people, ids, provider = world
    credential_id = made(client, people, ids, grant="client_credentials", authorization_url="")
    with client.app.state.database.session() as db:
        credential = db.get(oauth2.Credential, credential_id)
        token = oauth2.access_token(db, client.app.state.secret_box, credential,
                                    {**VALUES, "grant": "client_credentials"}, "production")
    assert token == "acc-1-token" and provider.asked[-1][1]["grant_type"] == "client_credentials"
    assert provider.asked[-1][1]["scope"] == "read write"


def test_not_connected_says_so_in_words(world):
    from flowyard.engine import StepFailed

    client, people, ids, _provider = world
    credential_id = made(client, people, ids)
    with client.app.state.database.session() as db, pytest.raises(StepFailed) as failed:
        oauth2.access_token(db, client.app.state.secret_box, db.get(oauth2.Credential, credential_id), VALUES,
                            "production")
    assert failed.value.message == oauth2.NOT_CONNECTED


def test_http_request_sends_it_as_bearer(world, monkeypatch):
    from flowyard.engine import walk
    from flowyard.credentials.runtime import Values
    from tests._engine import context

    sent = []

    def fake(method, url, **given):
        sent.append(dict(given["headers"]))
        return Answer(200, {}, {"ok": True})

    from flowyard.nodes import steps

    monkeypatch.setattr(steps.http, "send", fake)
    values = Values({**VALUES, "access_token": "acc-9-token"}, ["api.example.com"], "oauth2", "Provider", "uat")
    flow = definition([node("m", "manualTrigger", "Start"),
                       {**node("h", "httpRequest", "Call", {"url": "https://api.example.com/me"}, 200),
                        "credentials": {"auth": 1}}], [edge("m", "h")])
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}],
                       context=context(credential=lambda _id: values), on_step=lambda _record: None)
    assert outcome.status == "success" and sent[0]["Authorization"] == "Bearer acc-9-token"
