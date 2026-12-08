# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Sign-in (web/settings/sign_in.py; design of sign-in through LDAP and OpenID Connect,
section 5, S11, S14, S16; plan 05, Task 6): the cards Local sign-in, LDAP and SSO for the admins of
the instance (plan 08: every admin, Ruling R22):
- turning a way off says how many sessions end, in its dialog, and ends them;
- the LDAP form keeps a stored password when the field is left empty, asks for it again when the
  target changes, and never shows it; mappings are lines "<group DN> → <Flowyard group or admin>";
- Test connection shows what the directory says about a name and saves nothing;
- a provider's dialog shows its callback address; without FLOWYARD_PUBLIC_URL the card says SSO needs
  it; the client secret never comes back;
- Settings → Users: an account whose source decides its role says so instead of offering a change;
  an admin creates an account for a provider beforehand (e-mail and provider, no password)."""
from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from flowyard import instance_settings, users_admin, web_sessions
from flowyard.auth import oidc
from flowyard.auth import settings as sign_in_settings
from flowyard.models import AuditEvent, Group, OidcProvider, User
from tests import fake_idp
from tests._world import sign_in
from tests.test_settings_users import build_settings_world, page_of, post, redirected, text_of

DEMO = Path(__file__).resolve().parent / "fixtures" / "ldap_demo.json"
ORIGIN = "https://flowyard.example.com"
SECRET = "a-very-secret-bind-password"
CLIENT_SECRET = "a-very-secret-client-secret"
SYSTEM = users_admin.SYSTEM


@pytest.fixture
def site(make_client):
    client = make_client(public_origin=ORIGIN, base_url=ORIGIN, ldap_demo_file=DEMO)
    people, ids = build_settings_world(client.app.state.database)
    with client.app.state.database.session() as db:
        ops = Group(name="Ops", name_key="ops", description="")
        db.add(ops)
        db.flush()
        ids["ops"] = ops.id
    return client, people, ids


def card(client, card_id: str) -> str:
    found = page_of(client, "/settings?section=sign-in").find("section", id=card_id)
    assert found, card_id
    return text_of(found[0])


def test_admins_set_up_sign_in_and_members_do_not_see_it(site):
    client, people, _ids = site
    sign_in(client, people["mia"])
    assert client.get("/settings?section=sign-in").status_code == 403
    sign_in(client, people["admin"])
    page = page_of(client, "/settings?section=sign-in")
    assert [element.attrs["id"] for element in page.find("section", cls="card")] == ["local-sign-in", "ldap", "sso"]
    assert "Demo directory" in card(client, "ldap")


def test_turning_local_sign_in_off_says_and_ends_the_sessions(site):
    client, people, _ids = site
    with client.app.state.database.session() as db:
        for key in ("mia", "otto"):
            web_sessions.create_session(db, db.get(User, people[key].id), max_age=timedelta(days=1), ip=None,
                                        user_agent=None)
    with client.app.state.database.session() as db:  # another way stays on (review of plan 05, M4)
        sign_in_settings.save_ldap(db, SYSTEM, {"enabled": True, "base_dn": "dc=demo,dc=flowyard"},
                                   box=client.app.state.secret_box, ip=None, demo=True)
    sign_in(client, people["admin"])
    dialog = page_of(client, "/settings?section=sign-in").by_id("local-off")
    assert "2 sessions end" in text_of(dialog) and "/login?local=1" in text_of(dialog)
    assert redirected(post(client, "/settings/sign-in/local", {"enabled": "0"}, page="/settings?section=sign-in"),
                      "/settings?section=sign-in&saved=sign_in_saved#local-sign-in")
    with client.app.state.database.session() as db:
        assert sign_in_settings.sessions_to_end(db, local=True) == 0


def test_the_ldap_form_keeps_a_secret_it_never_shows(site):
    client, people, ids = site
    sign_in(client, people["admin"])
    fields = {"server_url": "ldap://directory.example.org", "security": "starttls", "verify_certificate": "1",
              "bind_dn": "cn=flowyard,dc=example,dc=org", "bind_password": SECRET, "base_dn": "dc=example,dc=org",
              "user_filter": "(uid={username})", "email_attribute": "mail", "name_attribute": "cn",
              "group_base_dn": "", "group_filter": "(member={dn})", "required_group": "",
              "mappings": "cn=ops,ou=groups,dc=example,dc=org → Ops\ncn=admins,ou=groups,dc=example,dc=org -> admin"}
    page = "/settings?section=sign-in"
    assert redirected(post(client, "/settings/sign-in/ldap", fields, page=page),
                      "/settings?section=sign-in&saved=sign_in_saved#ldap")
    with client.app.state.database.session() as db:
        config = sign_in_settings.load_ldap(db)
        assert config.bind_password_set and config.mappings == [
            {"group": "cn=ops,ou=groups,dc=example,dc=org", "group_id": ids["ops"]},
            {"group": "cn=admins,ou=groups,dc=example,dc=org", "role": "admin"}]
    text = client.get(page).text
    assert SECRET not in text and "cn=ops,ou=groups,dc=example,dc=org → Ops" in text
    kept = post(client, "/settings/sign-in/ldap", {**fields, "bind_password": ""}, page=page)
    assert kept.status_code == 303
    moved = post(client, "/settings/sign-in/ldap", {**fields, "bind_password": "", "server_url": "ldap://evil.example"},
                 page=page)
    assert moved.status_code == 422 and SECRET not in moved.text
    assert "Enter the password again" in moved.text
    unknown = post(client, "/settings/sign-in/ldap", {**fields, "mappings": "cn=x,dc=example,dc=org → Nobody"}, page=page)
    assert unknown.status_code == 422 and "There is no group “Nobody”." in unknown.text


def test_the_connection_test_shows_a_person_and_saves_nothing(site):
    client, people, _ids = site
    sign_in(client, people["admin"])
    before = None
    with client.app.state.database.session() as db:
        before = sign_in_settings.load_ldap(db)
    answer = post(client, "/settings/sign-in/ldap/test", {"username": "lena"}, page="/settings?section=sign-in")
    assert answer.status_code == 200
    assert "uid=lena,ou=people,dc=demo,dc=flowyard" in answer.text and "cn=ops,ou=groups,dc=demo,dc=flowyard" in answer.text
    nobody = post(client, "/settings/sign-in/ldap/test", {"username": "nobody"}, page="/settings?section=sign-in")
    assert "Nobody in the directory matches this name." in nobody.text
    with client.app.state.database.session() as db:
        assert sign_in_settings.load_ldap(db) == before
        assert db.scalar(select(User).where(User.auth_source == "ldap", User.email == "lena@demo.flowyard")) is None


def test_a_provider_shows_its_callback_and_never_its_secret(site):
    client, people, ids = site
    sign_in(client, people["admin"])
    page = "/settings?section=sign-in"
    answer = post(client, "/settings/sign-in/providers", {
        "name": "Staff SSO", "issuer": "https://idp.example.com/realms/staff", "client_id": "flowyard",
        "client_secret": CLIENT_SECRET, "scopes": "openid email profile", "groups_claim": "groups",
        "allowed_domains": "example.com", "required_groups": "", "mappings": "ops → Ops",
        "trust_email_without_verified": ""}, page=page)
    with client.app.state.database.session() as db:
        provider = db.scalar(select(OidcProvider))
        assert provider.mappings == [{"claim": "ops", "group_id": ids["ops"]}] and not provider.enabled
    assert redirected(answer, f"/settings?section=sign-in&saved=provider_saved#provider-{provider.id}-edit")
    text = client.get(page).text
    assert f"{ORIGIN}/auth/oidc/{provider.id}/callback" in text and CLIENT_SECRET not in text
    assert redirected(post(client, f"/settings/sign-in/providers/{provider.id}/enabled", {"enabled": "1"}, page=page),
                      f"/settings?section=sign-in&saved=sign_in_saved#provider-{provider.id}")
    assert "On" in card(client, "sso")


def test_without_a_public_address_the_sso_card_says_what_it_needs(make_client):
    client = make_client()
    people, _ids = build_settings_world(client.app.state.database)
    sign_in(client, people["admin"])
    assert "FLOWYARD_PUBLIC_URL" in card(client, "sso")


def test_trusting_an_unverified_email_is_audited(site):
    client, people, _ids = site
    sign_in(client, people["admin"])
    with client.app.state.database.session() as db:
        provider = sign_in_settings.save_provider(db, SYSTEM, None, {
            "name": "Entra", "issuer": "https://login.example.net/tenant/v2.0", "client_id": "flowyard",
            "client_secret": CLIENT_SECRET}, box=client.app.state.secret_box, public_origin=ORIGIN, ip=None)
        provider_id = provider.id
    answer = post(client, f"/settings/sign-in/providers/{provider_id}", {
        "name": "Entra", "issuer": "https://login.example.net/tenant/v2.0", "client_id": "flowyard", "client_secret": "",
        "scopes": "openid email profile", "groups_claim": "groups", "allowed_domains": "example.com",
        "required_groups": "", "mappings": "", "trust_email_without_verified": "1"}, page="/settings?section=sign-in")
    assert answer.status_code == 303
    with client.app.state.database.session() as db:
        event = db.scalars(select(AuditEvent).where(AuditEvent.action == "oidc.provider_updated")).all()[-1]
        assert event.details["to"]["trust_email_without_verified"] is True


def test_deleting_a_provider_says_how_many_sessions_end(site):
    client, people, _ids = site
    with client.app.state.database.session() as db:
        provider = sign_in_settings.save_provider(db, SYSTEM, None, {
            "name": "Staff SSO", "issuer": "https://idp.example.com/realms/staff", "client_id": "flowyard",
            "client_secret": CLIENT_SECRET}, box=client.app.state.secret_box, public_origin=ORIGIN, ip=None)
        provider_id = provider.id
    sign_in(client, people["admin"])
    assert "0 sessions of its accounts end" in text_of(page_of(client, "/settings?section=sign-in").by_id(f"provider-{provider_id}-delete"))
    assert redirected(post(client, f"/settings/sign-in/providers/{provider_id}/delete", page="/settings?section=sign-in"),
                      "/settings?section=sign-in&saved=provider_deleted#sso")
    with client.app.state.database.session() as db:
        assert db.get(OidcProvider, provider_id) is None


def test_users_say_when_the_source_decides_the_role(site):
    client, people, ids = site
    with client.app.state.database.session() as db:
        sign_in_settings.save_ldap(db, SYSTEM, {"enabled": True, "base_dn": "dc=demo,dc=flowyard", "mappings": [
            {"group": "cn=admins,ou=groups,dc=demo,dc=flowyard", "role": "admin"}]},
            box=client.app.state.secret_box, ip=None, demo=True)
    sign_in(client, people["admin"])
    rows = [text_of(row) for row in page_of(client, "/settings?section=users").find("tr") if "Dee" in text_of(row)]
    assert rows and "Set by the directory" in rows[0]


def test_an_admin_creates_an_account_for_a_provider_beforehand(site):
    client, people, _ids = site
    with client.app.state.database.session() as db:
        provider = sign_in_settings.save_provider(db, SYSTEM, None, {
            "name": "Staff SSO", "issuer": "https://idp.example.com/realms/staff", "client_id": "flowyard",
            "client_secret": CLIENT_SECRET}, box=client.app.state.secret_box, public_origin=ORIGIN, ip=None)
        provider_id = provider.id
    sign_in(client, people["admin"])
    answer = post(client, "/settings/users/oidc", {"name": "Nora", "email": "nora@example.com",
                                                   "provider_id": str(provider_id)}, page="/settings?section=users")
    assert redirected(answer, "/settings?section=users&saved=user_created")
    with client.app.state.database.session() as db:
        nora = db.scalar(select(User).where(User.email == "nora@example.com"))
        assert (nora.auth_source, nora.link_provider_id, nora.password_hash) == ("oidc", provider_id, None)
    assert any("SSO: Staff SSO" in text_of(row) for row in page_of(client, "/settings?section=users").find("tr"))


# --- the review of plan 05 ------------------------------------------------------------------------------

def test_a_group_called_admin_makes_admin_ambiguous(site):
    """I3: "→ Admin" meant for a group named Admin gave the instance's admin role."""
    client, people, _ids = site
    with client.app.state.database.session() as db:
        db.add(Group(name="Admin", name_key="admin", description=""))
    sign_in(client, people["admin"])
    answer = post(client, "/settings/sign-in/ldap", {"base_dn": "dc=demo,dc=flowyard", "user_filter": "(uid={username})",
                                                     "group_filter": "(member={dn})", "security": "starttls",
                                                     "mappings": "cn=staff,ou=groups,dc=demo,dc=flowyard → Admin"},
                  page="/settings?section=sign-in")
    assert answer.status_code == 422 and "A group of Flowyard is called “Admin” too" in answer.text
    with client.app.state.database.session() as db:
        assert sign_in_settings.load_ldap(db).mappings == []


