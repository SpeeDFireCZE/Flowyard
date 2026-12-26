# SPDX-License-Identifier: AGPL-3.0-or-later
"""A generic OAuth2 credential (plan 45; the owner chose it on 4. 12.): the authorization code
(Connect: the provider's page and back, PKCE, the tokens kept encrypted per environment, refreshed when they run
out) or client credentials (a token fetched when a run needs one); HTTP Request sends it as Bearer to its hosts."""
from __future__ import annotations

import base64
import hashlib
import html
import re
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from flowyard.credentials import oauth2, service
from flowyard.credentials.runtime import Values
from flowyard.engine import StepFailed
from flowyard.models import OAuthToken, utcnow
from flowyard.net import guard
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
    monkeypatch.setattr(oauth2.http, "send", provider)
    people, ids = build(client.app.state.database)
    return client, people, ids, provider


def made(client, people, ids, **values):
    with client.app.state.database.session() as db:
        return service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                              name="Provider", type="oauth2", production={**VALUES, **values},
                              uat={**VALUES, **values}, production_hosts="api.example.com",
                              uat_hosts="api.example.com").id


def connect(client, credential_id, environment="production"):
    """Connect pressed: the provider's address the page that comes goes on to."""
    page = client.get(f"/credentials/{credential_id}").text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    gone = client.post(f"/credentials/{credential_id}/oauth2/connect", data={"csrf_token": csrf, "environment": environment})
    # never a redirect: the page's form-action 'self' stops one of a form to another site in Chromium
    assert gone.status_code == 200, gone.text
    address = html.unescape(re.search(r'<meta http-equiv="refresh" content="0; url=([^"]+)">', gone.text).group(1))
    assert html.unescape(re.search(r'href="([^"]+)" data-going-on', gone.text).group(1)) == address
    return address


def state_of(address):
    return parse_qs(urlsplit(address).query)["state"][0]


def token(client, credential_id, environment, **values):
    given = Values({**VALUES, **values}, ["api.example.com"], "oauth2", "Provider", environment)
    return oauth2.access_token(client.app.state.database, client.app.state.secret_box, credential_id, given)


def test_connect_goes_to_the_provider_and_back_with_the_tokens_kept_encrypted(world):
    client, people, ids, provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    target = urlsplit(connect(client, credential_id))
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
    state = state_of(connect(client, credential_id))
    sign_in(client, people["owner"])
    assert client.get("/credentials/oauth2/callback", params={"state": state, "code": "good"}).status_code == 400
    sign_in(client, people["mia"])
    assert client.get("/credentials/oauth2/callback", params={"state": state[:-4] + "AAAA", "code": "good"}
                      ).status_code == 400
    refused = client.get("/credentials/oauth2/callback", params={"state": state, "code": "bad"})
    assert refused.status_code == 422 and "gave no token: invalid_grant" in refused.text


def test_a_run_sends_the_token_and_refreshes_it_when_it_runs_out(world):
    client, people, ids, provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    client.get("/credentials/oauth2/callback", params={"state": state_of(connect(client, credential_id, "uat")),
                                                       "code": "good"})
    assert token(client, credential_id, "uat") == "acc-1-token"
    with client.app.state.database.session() as db:
        db.scalar(select(OAuthToken).where(OAuthToken.credential_id == credential_id)).expires_at = \
            utcnow() - timedelta(seconds=1)
    assert token(client, credential_id, "uat") == "acc-2-token"
    assert provider.asked[-1][1]["grant_type"] == "refresh_token" and provider.asked[-1][1]["refresh_token"] == \
        "ref-1-token"


def test_client_credentials_need_no_connect(world):
    client, people, ids, provider = world
    credential_id = made(client, people, ids, grant="client_credentials", authorization_url="")
    assert token(client, credential_id, "production", grant="client_credentials") == "acc-1-token"
    assert provider.asked[-1][1]["grant_type"] == "client_credentials" and provider.asked[-1][1]["scope"] == "read write"


def test_not_connected_says_so_in_words(world):
    client, people, ids, _provider = world
    with pytest.raises(StepFailed) as failed:
        token(client, made(client, people, ids), "production")
    assert failed.value.message == oauth2.NOT_CONNECTED


def test_http_request_sends_it_as_bearer(world, monkeypatch):
    from flowyard.engine import walk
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


