# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in through an OpenID Connect provider (flowyard.auth.oidc, web/auth_oidc.py; design of
sign-in through LDAP and OpenID Connect, S2, S3, S12, Review Focus 1 and 4; plan 05, Task 4), against
the fake provider of tests/fake_idp.py:
- the whole way: the code flow with PKCE (S256), the account found or made by external.sign_in, a
  session, back to the page the person came from (never outside Flowyard);
- the state is taken once, from this browser's memory only: a forged, replayed or expired one, or a
  callback of another provider, signs nobody in;
- a token of another audience or issuer, expired, from the future, of another nonce, or with a forged
  signature is refused; a key the provider rotated in is fetched;
- email_verified comes from userinfo when the token has none;
- an unknown or turned-off provider is 404 at the start; a provider that does not answer gives the
  general sentence at once."""
from __future__ import annotations

import time
from urllib.parse import urlsplit

import pytest
from sqlalchemy import select

from flowyard import accounts, groups
from flowyard.auth import checks, oidc
from flowyard.models import AuditEvent, GroupMember, OidcProvider, User
from tests.fake_idp import CLIENT_ID, CLIENT_SECRET, ISSUER, FakeIdP, query

ORIGIN = "https://flowyard.example.com"
NOT_SIGNED_IN = "Signing in through the provider did not work. Try again, or ask an admin."


@pytest.fixture
def idp(monkeypatch):
    fake = FakeIdP()
    monkeypatch.setattr(oidc, "TRANSPORT", fake.transport())
    oidc.forget_cache()
    yield fake
    oidc.forget_cache()


@pytest.fixture
def site(make_client):
    """Flowyard at ORIGIN with its admin, the group Ops and the provider Staff SSO: on, the domain
    example.com allowed, the claim "ops" mapped to Ops."""
    client = make_client(public_origin=ORIGIN, base_url=ORIGIN)
    with client.app.state.database.session() as db:
        admin = accounts.create_first_admin(db, email="olivia@example.com", name="Olivia", password="password-of-olivia-1",
                                            language=None)
        ops = groups.create(db, admin, name="Ops", description="", may_have_api_keys=False)
        provider = OidcProvider(name="Staff SSO", issuer=ISSUER, client_id=CLIENT_ID, enabled=True,
                                client_secret=client.app.state.secret_box.encrypt(CLIENT_SECRET),
                                allowed_domains=["example.com"], mappings=[{"claim": "ops", "group_id": ops.id}])
        db.add(provider)
        db.flush()
        found = {"provider": provider.id, "ops": ops.id}
    return client, found


def go(client, idp, provider_id, *, next="/", **person):  # noqa: A002
    """Start, sign in at the provider, come back: (the callback's answer, the authorization URL)."""
    started = client.get(f"/auth/oidc/{provider_id}/start", params={"next": next})
    assert started.status_code == 302, started.text[:300]
    url = started.headers["location"]
    code = idp.authorize(url, **person)
    return client.get(f"/auth/oidc/{provider_id}/callback", params={"code": code, "state": query(url)["state"]}), url


def accounts_from(client):
    with client.app.state.database.session() as db:
        return [(user.email, user.external_id) for user in db.scalars(select(User).where(User.auth_source == "oidc"))]


def refused_with_the_general_sentence(answer) -> bool:
    return answer.status_code == 401 and NOT_SIGNED_IN in answer.text and "flowyard_session" not in answer.cookies


def test_a_person_of_the_provider_signs_in_and_goes_back_where_they_came_from(site, idp):
    client, found = site
    answer, url = go(client, idp, found["provider"], next="/projects", groups=["ops"])
    assert answer.status_code == 303 and answer.headers["location"] == "/projects"
    assert client.get("/api/v1/me").json()["email"] == "nora@example.com"
    assert accounts_from(client) == [("nora@example.com", f"{ISSUER}|s-1")]
    with client.app.state.database.session() as db:
        nora = db.scalar(select(User).where(User.email == "nora@example.com"))
        assert db.scalar(select(GroupMember.group_id).where(GroupMember.user_id == nora.id)) == found["ops"]
    params = query(url)
    assert params["redirect_uri"] == f"{ORIGIN}/auth/oidc/{found['provider']}/callback"
    assert params["code_challenge_method"] == "S256" and params["scope"].split()[0] == "openid"
    verifier = idp.token_bodies[0]["code_verifier"][0]
    assert len(verifier) >= 43 and params["code_challenge"] != verifier


def test_a_page_outside_flowyard_is_no_way_back(site, idp):
    client, found = site
    answer, _ = go(client, idp, found["provider"], next="https://evil.example/steal")
    assert answer.headers["location"] == "/"


def test_a_forged_state_signs_nobody_in(site, idp):
    client, found = site
    started = client.get(f"/auth/oidc/{found['provider']}/start")
    code = idp.authorize(started.headers["location"])
    assert refused_with_the_general_sentence(
        client.get(f"/auth/oidc/{found['provider']}/callback", params={"code": code, "state": "forged"}))
    assert accounts_from(client) == []


def test_a_state_is_taken_once(site, idp):
    client, found = site
    started = client.get(f"/auth/oidc/{found['provider']}/start")
    url = started.headers["location"]
    code = idp.authorize(url)
    params = {"code": code, "state": query(url)["state"]}
    cookie = client.cookies.get("flowyard_oidc")
    assert client.get(f"/auth/oidc/{found['provider']}/callback", params=params).status_code == 303
    client.cookies.set("flowyard_oidc", cookie, domain="flowyard.example.com", path="/auth/oidc/")
    assert refused_with_the_general_sentence(client.get(f"/auth/oidc/{found['provider']}/callback", params=params))


def test_an_old_state_or_another_browser_signs_nobody_in(site, idp, make_client, monkeypatch):
    client, found = site
    started = client.get(f"/auth/oidc/{found['provider']}/start")
    url = started.headers["location"]
    params = {"code": idp.authorize(url), "state": query(url)["state"]}
    other = make_client(public_origin=ORIGIN, base_url=ORIGIN)
    other.app.state.database = client.app.state.database
    assert refused_with_the_general_sentence(other.get(f"/auth/oidc/{found['provider']}/callback", params=params))
    later = time.monotonic() + oidc.LOGIN_LIFETIME + 1
    monkeypatch.setattr(oidc, "now", lambda: later)
    assert refused_with_the_general_sentence(client.get(f"/auth/oidc/{found['provider']}/callback", params=params))
    assert accounts_from(client) == []


def test_a_callback_of_another_provider_signs_nobody_in(site, idp):
    client, found = site
    started = client.get(f"/auth/oidc/{found['provider']}/start")
    url = started.headers["location"]
    params = {"code": idp.authorize(url), "state": query(url)["state"]}
    assert refused_with_the_general_sentence(client.get(f"/auth/oidc/{found['provider'] + 1}/callback", params=params))


@pytest.mark.parametrize("changes", [{"aud": "someone-else"}, {"iss": "https://other.example.test"},
                                     {"exp": int(time.time()) - 3600}, {"iat": int(time.time()) + 3600},
                                     {"nonce": "another"}, {"_forged": True}, {"aud": [CLIENT_ID, "other"]}])
def test_a_token_not_to_be_trusted_signs_nobody_in(site, idp, changes):
    client, found = site
    idp.token_changes = dict(changes)
    answer, _ = go(client, idp, found["provider"])
    assert refused_with_the_general_sentence(answer)
    assert accounts_from(client) == []


def test_a_key_the_provider_rotated_in_is_fetched(site, idp):
    client, found = site
    assert go(client, idp, found["provider"])[0].status_code == 303
    idp.rotate()
    client.cookies.clear()
    assert go(client, idp, found["provider"], subject="s-2", email="otto@example.com", name="Otto")[0].status_code == 303
    assert idp.requests.count("GET /realms/staff/jwks") == 2


def test_email_verified_comes_from_userinfo_when_the_token_has_none(site, idp):
    client, found = site
    answer, _ = go(client, idp, found["provider"], email_verified=None)
    assert refused_with_the_general_sentence(answer)  # unverified: no account (S12)
    idp.userinfo = {"sub": "s-1", "email": "nora@example.com", "email_verified": True}
    answer, _ = go(client, idp, found["provider"], email_verified=None)
    assert answer.status_code == 303 and accounts_from(client) == [("nora@example.com", f"{ISSUER}|s-1")]
    idp.userinfo = {"sub": "somebody-else", "email_verified": True}
    client.cookies.clear()
    answer, _ = go(client, idp, found["provider"], subject="s-3", email="ines@example.com", email_verified=None)
    assert refused_with_the_general_sentence(answer)  # userinfo of another subject counts for nothing


def test_a_person_the_rules_refuse_signs_nobody_in_and_is_audited(site, idp):
    client, found = site
    answer, _ = go(client, idp, found["provider"], email="nora@elsewhere.org")
    assert refused_with_the_general_sentence(answer)
    with client.app.state.database.session() as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.action == "user.sign_in_refused")).all()
        assert [event.details["reason"] for event in events] == ["not_allowed"]


