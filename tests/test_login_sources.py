# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sign-in page with the ways turned on (design of sign-in through LDAP and OpenID Connect, S16,
S17, Review Focus 4 and 5; plan 05, Task 5; S7 as design 2026-11-28-flowyard-sign-in-one-form changed
it, plan 15 - the doors themselves are in test_login_doors.py):
- one form whatever is on, never a choice of the account's source and no provider buttons; nothing
  with a password on: no form; /login?local=1 still shows the local form, for admins only;
- an account of the directory signs in through the form;
- an unknown name, a wrong password and a directory that does not answer get the one sentence;
- the brake counts directory attempts by name too (ldap:<name>), apart from local ones."""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from flowyard import accounts, i18n, users_admin
from flowyard.auth import ldap
from flowyard.auth import settings as sign_in
from flowyard.models import AuditEvent, OidcProvider, User
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token

DEMO = Path(__file__).resolve().parent / "fixtures" / "ldap_demo.json"
WRONG = "Wrong email or password."
SYSTEM = users_admin.SYSTEM


@pytest.fixture
def site(make_client):
    """Flowyard with the demo directory: its admin Olivia (local), LDAP on, the provider Staff SSO on
    and Partner SSO off."""
    client = make_client(ldap_demo_file=DEMO)
    with client.app.state.database.session() as db:
        accounts.create_first_admin(db, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD, language=None)
        sign_in.save_ldap(db, SYSTEM, {"enabled": True, "base_dn": "dc=demo,dc=flowyard"}, box=client.app.state.secret_box,
                          ip=None, demo=True)
        staff = OidcProvider(name="Staff SSO", issuer="https://idp.example.test/staff", client_id="flowyard", enabled=True)
        partner = OidcProvider(name="Partner SSO", issuer="https://idp.example.test/partner", client_id="flowyard")
        db.add_all([staff, partner])
        db.flush()
        ids = {"staff": staff.id, "partner": partner.id}
    return client, ids


def change(client, **what) -> None:
    with client.app.state.database.session() as db:
        if "local" in what:
            sign_in.set_local_enabled(db, SYSTEM, what["local"], ip=None)
        if "ldap" in what:
            sign_in.save_ldap(db, SYSTEM, {"enabled": what["ldap"]}, box=client.app.state.secret_box, ip=None, demo=True)


def post(client, email, password, *, source=None, local=None, page="/login"):
    data = {"csrf_token": form_token(client, page), "email": email, "password": password}
    if source is not None:
        data["source"] = source
    if local is not None:
        data["local"] = local
    return client.post("/login", data=data)


def shown(client, page="/login") -> dict:
    text = client.get(page).text
    return {"choice": 'name="source" value="ldap"' in text and 'name="source" value="local"' in text,
            "ldap_first": 'value="ldap" checked' in text, "form": 'action="/login"' in text,
            "staff": 'href="/auth/oidc/' in text and "Staff SSO" in text, "partner": "Partner SSO" in text,
            "fixed": [value for value in ("local", "ldap") if f'type="hidden" name="source" value="{value}"' in text]}


def test_the_page_is_one_form_without_a_choice_whatever_is_on(site):
    client, _ids = site
    assert (shown(client)["choice"], shown(client)["staff"], shown(client)["form"]) == (False, False, True)
    change(client, local=False)
    assert (shown(client)["choice"], shown(client)["form"]) == (False, True)  # LDAP
    assert 'name="local" value="1"' in client.get("/login?local=1").text
    change(client, ldap=False)  # only Staff SSO: the name first, it may lead to the provider
    page = client.get("/login").text
    assert 'name="step" value="name"' in page and 'name="password"' not in page
    with client.app.state.database.session() as db:
        db.get(OidcProvider, _ids["staff"]).enabled = False
    assert "No way of signing in is on here." in client.get("/login").text


def test_an_account_of_the_directory_signs_in_through_the_form(site):
    client, _ids = site
    answer = post(client, "lena", "lena-demo-password")
    assert answer.status_code == 303
    assert client.get("/api/v1/me").json()["email"] == "lena@demo.flowyard"
    with client.app.state.database.session() as db:
        assert db.scalar(select(User.auth_source).where(User.email == "lena@demo.flowyard")) == "ldap"


def test_one_sentence_for_an_unknown_name_a_wrong_password_and_a_silent_directory(site, monkeypatch):
    client, _ids = site
    message = i18n.translate(WRONG, "en")
    answers = [post(client, "nobody", "whatever-1"), post(client, "lena", "wrong-1"),
               post(client, "nobody@example.com", "whatever-1")]  # no local account: the directory

    class Silent:
        def find_user(self, username):
            raise ldap.Unavailable("no answer")

    monkeypatch.setattr(ldap, "directory_for", lambda *args: Silent())
    answers.append(post(client, "lena", "lena-demo-password"))
    assert [answer.status_code for answer in answers] == [401] * 4
    assert all(message in answer.text for answer in answers)
    with client.app.state.database.session() as db:
        reasons = [(event.action, (event.details or {}).get("reason")) for event in db.scalars(
            select(AuditEvent).where(AuditEvent.action.in_(["user.login_failed", "user.sign_in_refused"]))
            .order_by(AuditEvent.id))]
    assert reasons == [("user.sign_in_refused", "not_found_in_directory"), ("user.login_failed", "wrong_password"),
                       ("user.sign_in_refused", "not_found_in_directory"),
                       ("user.login_failed", "directory_unavailable")]


def test_an_unknown_local_account_still_checks_a_password(site, monkeypatch):
    client, _ids = site
    checked = []
    real = accounts.verify_password
    monkeypatch.setattr(accounts, "verify_password", lambda password, stored: checked.append(stored) or real(password, stored))
    change(client, ldap=False)  # no door at all: still the time of a check
    post(client, "nobody@example.com", "whatever-1")
    assert checked == [None]


def test_the_brake_counts_directory_attempts_apart_from_local_ones(site):
    client, _ids = site
    for _ in range(5):
        assert post(client, "lena", "wrong-1", source="ldap").status_code == 401
    assert post(client, "lena", "wrong-1", source="ldap").status_code == 429
    assert post(client, "lena", "lena-demo-password", source="ldap").status_code == 429
    assert post(client, OWNER_EMAIL, OWNER_PASSWORD, source="local").status_code == 303


def test_with_local_sign_in_off_only_an_admin_gets_in_and_only_at_local_1(site):
    client, _ids = site
    with client.app.state.database.session() as db:
        admin = db.scalar(select(User).where(User.email == OWNER_EMAIL))
        users_admin.create(db, admin, email="mia@example.com", name="Mia", password="password-of-mia-1", role="member",
                           ip=None)
    change(client, local=False)
    assert post(client, OWNER_EMAIL, OWNER_PASSWORD, source="local").status_code == 401
    assert post(client, "mia@example.com", "password-of-mia-1", source="local", local="1",
                page="/login?local=1").status_code == 401
    assert post(client, OWNER_EMAIL, OWNER_PASSWORD, source="local", local="1", page="/login?local=1").status_code == 303
    with client.app.state.database.session() as db:
        reasons = [(event.details or {}).get("reason") for event in db.scalars(
            select(AuditEvent).where(AuditEvent.action == "user.login_failed").order_by(AuditEvent.id))]
    assert reasons == ["local_sign_in_off", "local_sign_in_off"]


def test_only_providers_and_no_form_refuses_a_posted_password(site):
    client, _ids = site
    change(client, local=False, ldap=False)
    assert post(client, OWNER_EMAIL, OWNER_PASSWORD, page="/login?local=1").status_code == 401  # no local=1 posted


# --- the review of plan 05 ------------------------------------------------------------------------------

def test_a_way_that_is_off_counts_on_the_brake_too(make_client):
    """I1: posting a way that is off cost a password hash every time and never met the brake; at
    /login?local=1 only admins met it, which told who they are."""
    client = make_client(ldap_demo_file=DEMO)
    with client.app.state.database.session() as db:
        admin = accounts.create_first_admin(db, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD, language=None)
        users_admin.create(db, admin, email="mia@example.com", name="Mia", password="password-of-mia-1", role="member",
                           ip=None)
    answers = [post(client, "anybody", "whatever-1", source="ldap").status_code for _ in range(7)]
    assert answers[:5] == [401] * 5 and answers[5:] == [429, 429]
    with client.app.state.database.session() as db:  # another way on, so local sign-in may go off
        sign_in.save_ldap(db, SYSTEM, {"enabled": True, "base_dn": "dc=demo,dc=flowyard"},
                          box=client.app.state.secret_box, ip=None, demo=True)
    change(client, local=False)
    for who in (OWNER_EMAIL, "mia@example.com"):
        seen = [post(client, who, "not-the-password", source="local", local="1", page="/login?local=1").status_code
                for _ in range(6)]
        assert seen == [401] * 5 + [429], who


@pytest.mark.parametrize("typed", ["Hunter2-secret!", "p@ssw0rd-in-name"])
def test_a_typed_password_never_reaches_the_audit(site, typed):
    """I2: what is typed into the name field is stored only when it is an e-mail address."""
    client, _ids = site
    post(client, typed, "whatever-1", source="ldap")
    change(client, ldap=False)
    post(client, typed, "whatever-1", source="ldap")
    with client.app.state.database.session() as db:
        stored = [(event.actor_email, repr(event.details)) for event in db.scalars(select(AuditEvent))]
    assert typed.lower() not in repr(stored).lower()


def test_a_control_character_in_the_name_is_a_wrong_login(site):
    """M2: a NUL went into a query and an audit row, a 500 on PostgreSQL."""
    client, _ids = site
    assert post(client, "le\x00na", "whatever-1", source="ldap").status_code == 401
    change(client, local=False)
    assert post(client, "olivia\x00@example.com", "whatever-1", source="local", local="1",
                page="/login?local=1").status_code == 401


def test_the_brake_counts_a_directory_account_once_however_it_is_typed(site):
    """M5: the default filter takes the uid and the e-mail; both are the one account."""
    client, _ids = site
    for name in ("lena", "lena@demo.flowyard", "LENA", "lena", "lena@demo.flowyard"):
        assert post(client, name, "wrong-1", source="ldap").status_code == 401
    assert post(client, "lena@demo.flowyard", "lena-demo-password", source="ldap").status_code == 429


def test_with_every_way_off_the_page_says_so(site):
    """M4: the page was an empty card."""
    client, _ids = site
    with client.app.state.database.session() as db:
        db.execute(OidcProvider.__table__.update().values(enabled=False))
        sign_in.save_ldap(db, SYSTEM, {"enabled": False}, box=client.app.state.secret_box, ip=None, demo=True)
        instance_settings_off(db)
    text = client.get("/login").text
    assert "No way of signing in is on here." in text and 'action="/login"' not in text


def instance_settings_off(db) -> None:
    from flowyard import instance_settings

    instance_settings.set(db, instance_settings.LOCAL_SIGN_IN_KEY, "0")