def test_every_field_of_the_page_has_its_own_id_and_problems_stay_in_their_form(site):
    """M3: two id="field-mappings", and a provider's problem shown under LDAP's mappings too."""
    import re as regex
    from collections import Counter

    client, people, _ids = site
    with client.app.state.database.session() as db:
        sign_in_settings.save_provider(db, SYSTEM, None, {"name": "Staff SSO", "issuer": "https://idp.example.com/s",
                                                          "client_id": "flowyard", "client_secret": CLIENT_SECRET},
                                       box=client.app.state.secret_box, public_origin=ORIGIN, ip=None)
    sign_in(client, people["admin"])
    text = client.get("/settings?section=sign-in").text
    doubled = [name for name, count in Counter(regex.findall(r' id="([^"]+)"', text)).items() if count > 1]
    assert doubled == []
    refused = post(client, "/settings/sign-in/providers", {"name": "Other", "issuer": "https://idp.example.com/o",
                                                           "client_id": "x", "client_secret": "y",
                                                           "mappings": "ops → Nobody"}, page="/settings?section=sign-in")
    assert refused.status_code == 422 and refused.text.count("There is no group “Nobody”.") == 2  # summary, field


PAGE = "/settings?section=sign-in"


def _ldap_on(client):
    with client.app.state.database.session() as db:
        sign_in_settings.save_ldap(db, SYSTEM, {"base_dn": "dc=demo,dc=flowyard", "enabled": True},
                                   box=client.app.state.secret_box, ip=None, demo=True)