def test_an_unknown_or_turned_off_provider_is_not_found(site, idp):
    client, found = site
    assert client.get(f"/auth/oidc/{found['provider'] + 7}/start").status_code == 404
    with client.app.state.database.session() as db:
        db.get(OidcProvider, found["provider"]).enabled = False
    assert client.get(f"/auth/oidc/{found['provider']}/start").status_code == 404


def test_a_provider_that_does_not_answer_gives_the_general_sentence_at_once(site, idp):
    client, found = site
    idp.down = True
    started = time.monotonic()
    answer = client.get(f"/auth/oidc/{found['provider']}/start")
    assert refused_with_the_general_sentence(answer) and time.monotonic() - started < oidc.TIMEOUT
    assert oidc._client().timeout.connect == oidc.TIMEOUT == 5  # noqa: SLF001 - the limit is the point


def test_without_a_public_address_no_provider_starts(make_client, idp, caplog):
    client = make_client()
    with client.app.state.database.session() as db:
        accounts.create_first_admin(db, email="olivia@example.com", name="Olivia", password="password-of-olivia-1",
                                    language=None)
        provider = OidcProvider(name="Staff SSO", issuer=ISSUER, client_id=CLIENT_ID, enabled=True)
        db.add(provider)
        db.flush()
        provider_id = provider.id
    with caplog.at_level("WARNING", logger="flowyard.web.auth_oidc"):
        assert refused_with_the_general_sentence(client.get(f"/auth/oidc/{provider_id}/start"))
    assert any("FLOWYARD_PUBLIC_URL" in record.getMessage() for record in caplog.records)


