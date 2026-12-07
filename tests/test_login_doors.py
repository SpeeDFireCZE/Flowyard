# SPDX-License-Identifier: AGPL-3.0-or-later
"""One sign-in form (design 2026-11-28-flowyard-sign-in-one-form; plan 15): Flowyard finds the
account's door itself - a local account with a password locally (never the directory), an account of a
provider at its provider, anything else through LDAP. No provider on: one step; one on: two steps."""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from flowyard import accounts, users_admin
from flowyard.auth import doors, ldap
from flowyard.auth import settings as sign_in
from flowyard.models import OidcProvider, User
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token

DEMO = Path(__file__).resolve().parent / "fixtures" / "ldap_demo.json"
WRONG = "Wrong email or password."
SYSTEM = users_admin.SYSTEM
STAFF = "https://idp.example.test/staff"


@pytest.fixture
def site(make_client):
    """Flowyard with the demo directory and LDAP on; its admin Olivia (local); Lena has a local account
    with the e-mail the directory gives its lena too; no provider on."""
    client = make_client(ldap_demo_file=DEMO)
    with client.app.state.database.session() as db:
        accounts.create_first_admin(db, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD, language=None)
        db.add(User(email="lena@demo.flowyard", name="Lena Local", instance_role="member",
                    password_hash=accounts.hash_password("lena-local-password")))
        sign_in.save_ldap(db, SYSTEM, {"enabled": True, "base_dn": "dc=demo,dc=flowyard"},
                          box=client.app.state.secret_box, ip=None, demo=True)
    return client


def provider(client, name="Staff SSO", issuer=STAFF, *, enabled=True, domains=()) -> int:
    with client.app.state.database.session() as db:
        found = OidcProvider(name=name, issuer=issuer, client_id="flowyard", enabled=enabled, allowed_domains=list(domains))
        db.add(found)
        db.flush()
        return found.id


def sso_account(client, email, issuer=STAFF) -> None:
    with client.app.state.database.session() as db:
        db.add(User(email=email, name="Sam", instance_role="member", auth_source="oidc",
                    external_id=f"{issuer}|subject-1"))


def door(client, typed):
    with client.app.state.database.session() as db:
        return doors.door(db, typed, ldap_on=sign_in.load_ldap(db).enabled)


def post(client, email, password, **more):
    return client.post("/login", data={"csrf_token": form_token(client, "/login"), "email": email,
                                       "password": password, **more})


def signed_in(client) -> str | None:
    answer = client.get("/api/v1/me")
    return answer.json()["email"] if answer.status_code == 200 else None


# -- the door (Task 1) ----------------------------------------------------------------------------
def test_the_door_of_each_kind_of_account(site):
    """Review Focus 1, 3, 4."""
    client = site
    assert door(client, " Lena@Demo.Flowyard ") == doors.Door("local")  # local wins over the directory
    assert door(client, "omar") == doors.Door("ldap") and door(client, "nobody@example.com") == doors.Door("ldap")
    staff = provider(client, domains=["corp.test"])
    sso_account(client, "sam@elsewhere.test")
    assert door(client, "sam@elsewhere.test") == doors.Door("oidc", (staff,))
    assert door(client, "kim@corp.test") == doors.Door("oidc", (staff,))
    with client.app.state.database.session() as db:
        db.scalar(select(OidcProvider).where(OidcProvider.id == staff)).enabled = False
    assert door(client, "sam@elsewhere.test") == doors.Door("ldap")  # its provider is off
    assert door(client, "a\x00b") == doors.Door("none") and door(client, "x" * 10_000) == doors.Door("ldap")
    with client.app.state.database.session() as db:
        assert doors.door(db, "nobody@example.com", ldap_on=False) == doors.Door("none")


def test_one_step_without_a_provider_and_no_choice(site):
    client = site
    page = client.get("/login").text
    assert 'name="password"' in page and 'name="source"' not in page and "/auth/oidc/" not in page


def test_a_local_account_is_checked_only_locally(site, monkeypatch):
    """Review Focus 1: the directory knows the same e-mail, and is never asked."""
    client = site
    asked = []
    monkeypatch.setattr(ldap, "authenticate", lambda *args, **kwargs: asked.append(1))
    assert post(client, "lena@demo.flowyard", "lena-demo-password").status_code == 401  # the directory's password
    answer = post(client, "lena@demo.flowyard", "lena-local-password")
    assert answer.status_code == 303 and "flowyard_signin_source" not in answer.headers.get("set-cookie", "")
    assert signed_in(client) == "lena@demo.flowyard" and asked == []