def _provider_on(client, name="Corp SSO", issuer="https://idp.example.test/realms/corp"):
    with client.app.state.database.session() as db:
        provider = OidcProvider(name=name, issuer=issuer, client_id="flowyard", enabled=True,
                                client_secret=client.app.state.secret_box.encrypt(CLIENT_SECRET))
        db.add(provider)
        db.flush()
        return provider.id


def _local_off(client):
    with client.app.state.database.session() as db:
        assert sign_in_settings.set_local_enabled(db, SYSTEM, False, ip=None)


def _local_on(client) -> bool:
    with client.app.state.database.session() as db:
        return instance_settings.local_sign_in_enabled(db)


def _automatic_turn_on(client) -> list[dict]:
    with client.app.state.database.session() as db:
        return [event.details for event in db.scalars(select(AuditEvent).where(AuditEvent.action == "auth.settings_changed"))
                if (event.details or {}).get("automatic")]


def test_local_sign_in_that_is_the_only_way_is_not_offered_to_be_turned_off(site):
    """The owner, 8. 12.: with local sign-in alone it cannot be turned off; a form sent anyway is refused (M4)."""
    client, people, _ids = site
    sign_in(client, people["admin"])
    page = client.get(PAGE).text
    assert 'data-dialog="local-off"' not in page and 'id="local-off"' not in page
    assert "the only way on, so it cannot be turned off" in card(client, "local-sign-in")
    refused = post(client, "/settings/sign-in/local", {"enabled": "0"}, page=PAGE)
    assert refused.status_code == 422 and "Keep one way of signing in on" in refused.text
    _ldap_on(client)
    assert 'data-dialog="local-off"' in client.get(PAGE).text  # with another way on, it is offered