# --- the review of plan 05 ------------------------------------------------------------------------------

def test_a_state_that_is_not_ascii_is_a_failed_sign_in_not_an_error(site, idp):
    """M1: secrets.compare_digest raised TypeError for non-ASCII text."""
    client, found = site
    started = client.get(f"/auth/oidc/{found['provider']}/start")
    code = idp.authorize(started.headers["location"])
    assert refused_with_the_general_sentence(
        client.get(f"/auth/oidc/{found['provider']}/callback", params={"code": code, "state": "stav-č"}))


def test_a_provider_that_is_down_is_asked_again_only_after_a_while(site, idp):
    """M6: every start asked a provider that does not answer, holding a worker for up to 5 s each."""
    client, found = site
    idp.down = True
    for _ in range(5):
        client.get(f"/auth/oidc/{found['provider']}/start")
    assert len(idp.requests) == 1


def test_discovered_endpoints_must_be_https_too(site, idp, monkeypatch):
    """M7: an http token endpoint would get the client secret and the code in clear."""
    client, found = site
    real = idp.metadata
    monkeypatch.setattr(idp, "metadata", lambda: {**real(), "token_endpoint": "http://idp.example.test/token"})
    assert refused_with_the_general_sentence(client.get(f"/auth/oidc/{found['provider']}/start"))


def test_a_client_secret_with_reserved_characters_is_encoded(site, idp, monkeypatch):
    """M8: client_secret_basic is form-urlencoded (RFC 6749 2.3.1)."""
    import tests.fake_idp as fake

    client, found = site
    secret = "s%e+c:r t/"
    monkeypatch.setattr(fake, "CLIENT_SECRET", secret)
    with client.app.state.database.session() as db:
        db.get(OidcProvider, found["provider"]).client_secret = client.app.state.secret_box.encrypt(secret)
    answer, _ = go(client, idp, found["provider"])
    assert answer.status_code == 303