def test_a_directory_account_and_an_unknown_name_go_through_ldap(site):
    client = site
    assert post(client, "omar", "omar-demo-password").status_code == 303
    assert signed_in(client) == "omar@demo.flowyard"
    client.cookies.clear()
    answer = post(client, "nobody@example.com", "whatever-1")
    assert answer.status_code == 401 and WRONG in answer.text


def test_with_local_sign_in_off_a_local_account_gets_the_one_sentence(site):
    """Review Focus 2."""
    client = site
    with client.app.state.database.session() as db:
        sign_in.set_local_enabled(db, SYSTEM, False, ip=None)
    answer = post(client, "lena@demo.flowyard", "lena-local-password")
    assert answer.status_code == 401 and WRONG in answer.text and signed_in(client) is None
    data = {"csrf_token": form_token(client, "/login?local=1"), "email": OWNER_EMAIL, "password": OWNER_PASSWORD,
            "local": "1"}
    assert client.post("/login", data=data).status_code == 303 and signed_in(client) == OWNER_EMAIL


# -- two steps with a provider on (Task 2) -------------------------------------------------------
def name_step(client, typed, next_path="/"):
    return client.post("/login", data={"csrf_token": form_token(client, "/login"), "step": "name", "email": typed,
                                       "next": next_path})


def without(page, *texts):
    for text in texts:
        page = page.replace(text, "")
    import re

    return re.sub(r'name="csrf_token" value="[^"]*"', "", page)


def test_with_a_provider_on_the_name_comes_first(site):
    client = site
    provider(client, domains=["corp.test"])
    page = client.get("/login").text
    assert 'name="step" value="name"' in page and 'name="password"' not in page and "/auth/oidc/" not in page


def test_a_local_a_directory_and_an_unknown_name_get_the_same_password_step(site):
    """Nothing tells them apart (the design's cost of B: only an SSO account leads away)."""
    client = site
    provider(client, domains=["corp.test"])
    pages = {typed: name_step(client, typed) for typed in ("lena@demo.flowyard", "omar", "nobody@example.com")}
    assert {answer.status_code for answer in pages.values()} == {200}
    for typed, answer in pages.items():
        assert 'name="password"' in answer.text and 'name="step" value="password"' in answer.text
        assert f'value="{typed}"' in answer.text and 'href="/login?next=/"' in answer.text  # Change
    shapes = {without(answer.text, typed) for typed, answer in pages.items()}
    assert len(shapes) == 1


def away(answer) -> str | None:
    """Where the page goes on by itself: a refresh, not a redirect - CSP form-action 'self' stops a
    form's redirect to a provider elsewhere (the walk-through found it, review of plan 15)."""
    import html
    import re

    found = re.search(r'<meta http-equiv="refresh" content="0; url=([^"]+)">', answer.text)
    if answer.status_code != 200 or found is None:
        return None
    target = html.unescape(found.group(1))
    return target if f'href="{found.group(1)}"' in answer.text else None  # and a link to it


def test_an_account_or_a_domain_of_a_provider_goes_to_it_with_a_hint(site):
    client = site
    staff = provider(client, domains=["corp.test"])
    sso_account(client, "sam@elsewhere.test")
    for typed in ("sam@elsewhere.test", "Kim@Corp.test"):
        answer = name_step(client, typed, "/projects")
        hint = typed.lower().replace("@", "%40")
        assert away(answer) == f"/auth/oidc/{staff}/start?next=%2Fprojects&login_hint={hint}"


def test_two_providers_of_a_domain_are_offered_as_their_buttons(site):
    client = site
    first = provider(client, domains=["corp.test"])
    second = provider(client, "Partner SSO", "https://idp.example.test/partner", domains=["corp.test"])
    provider(client, "Off SSO", "https://idp.example.test/off", enabled=False, domains=["corp.test"])
    page = name_step(client, "kim@corp.test").text
    assert 'name="password"' not in page
    assert [f"/auth/oidc/{found}/start" in page for found in (first, second)] == [True, True]
    assert "Off SSO" not in page


def test_the_password_step_decides_the_door_again_from_the_posted_name(site):
    """Review Focus 5: a changed hidden name."""
    client = site
    staff = provider(client, domains=["corp.test"])
    answer = post(client, "kim@corp.test", "whatever-1", step="password")
    assert (away(answer) or "").startswith(f"/auth/oidc/{staff}/start")
    assert post(client, "lena@demo.flowyard", "lena-local-password", step="password").status_code == 303
    assert signed_in(client) == "lena@demo.flowyard"