def test_turning_off_the_last_other_way_turns_local_sign_in_on(site):
    """The owner, 8. 12. (variant A): LDAP turned off with local sign-in off and nothing else on turns local on."""
    client, people, _ids = site
    sign_in(client, people["admin"])
    _ldap_on(client)
    _local_off(client)
    answer = post(client, "/settings/sign-in/ldap/enabled", {"enabled": "0"}, page=PAGE)
    assert redirected(answer, "/settings?section=sign-in&saved=sign_in_saved_local_on#ldap")
    assert _local_on(client)
    assert [(one["because"], one["to"]) for one in _automatic_turn_on(client)] == [("ldap", {"local_enabled": True})]


def test_deleting_the_last_provider_turns_local_sign_in_on(site):
    client, people, _ids = site
    sign_in(client, people["admin"])
    provider = _provider_on(client)
    _local_off(client)
    answer = post(client, f"/settings/sign-in/providers/{provider}/delete", page=PAGE)
    assert redirected(answer, "/settings?section=sign-in&saved=provider_deleted_local_on#sso")
    assert _local_on(client) and [one["because"] for one in _automatic_turn_on(client)] == [f"provider:{provider}"]
    assert "Local sign-in is on again" in client.get(answer.headers["location"]).text


def test_turning_off_the_last_provider_turns_local_sign_in_on(site):
    client, people, _ids = site
    sign_in(client, people["admin"])
    provider = _provider_on(client)
    _local_off(client)
    answer = post(client, f"/settings/sign-in/providers/{provider}/enabled", {"enabled": "0"}, page=PAGE)
    assert redirected(answer, f"/settings?section=sign-in&saved=sign_in_saved_local_on#provider-{provider}")
    assert _local_on(client)