def test_a_failed_sign_in_keeps_the_page_to_go_back_to(site, idp):
    """M9: the page after a failure forgot ?next=."""
    client, found = site
    idp.token_changes = {"aud": "someone-else"}
    answer, _ = go(client, idp, found["provider"], next="/projects")
    assert refused_with_the_general_sentence(answer) and 'name="next" value="/projects"' in answer.text


def test_the_sign_in_page_hands_the_address_on_as_a_hint(site, idp):
    """One sign-in form (plan 15): the provider gets the typed address, so it need not be typed again."""
    client, found = site
    started = client.get(f"/auth/oidc/{found['provider']}/start", params={"next": "/", "login_hint": "kim@example.com"})
    assert started.status_code == 302 and query(started.headers["location"])["login_hint"] == "kim@example.com"
    plain = client.get(f"/auth/oidc/{found['provider']}/start")
    assert "login_hint" not in query(plain.headers["location"])


# --- an internal address (the owner, 3. 12.: Keycloak behind Traefik in the same Kubernetes, inside only http) ---

INTERNAL = "http://keycloak.auth.svc:8080"


def _through_the_cluster(site, idp, monkeypatch, *, internal=INTERNAL):
    """The provider reached through `internal`; what each request went to, with its Host and X-Forwarded-Proto."""
    import httpx

    client, found = site
    with client.app.state.database.session() as db:
        db.get(OidcProvider, found["provider"]).internal_url = internal
    seen = []

    def handle(request):
        seen.append((request.method, f"{request.url.scheme}://{request.url.netloc.decode()}", request.headers.get("host"),
                     request.headers.get("x-forwarded-proto"), request.headers.get("x-forwarded-host")))
        return idp.handle(request)

    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(handle))
    oidc.forget_cache()
    return client, found, seen


def test_through_an_internal_address_the_server_calls_go_inside_and_the_browser_outside(site, idp, monkeypatch):
    client, found, seen = _through_the_cluster(site, idp, monkeypatch)
    answer, url = go(client, idp, found["provider"])
    assert answer.status_code == 303, answer.text[:300]
    assert url.startswith(ISSUER + "/authorize?")  # the browser goes to the public address
    assert seen and all(one[1:] == (INTERNAL, "idp.example.test", "https", "idp.example.test") for one in seen), seen
    assert {one[0] for one in seen} == {"GET", "POST"}  # the discovery, the keys and the token


def test_an_endpoint_the_provider_names_at_its_internal_address_is_taken_as_it_is(site, idp, monkeypatch):
    """Keycloak with hostname-backchannel-dynamic names the token endpoint at the address it was asked at."""
    client, found, seen = _through_the_cluster(site, idp, monkeypatch)
    real = idp.metadata
    monkeypatch.setattr(idp, "metadata", lambda: {**real(), "token_endpoint": f"{INTERNAL}/realms/staff/token"})
    answer, _url = go(client, idp, found["provider"])
    assert answer.status_code == 303
    assert ("POST", INTERNAL, "idp.example.test", "https", "idp.example.test") in seen


@pytest.mark.parametrize("endpoint", ["token_endpoint", "authorization_endpoint"])
def test_an_internal_address_lets_no_other_http_through(site, idp, monkeypatch, endpoint):
    """http only to the internal address, and the browser's page never at it."""
    client, found, _seen = _through_the_cluster(site, idp, monkeypatch)
    real = idp.metadata
    other = "http://other.example.test/token" if endpoint == "token_endpoint" else f"{INTERNAL}/realms/staff/authorize"
    monkeypatch.setattr(idp, "metadata", lambda: {**real(), endpoint: other})
    assert refused_with_the_general_sentence(client.get(f"/auth/oidc/{found['provider']}/start"))