# --- the audit of 24. 12. 2026 (area A8) ------------------------------------------------------------------------------

def kept(client, credential_id, environment="production"):
    with client.app.state.database.session() as db:
        row = db.scalar(select(OAuthToken).where(OAuthToken.credential_id == credential_id,
                                                 OAuthToken.environment == environment))
        box = client.app.state.secret_box
        return row and {"refresh": row.refresh_token and box.decrypt(row.refresh_token), "expires": row.expires_at}


def end(client, credential_id):
    """The kept access token ran out."""
    with client.app.state.database.session() as db:
        for row in db.scalars(select(OAuthToken).where(OAuthToken.credential_id == credential_id)):
            row.expires_at = utcnow() - timedelta(seconds=1)


def come_back(client, credential_id, environment="production", code="good"):
    return client.get("/credentials/oauth2/callback", params={
        "state": state_of(connect(client, credential_id, environment)), "code": code})


def test_a_state_comes_back_once(world):
    """A dozen of them at once asked the provider a dozen times, each holding a thread and a connection."""
    client, people, ids, provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    state = state_of(connect(client, credential_id))
    answers = [client.get("/credentials/oauth2/callback", params={"state": state, "code": "good"}).status_code
               for _again in range(3)]
    assert answers == [303, 400, 400] and provider.count == 1


def test_uat_that_uses_production_s_values_uses_its_connection(world):
    """Connect for UAT said "Connected" and every run of UAT "not connected yet": the tokens were kept where no run
    looks."""
    client, people, ids, _provider = world
    with client.app.state.database.session() as db:
        credential_id = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                                       name="Provider", type="oauth2", production=VALUES, uat_uses_production=True,
                                       production_hosts="api.example.com").id
    sign_in(client, people["mia"])
    page = client.get(f"/credentials/{credential_id}").text
    assert "data-oauth-of-production" in page and 'data-oauth-connect="uat"' not in page
    assert come_back(client, credential_id, "uat").status_code == 303  # a page open from before
    assert token(client, credential_id, "production") == "acc-1-token" and kept(client, credential_id, "uat") is None


def test_connected_anew_nothing_of_the_former_account_stays(world, monkeypatch):
    client, people, ids, provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    come_back(client, credential_id)
    assert kept(client, credential_id)["refresh"] == "ref-1-token"
    monkeypatch.setattr(oauth2.http, "send", lambda *args, **given: Answer(200, {}, {"access_token": "other-account",
                                                                                      "expires_in": 60}))
    come_back(client, credential_id)
    assert kept(client, credential_id)["refresh"] is None
    end(client, credential_id)
    with pytest.raises(StepFailed) as failed:
        token(client, credential_id, "production")
    assert failed.value.message == oauth2.NOT_CONNECTED and provider.count == 1
    page = client.get(f"/credentials/{credential_id}").text
    assert 'data-oauth-ended="production"' in page and "connect it again" in page


def test_a_renewal_that_brings_no_refresh_token_goes_on_with_the_one_there_is(world, monkeypatch):
    client, people, ids, _provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    come_back(client, credential_id)
    end(client, credential_id)
    monkeypatch.setattr(oauth2.http, "send", lambda *args, **given: Answer(200, {}, {"access_token": "renewed"}))
    assert token(client, credential_id, "production") == "renewed" and kept(client, credential_id)["refresh"] == "ref-1-token"


def test_a_token_the_database_does_not_take_at_once_is_not_lost(world, monkeypatch):
    """A refresh token is often good for one use: with the answer lost, the credential was dead."""
    from sqlalchemy.exc import OperationalError

    client, people, ids, _provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    come_back(client, credential_id)
    end(client, credential_id)
    real, refused = oauth2._row, []

    def locked(db, *given):
        if len(refused) == 1:  # the first look reads, the second is the writing
            refused.append(2)
            raise OperationalError("UPDATE", {}, Exception("database is locked"))
        refused.append(1)
        return real(db, *given)

    monkeypatch.setattr(oauth2, "_row", locked)
    monkeypatch.setattr("flowyard.db.comes_back", lambda _error: True)
    assert token(client, credential_id, "production") == "acc-2-token"
    assert kept(client, credential_id)["refresh"] == "ref-2-token" and 2 in refused