@pytest.mark.parametrize("typed", ["a\x00b@corp.test", "x" * 10_000])
def test_odd_names_get_the_password_step_and_then_the_sentence(site, typed):
    """Review Focus 4."""
    client = site
    provider(client, domains=["corp.test"])
    assert name_step(client, typed).status_code == 200
    answer = post(client, typed, "whatever-1", step="password")
    assert answer.status_code == 401 and WRONG in answer.text


def test_a_directory_account_signs_in_through_the_two_steps(site):
    client = site
    provider(client, domains=["corp.test"])
    step = name_step(client, "omar")
    token = __import__("re").search(r'name="csrf_token" value="([^"]+)"', step.text).group(1)
    answer = client.post("/login", data={"csrf_token": token, "step": "password", "email": "omar",
                                         "password": "omar-demo-password", "next": "/"})
    assert answer.status_code == 303 and signed_in(client) == "omar@demo.flowyard"


# -- the review of plan 15 ------------------------------------------------------------------------
def test_an_sso_account_made_beforehand_goes_to_its_provider_without_domains(site):
    """Review of plan 15, C1: made in Users before the person's first sign-in there."""
    client = site
    staff = provider(client)  # no allowed domains
    with client.app.state.database.session() as db:
        db.add(User(email="sam@partner.test", name="Sam", instance_role="member", auth_source="oidc",
                    external_id=None, link_provider_id=staff))
    assert door(client, "sam@partner.test") == doors.Door("oidc", (staff,))
    answer = name_step(client, "sam@partner.test")
    assert (away(answer) or "").startswith(f"/auth/oidc/{staff}/start?")


def test_an_account_goes_by_its_own_source_and_only_a_name_without_one_by_its_domain(site):
    """Review of plan 15, I2: a directory account typed by its e-mail in a provider's domain."""
    client = site
    staff = provider(client, domains=["demo.flowyard", "corp.test"])
    with client.app.state.database.session() as db:
        db.add(User(email="omar@demo.flowyard", name="Omar", instance_role="member", auth_source="ldap",
                    external_id="uid=omar,ou=people,dc=demo,dc=flowyard"))
        db.add(User(email="old@corp.test", name="Old", instance_role="member", auth_source="oidc",
                    external_id="https://idp.example.test/gone|old-1"))
    assert door(client, "omar@demo.flowyard") == doors.Door("ldap")
    assert door(client, "old@corp.test") == doors.Door("ldap")  # its own provider is gone: not another one
    assert door(client, "new@corp.test") == doors.Door("oidc", (staff,))
    assert door(client, "New@CORP.test") == doors.Door("oidc", (staff,))


def test_a_local_door_takes_the_directory_time_and_a_directory_door_the_local_one(site, monkeypatch):
    """Review of plan 15, I1: the time of a wrong password tells no door from another."""
    client = site
    real = ldap.directory_for
    seen = {"found": [], "bound": []}

    def spied(*args):
        directory = real(*args)

        class Spy:
            def find_user(self, username):
                seen["found"].append(username)
                return directory.find_user(username)

            def bind_as(self, entry, password):
                seen["bound"].append(password)
                return directory.bind_as(entry, password)

            def groups_of(self, entry):
                return directory.groups_of(entry)

        return Spy()

    monkeypatch.setattr(ldap, "directory_for", spied)
    hashed = []
    real_verify = accounts.verify_password
    monkeypatch.setattr(accounts, "verify_password", lambda password, stored: hashed.append(stored) or
                        real_verify(password, stored))
    post(client, "lena@demo.flowyard", "wrong-local-1")
    assert seen["found"] == ["lena@demo.flowyard"] and "wrong-local-1" not in seen["bound"]  # never the password
    hashed.clear()
    post(client, "omar", "wrong-ldap-1")
    assert None in hashed  # the time of a local check


def test_after_a_failed_provider_sign_in_the_page_asks_for_the_name(site):
    """Review of plan 15, I3."""
    client = site
    staff = provider(client, domains=["corp.test"])
    answer = client.get(f"/auth/oidc/{staff}/callback", params={"code": "x", "state": "forged"})
    assert 'name="step" value="name"' in answer.text and 'name="password"' not in answer.text


def test_the_buttons_of_several_providers_carry_the_page_and_the_hint(site):
    """Review of plan 15, M4."""
    client = site
    first = provider(client, domains=["corp.test"])
    provider(client, "Partner SSO", "https://idp.example.test/partner", domains=["corp.test"])
    page = name_step(client, "kim@corp.test", "/projects").text
    assert f'href="/auth/oidc/{first}/start?next=%2Fprojects&amp;login_hint=kim%40corp.test"' in page