@pytest.mark.parametrize("case", ["a provider already off", "LDAP stays on", "another provider stays on"])
def test_local_sign_in_stays_off_while_another_way_stays_on(site, case):  # Review Focus 1
    client, people, _ids = site
    sign_in(client, people["admin"])
    if case == "a provider already off":
        _ldap_on(client)
        gone = _provider_on(client)
        with client.app.state.database.session() as db:
            db.get(OidcProvider, gone).enabled = False
    elif case == "LDAP stays on":
        _ldap_on(client)
        gone = _provider_on(client)
    else:
        _provider_on(client, "Other SSO", "https://idp.example.test/realms/other")
        gone = _provider_on(client)
    _local_off(client)
    answer = post(client, f"/settings/sign-in/providers/{gone}/delete", page=PAGE)
    assert redirected(answer, "/settings?section=sign-in&saved=provider_deleted#sso")
    assert not _local_on(client) and _automatic_turn_on(client) == []


def test_an_sso_account_says_its_provider_sets_the_role(site):
    """M9: "Set by the directory" stood at SSO accounts too."""
    client, people, _ids = site
    with client.app.state.database.session() as db:
        provider = sign_in_settings.save_provider(db, SYSTEM, None, {
            "name": "Staff SSO", "issuer": "https://idp.example.com/realms/staff", "client_id": "flowyard",
            "client_secret": CLIENT_SECRET, "mappings": [{"claim": "boss", "role": "admin"}]},
            box=client.app.state.secret_box, public_origin=ORIGIN, ip=None)
        nora = users_admin.create_oidc_account(db, SYSTEM, email="nora@example.com", name="Nora", provider_id=provider.id)
        nora.external_id = f"{provider.issuer}|s-1"
    sign_in(client, people["admin"])
    rows = [text_of(row) for row in page_of(client, "/settings?section=users").find("tr") if "Nora" in text_of(row)]
    assert rows and "Set by the provider" in rows[0] and "Set by the directory" not in rows[0]


def test_the_users_tab_asks_for_the_providers_once(site):
    """M10: one query per SSO account."""
    from sqlalchemy import event

    client, people, _ids = site
    with client.app.state.database.session() as db:
        provider = sign_in_settings.save_provider(db, SYSTEM, None, {
            "name": "Staff SSO", "issuer": "https://idp.example.com/realms/staff", "client_id": "flowyard",
            "client_secret": CLIENT_SECRET}, box=client.app.state.secret_box, public_origin=ORIGIN, ip=None)
        provider_id = provider.id

    def selects_with(count: int) -> int:
        with client.app.state.database.session() as db:
            for number in range(count):  # accounts that signed in: found by the issuer of their external id
                made = users_admin.create_oidc_account(db, SYSTEM, email=f"sso{count}-{number}@example.com",
                                                       name=f"S {number}", provider_id=provider_id)
                made.external_id = f"https://idp.example.com/realms/staff|{count}-{number}"
                made.link_provider_id = None
        seen = []
        engine = client.app.state.database.engine
        listener = lambda *args: seen.append(1)  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        try:
            client.get("/settings?section=users")
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    sign_in(client, people["admin"])
    assert selects_with(2) == selects_with(12)