@pytest.mark.parametrize(("internal", "ok"), [
    ("http://keycloak.auth.svc:8080", True), ("https://keycloak.auth.svc", True), ("http://10.0.0.7", True),
    ("http://keycloak.auth.svc:8080/", True), ("http://keycloak.auth.svc:8080/realms/staff", True),  # a path (plan 68)
    ("ftp://keycloak", False), ("http://user@keycloak", False),
    ("http://keycloak?x=1", False), ("keycloak:8080", False),
])
def test_the_internal_address_is_a_server_and_its_port(database, internal, ok):
    from flowyard.auth import settings as sign_in
    from flowyard.projects import Invalid as Refused
    from tests.test_instance_mail import BOX

    with database.session() as db:
        admin = accounts.create_first_admin(db, email="olivia@example.com", name="Olivia",
                                            password="password-of-olivia-1", language=None)
        changes = {"name": "Keycloak", "issuer": ISSUER, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                   "internal_url": internal}
        if ok:
            saved = sign_in.save_provider(db, admin, None, changes, box=BOX, public_origin=ORIGIN, ip=None)
            server = urlsplit(internal)
            assert saved.internal_url == f"{server.scheme}://{server.netloc}"  # the server and its port; no path kept
            return
        with pytest.raises(Refused) as refused:
            sign_in.save_provider(db, admin, None, changes, box=BOX, public_origin=ORIGIN, ip=None)
        assert [problem.field for problem in refused.value.problems] == ["internal_url"]


def test_a_new_internal_address_asks_for_the_client_secret_again(database):
    """As a new issuer (S11): the stored secret goes only where it was entered for."""
    from flowyard.auth import settings as sign_in
    from flowyard.projects import Invalid as Refused
    from tests.test_instance_mail import BOX

    with database.session() as db:
        admin = accounts.create_first_admin(db, email="olivia@example.com", name="Olivia",
                                            password="password-of-olivia-1", language=None)
        made = sign_in.save_provider(db, admin, None, {"name": "Keycloak", "issuer": ISSUER, "client_id": CLIENT_ID,
                                                       "client_secret": CLIENT_SECRET}, box=BOX, public_origin=ORIGIN,
                                     ip=None)
        with pytest.raises(Refused) as refused:
            sign_in.save_provider(db, admin, made.id, {"internal_url": "http://elsewhere.example"}, box=BOX,
                                  public_origin=ORIGIN, ip=None)
        assert [problem.field for problem in refused.value.problems] == ["client_secret"]
        cleared = sign_in.save_provider(db, admin, made.id, {"internal_url": ""}, box=BOX, public_origin=ORIGIN, ip=None)
        assert cleared.internal_url is None


def test_the_provider_form_takes_the_internal_address_only_ticked(site):
    from tests._world import sign_in
    from tests.conftest import form_token

    client, found = site
    with client.app.state.database.session() as db:
        sign_in(client, db.scalar(select(User).where(User.email == "olivia@example.com")))
    page = "/settings?section=sign-in"
    form = {"name": "Staff SSO", "issuer": ISSUER, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "scopes": "openid email profile", "groups_claim": "groups", "allowed_domains": "example.com",
            "required_groups": "", "mappings": "ops → Ops", "internal_url": INTERNAL}
    for ticked, kept in ((False, None), (True, INTERNAL)):
        answer = client.post(f"/settings/sign-in/providers/{found['provider']}", data={
            "csrf_token": form_token(client, page), **form, **({"use_internal": "1"} if ticked else {})})
        assert answer.status_code == 303, answer.text[:500]
        with client.app.state.database.session() as db:
            assert db.get(OidcProvider, found["provider"]).internal_url == kept
    shown = client.get(page).text
    assert f'value="{INTERNAL}"' in shown and 'name="use_internal" value="1" checked' in shown


def test_an_endpoint_with_the_scheme_s_own_port_is_the_issuer_s_too(site, idp, monkeypatch):
    """Review of 3. 12., 5: https://idp:443/… is the issuer's address, so it goes inside as well."""
    client, found, seen = _through_the_cluster(site, idp, monkeypatch)
    real = idp.metadata
    monkeypatch.setattr(idp, "metadata", lambda: {**real(), "token_endpoint": "https://idp.example.test:443/realms/staff/token"})
    answer, _url = go(client, idp, found["provider"])
    assert answer.status_code == 303 and ("POST", INTERNAL, "idp.example.test", "https", "idp.example.test") in seen


# --- only the internal address: the issuer found at the provider (plan 68; the owner, 8. 12.) -----------------------