@pytest.mark.parametrize("grant", ["authorization_code", "client_credentials"])
def test_a_provider_s_words_never_repeat_what_was_sent(world, monkeypatch, grant):
    client, people, ids, _provider = world
    credential_id = made(client, people, ids, grant=grant)
    sign_in(client, people["mia"])
    if grant == "authorization_code":
        come_back(client, credential_id)
        end(client, credential_id)
    monkeypatch.setattr(oauth2.http, "send", lambda *args, **given: Answer(400, {}, {
        "error": "invalid_grant", "error_description": f"no: {sorted(given['data'].values())}"}))
    with pytest.raises(StepFailed) as failed:
        token(client, credential_id, "production", grant=grant)
    said = failed.value.words()
    assert "no:" in said and "••••" in said and "cl1ent-s3cret" not in said and "ref-1-token" not in said


@pytest.mark.parametrize(("given", "seconds"), [
    ("600", 600), (3599.5, 3599), (10**18, oauth2.LONGEST), (1e300, oauth2.LONGEST), (None, 3600), ("soon", 3600), (0, 3600),
    (-5, 3600), ([], 3600)])
def test_an_odd_lifetime_of_a_token_is_taken_as_well_as_it_can_be(given, seconds):
    assert oauth2.lifetime({"expires_in": given}) == timedelta(seconds=seconds)


def test_a_change_of_its_settings_ends_the_connection_another_value_does_not(world):
    client, people, ids, _provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    come_back(client, credential_id)
    come_back(client, credential_id, "uat")

    def change(**values):
        with client.app.state.database.session() as db:
            service.update(db, people["mia"], client.app.state.secret_box, credential_id, production=values)

    change(client_secret="another-s3cret")
    assert kept(client, credential_id) is not None
    change(scope="read")
    page = client.get(f"/credentials/{credential_id}").text
    assert kept(client, credential_id) is None and 'data-oauth-connected="production"' not in page
    assert kept(client, credential_id, "uat") is not None


def test_why_a_connect_did_not_work_is_said_on_the_page_and_in_the_log(world, monkeypatch, caplog):
    from flowyard.net.client import RequestFailed

    client, people, ids, _provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])

    def blocked(*_args, **_given):
        raise RequestFailed("blocked", refused_said=guard.BLOCKED, host="id.example.com", reason_label=guard.PRIVATE,
                            entry="id.example.com:443")

    monkeypatch.setattr(oauth2.http, "send", blocked)
    refused = come_back(client, credential_id)
    assert refused.status_code == 422 and "id.example.com is an address of a private network" in refused.text
    assert "id.example.com is an address of a private network" in caplog.text
    denied = client.get("/credentials/oauth2/callback", params={
        "state": state_of(connect(client, credential_id)), "error": "access_denied", "error_description": "You said <no>"})
    assert denied.status_code == 422 and "You said &lt;no&gt;" in denied.text


def test_nothing_of_the_database_is_held_while_a_provider_is_asked(world, monkeypatch):
    client, people, ids, provider = world
    credential_id = made(client, people, ids)
    sign_in(client, people["mia"])
    held = []

    def asked(*args, **given):
        held.append(client.app.state.database.engine.pool.checkedout())
        return provider(*args, **given)

    monkeypatch.setattr(oauth2.http, "send", asked)
    come_back(client, credential_id)
    end(client, credential_id)
    token(client, credential_id, "production")
    assert held == [0, 0]


def test_a_person_asks_a_few_other_servers_at_once(client):
    from flowyard.web.asking import ALL, EACH, Asking

    asking = Asking()
    assert [asking.begin(1) for _one in range(EACH + 1)] == [True] * EACH + [False]
    assert [asking.begin(person) for person in range(2, 2 + ALL - EACH + 1)] == [True] * (ALL - EACH) + [False]
    asking.end(1)
    assert asking.begin(1) and not asking.begin(1)
    people, _ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    for _one in range(EACH):
        client.app.state.asking.begin(people["mia"].id)
    page = client.get("/credentials/secrets?store=1&project=1")
    assert page.status_code == 429 and "Too many questions to other servers at once" in page.text
    lookup = client.get("/api/v1/lookups?workflow=1&type=ai&param=model&credential=1")
    assert lookup.status_code == 429 and "at once" in lookup.json()["problems"][0]["message"]
    for _one in range(EACH):
        client.app.state.asking.end(people["mia"].id)
    assert client.get("/credentials/secrets?store=1&project=1").status_code == 404