def test_a_provider_without_allowed_domains_is_said_to_take_only_accounts_that_exist(client, owner):
    """Review of plan 15, I4: the sign-in page leads a new person to a provider only by a domain."""
    from flowyard.models import OidcProvider
    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, login

    with client.app.state.database.session() as db:
        db.add_all([OidcProvider(name="No Domains", issuer="https://idp.example.test/a", client_id="a", enabled=True),
                    OidcProvider(name="Corp", issuer="https://idp.example.test/b", client_id="b", enabled=True,
                                 allowed_domains=["corp.test"])])
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=sign-in").text
    warning = "Without allowed domains, sign-in leads only the accounts that already exist to this provider"
    assert page.count(warning) == 1


# --- Test the connection (plan 68; the owner, 8. 12.: the test saves a provider that works and shows its address) ---

@pytest.fixture
def idp(monkeypatch):
    fake = fake_idp.FakeIdP()
    monkeypatch.setattr(oidc, "TRANSPORT", fake.transport())
    oidc.forget_cache()
    yield fake
    oidc.forget_cache()


def _new_form(**changes):
    return {"name": "Staff SSO", "issuer": fake_idp.ISSUER, "client_id": fake_idp.CLIENT_ID,
            "client_secret": fake_idp.CLIENT_SECRET, "scopes": "openid email profile", "groups_claim": "groups",
            "allowed_domains": "", "required_groups": "", "mappings": "", **changes}


def _results(text):
    return dict(re.findall(r'data-test-result="([a-z]+)" data-ok="([a-z]+)"', text))


def _providers(client):
    with client.app.state.database.session() as db:
        return list(db.scalars(select(OidcProvider)))


def test_a_passing_test_of_a_new_provider_saves_it_turned_off_and_shows_its_redirect_address(site, idp):
    client, people, _ids = site
    sign_in(client, people["admin"])
    answer = post(client, "/settings/sign-in/providers/test", _new_form(), page=PAGE)
    assert answer.status_code == 200, answer.text[:300]
    [saved] = _providers(client)
    assert saved.name == "Staff SSO" and not saved.enabled
    assert f"{ORIGIN}/auth/oidc/{saved.id}/callback" in answer.text
    assert _results(answer.text) == {"discovery": "true", "issuer": "true", "keys": "true", "client": "true"}
    assert f'id="provider-{saved.id}-edit"' in answer.text and "test again, then turn it on" in answer.text
    dialog = answer.text.split(f'id="provider-{saved.id}-edit"')[0].rsplit("<dialog", 1)[1]
    assert "is-open" in dialog  # the dialog of the provider just saved is open


def test_a_failing_test_saves_nothing_and_keeps_the_form(site, idp):
    client, people, _ids = site
    sign_in(client, people["admin"])
    answer = post(client, "/settings/sign-in/providers/test", _new_form(client_secret="not-the-secret"), page=PAGE)
    assert answer.status_code == 422 and _providers(client) == []
    assert _results(answer.text)["client"] == "false" and "Nothing was saved" in answer.text
    assert 'value="Staff SSO"' in answer.text and "not-the-secret" not in answer.text


def test_a_test_of_a_saved_provider_uses_its_stored_secret_and_checks_its_redirect_address(site, idp):
    client, people, _ids = site
    sign_in(client, people["admin"])
    post(client, "/settings/sign-in/providers/test", _new_form(), page=PAGE)
    [saved] = _providers(client)
    idp.registered = {f"{ORIGIN}/auth/oidc/{saved.id}/callback"}
    answer = post(client, f"/settings/sign-in/providers/{saved.id}/test", _new_form(client_secret=""), page=PAGE)
    assert answer.status_code == 200
    assert _results(answer.text) == {"discovery": "true", "issuer": "true", "keys": "true", "client": "true",
                                     "redirect": "true"}
    idp.registered = set()
    refused = post(client, f"/settings/sign-in/providers/{saved.id}/test", _new_form(client_secret=""), page=PAGE)
    assert _results(refused.text)["redirect"] == "false" and refused.status_code == 200  # saved still: 1-4 passed


def test_a_new_issuer_without_the_secret_is_refused_before_anything_is_sent(site, idp):  # Review Focus 2
    client, people, _ids = site
    sign_in(client, people["admin"])
    post(client, "/settings/sign-in/providers/test", _new_form(), page=PAGE)
    [saved] = _providers(client)
    idp.requests.clear()
    answer = post(client, f"/settings/sign-in/providers/{saved.id}/test",
                  _new_form(issuer="https://other.example.test/realms/x", client_secret=""), page=PAGE)
    assert answer.status_code == 422 and "Enter the client secret again" in answer.text
    assert idp.requests == []


