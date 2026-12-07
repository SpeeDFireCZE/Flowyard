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

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from flowyard import users_admin, web_sessions
from flowyard.auth import settings as sign_in_settings
from flowyard.models import AuditEvent, Group, OidcProvider, User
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


def test_the_last_way_of_signing_in_stays_on(site):
    """M4: local sign-in could be turned off with nothing else on; the page was then empty."""
    client, people, _ids = site
    sign_in(client, people["admin"])
    page = "/settings?section=sign-in"
    refused = post(client, "/settings/sign-in/local", {"enabled": "0"}, page=page)
    assert refused.status_code == 422 and "Keep one way of signing in on" in refused.text
    with client.app.state.database.session() as db:
        sign_in_settings.save_ldap(db, SYSTEM, {"base_dn": "dc=demo,dc=flowyard"}, box=client.app.state.secret_box, ip=None,
                                   demo=True)
    assert post(client, "/settings/sign-in/ldap/enabled", {"enabled": "1"}, page=page).status_code == 303
    assert post(client, "/settings/sign-in/local", {"enabled": "0"}, page=page).status_code == 303
    last = post(client, "/settings/sign-in/ldap/enabled", {"enabled": "0"}, page=page)
    assert last.status_code == 422 and "Keep one way of signing in on" in last.text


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