def _save_keycloak(db, **changes):
    """A new provider saved by an admin with only the internal address with its path given (and `changes`)."""
    from flowyard.auth import settings as sign_in
    from tests.test_instance_mail import BOX

    admin = accounts.create_first_admin(db, email="olivia@example.com", name="Olivia", password="password-of-olivia-1",
                                        language=None)
    changes = {"name": "Keycloak", "issuer": "", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
               "internal_url": INTERNAL + "/realms/staff", **changes}
    return sign_in.save_provider(db, admin, None, changes, box=BOX, public_origin=ORIGIN, ip=None)


def test_with_only_an_internal_address_the_issuer_is_found(database, idp):
    with database.session() as db:
        saved = _save_keycloak(db)
        assert (saved.issuer, saved.internal_url) == (ISSUER, INTERNAL)
    assert idp.requests == ["GET /realms/staff/.well-known/openid-configuration"]


def test_a_provider_that_names_itself_inside_is_refused_with_advice(database, monkeypatch):  # Review Focus 4
    from flowyard.projects import Invalid as Refused

    inside = FakeIdP(issuer=INTERNAL + "/realms/staff")
    monkeypatch.setattr(oidc, "TRANSPORT", inside.transport())
    with database.session() as db, pytest.raises(Refused) as refused:
        _save_keycloak(db)
    problem = refused.value.problems[0]
    assert (problem.field, problem.message, problem.values) == ("issuer", checks.ISSUER_FOUND_INTERNAL,
                                                                 {"issuer": INTERNAL + "/realms/staff"})


@pytest.mark.parametrize("internal", ["", INTERNAL])
def test_neither_an_issuer_nor_an_internal_address_with_a_path(database, idp, internal):
    from flowyard.projects import Invalid as Refused

    with database.session() as db, pytest.raises(Refused) as refused:
        _save_keycloak(db, internal_url=internal)
    assert [(one.field, one.message) for one in refused.value.problems] == [("issuer", checks.ISSUER_OR_INTERNAL)]
    assert idp.requests == []


def test_a_provider_that_does_not_answer_inside_says_so_at_the_issuer(database, idp):
    from flowyard.projects import Invalid as Refused

    idp.down = True
    with database.session() as db, pytest.raises(Refused) as refused:
        _save_keycloak(db)
    problem = refused.value.problems[0]
    assert (problem.field, problem.message) == ("issuer", checks.ISSUER_NOT_FOUND) and "ConnectError" in problem.values["reason"]



@pytest.mark.parametrize(("internal", "found", "refused"), [
    (INTERNAL, "https://keycloak.auth.svc:8080/realms/staff", True),   # its host and port, the scheme turned https
    (INTERNAL, "https://keycloak.auth.svc/realms/staff", True),        # a cluster's own name
    (INTERNAL, "https://keycloak/realms/staff", True),                 # a name without a dot
    (INTERNAL, "https://keycloak:8443/realms/staff", True),
    (INTERNAL, "https://sso.example.com/realms/staff", False),
    ("http://sso.example.com:8080", "https://sso.example.com/realms/staff", False),  # one name inside and out
])
def test_an_issuer_of_the_inside_is_refused_whatever_its_scheme_or_port(database, monkeypatch, internal, found, refused):
    """Review of plans 63 and 68, Important 2: only the same scheme, host and port was refused."""
    from flowyard.auth import settings as sign_in
    from flowyard.projects import Invalid as Refused
    from tests.test_instance_mail import BOX

    monkeypatch.setattr(oidc, "TRANSPORT", FakeIdP(issuer=found).transport())
    oidc.forget_cache()
    changes = {"name": "Keycloak", "issuer": "", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
               "internal_url": internal + "/realms/staff"}
    with database.session() as db:
        admin = accounts.create_first_admin(db, email="olivia@example.com", name="Olivia",
                                            password="password-of-olivia-1", language=None)
        if refused:
            with pytest.raises(Refused) as caught:
                sign_in.save_provider(db, admin, None, changes, box=BOX, public_origin=ORIGIN, ip=None)
            assert caught.value.problems[0].message == checks.ISSUER_FOUND_INTERNAL
        else:
            assert sign_in.save_provider(db, admin, None, changes, box=BOX, public_origin=ORIGIN, ip=None).issuer == found