def test_a_provider_that_does_not_answer_is_said_and_nothing_saved(site, idp):  # Review Focus 5
    client, people, _ids = site
    sign_in(client, people["admin"])
    idp.down = True
    answer = post(client, "/settings/sign-in/providers/test", _new_form(), page=PAGE)
    assert answer.status_code == 422 and _providers(client) == []
    assert _results(answer.text) == {"discovery": "false"} and "does not answer" in answer.text


def test_without_a_public_address_the_test_says_the_redirect_address_needs_it(make_client, idp):
    client = make_client(base_url=ORIGIN)
    people, _ids = build_settings_world(client.app.state.database)
    sign_in(client, people["admin"])
    answer = post(client, "/settings/sign-in/providers/test", _new_form(), page=PAGE)
    assert answer.status_code == 200 and len(_providers(client)) == 1
    assert 'id="callback-' not in answer.text and "set FLOWYARD_PUBLIC_URL" in answer.text


def test_a_mapping_the_test_cannot_read_is_said_in_its_dialog_as_a_save_says_it(site, idp):
    """Review of plan 68 (code-simplifier): the mappings were read outside the refusal's handling."""
    client, people, _ids = site
    sign_in(client, people["admin"])
    answer = post(client, "/settings/sign-in/providers/test", _new_form(mappings="ops without an arrow"), page=PAGE)
    assert answer.status_code == 422 and _providers(client) == []
    dialog = answer.text.split('id="new-provider"')[0].rsplit("<dialog", 1)[1]
    assert "is-open" in dialog and "Write a mapping on each line" in answer.text and 'value="Staff SSO"' in answer.text


def test_an_issuer_taken_meanwhile_is_said_in_the_dialog(site, idp, monkeypatch):
    """Review of plan 68 (code-simplifier): a save after a passing test that another request beat to the issuer."""
    from flowyard.projects import FieldProblem, Invalid

    client, people, _ids = site
    sign_in(client, people["admin"])

    def taken(*_args, **_kwargs):
        raise Invalid([FieldProblem("issuer", "Another provider has this issuer.")])

    monkeypatch.setattr(sign_in_settings, "save_provider", taken)
    answer = post(client, "/settings/sign-in/providers/test", _new_form(), page=PAGE)
    assert answer.status_code == 422 and "Another provider has this issuer." in answer.text
    dialog = answer.text.split('id="new-provider"')[0].rsplit("<dialog", 1)[1]
    assert "is-open" in dialog



# --- review of plans 63 and 68 -------------------------------------------------------------------------------------

def _off_the_loop() -> bool:
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return True
    return False


def test_the_test_of_a_connection_waits_off_the_event_loop(site, idp, monkeypatch):
    """Important 1: a provider that does not answer froze every request of the server while the test waited."""
    from flowyard.auth import oidc_check

    client, people, _ids = site
    sign_in(client, people["admin"])
    seen, real = [], oidc_check.check_connection
    monkeypatch.setattr(oidc_check, "check_connection", lambda *args: (seen.append(_off_the_loop()), real(*args))[1])
    post(client, "/settings/sign-in/providers/test", _new_form(), page=PAGE)
    assert seen == [True]


def test_a_save_that_finds_the_issuer_waits_off_the_event_loop(site, idp, monkeypatch):
    from flowyard.auth import oidc

    client, people, _ids = site
    sign_in(client, people["admin"])
    seen, real = [], oidc.issuer_at
    monkeypatch.setattr(oidc, "issuer_at", lambda internal: (seen.append(_off_the_loop()), real(internal))[1])
    answer = post(client, "/settings/sign-in/providers",
                  _new_form(issuer="", use_internal="1", internal_url="http://keycloak.auth.svc:8080/realms/staff"),
                  page=PAGE)
    assert answer.status_code == 303 and seen == [True]


def test_enter_in_a_provider_s_dialog_saves_it():
    """Minor 4: the first submit button of a form is its Enter; Test the connection came first."""
    import re

    page = Path(__file__).resolve().parents[1] / "flowyard/templates/settings/sign-in.html"
    for foot in re.findall(r'<div class="dialog-foot[^"]*">(.*?)</div>', page.read_text(encoding="utf-8"), re.S):
        if "data-provider-test" in foot:
            assert foot.index("btn primary") < foot.index("data-provider-test"), foot
