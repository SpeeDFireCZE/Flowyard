# SPDX-License-Identifier: AGPL-3.0-or-later
"""Accounts from an LDAP directory or an OpenID Connect provider (flowyard.auth.external; design of
sign-in through LDAP and OpenID Connect, S3-S6, S11-S15, S18 and section 4):

- the first sign-in creates a member without a password, or links an OIDC account an admin created
  beforehand (only through its provider, only with a verified e-mail equal to its own); a later one
  finds the account by (source, external id), never by the e-mail (S12);
- an e-mail another account has is refused and never merged; an unverified e-mail neither creates
  nor links an account (S3, S12);
- required groups and allowed domains must both hold, at every sign-in (S13, Review Focus 2);
- the mappings add and remove only the memberships they make; manual ones stay; a source that sent
  no groups changes nothing (S4, S5.2);
- "-> admin" rows make the source decide the role, which then cannot be changed by hand; never an
  owner (S11, S14, Review Focus 3);
- accounts from a source have no API keys of their own (S15);
- two first sign-ins at once end with one account;
- every outcome is audited (user.created_from_ldap, user.created_from_oidc, user.linked_to_oidc,
  user.sign_in_refused, group.synced, user.role_changed, user.login)."""
import dataclasses
import threading

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from flowyard import api_keys, groups, i18n, projects, users_admin, web_sessions
from flowyard.auth import external, settings
from flowyard.models import AuditEvent, Group, GroupMember, OidcProvider, Project, User, UserSession
from flowyard.roles import Forbidden
from flowyard.secret_box import SecretBox
from tests.test_users_admin import _user

BOX = SecretBox([Fernet.generate_key().decode()])
SYSTEM = users_admin.SYSTEM
IP = "10.0.0.9"
ISSUER = "https://idp.example.com/realms/staff"
OTHER_ISSUER = "https://login.example.org"
PEOPLE = "ou=people,dc=example,dc=com"
OPS_DN = "cn=ops,ou=groups,dc=example,dc=com"
ADMINS_DN = "cn=admins,ou=groups,dc=example,dc=com"
STAFF_DN = "cn=staff,ou=groups,dc=example,dc=com"
ROLE_FROM_SOURCE = "The directory decides this account's role."
EMAIL_TAKEN = "A user with this email address exists already."
OPTION_UNKNOWN = "Choose one of the options."
ACCOUNT_FORBIDDEN = "You can't change this account."


@pytest.fixture
def world(database):
    """Olivia owns the instance, Adam is an admin, Mia a local member (mia@example.com). The groups
    Ops, Sales and Kitchen exist. LDAP is on: cn=ops maps to Ops, cn=admins to the role admin. The
    provider Staff SSO is on: it allows the domain example.com, maps the claim "ops" to Ops and
    "flowyard-admins" to admin. Another provider, Partner SSO, allows example.org."""
    with database.session() as db:
        people = {key: _user(db, key, name, role) for key, name, role in (
            ("owner", "Olivia", "admin"), ("admin", "Adam", "admin"), ("mia", "Mia", "member"))}
        found = {name: groups.create(db, people["owner"], name=name, description="", may_have_api_keys=False).id
                 for name in ("Ops", "Sales", "Kitchen")}
    with database.session() as db:
        settings.save_ldap(db, SYSTEM, {"enabled": True, "base_dn": PEOPLE, "mappings": [
            {"group": OPS_DN, "group_id": found["Ops"]}, {"group": ADMINS_DN, "role": "admin"}]},
            box=BOX, ip=None, demo=True)
        staff = _provider(db, "Staff SSO", ISSUER, allowed_domains=["example.com"], mappings=[
            {"claim": "ops", "group_id": found["Ops"]}, {"claim": "flowyard-admins", "role": "admin"}])
        partner = _provider(db, "Partner SSO", OTHER_ISSUER, allowed_domains=["example.org"])
    return {**people, "groups": found, "staff": staff, "partner": partner}


def _provider(db, name, issuer, **fields) -> int:
    provider = OidcProvider(name=name, issuer=issuer, client_id="flowyard", enabled=True, **fields)
    db.add(provider)
    db.flush()
    return provider.id


def _change_provider(database, provider_id, **fields) -> None:
    with database.session() as db:
        provider = db.get(OidcProvider, provider_id)
        for field, value in fields.items():
            setattr(provider, field, value)


def _change_ldap(database, **changes) -> None:
    with database.session() as db:
        settings.save_ldap(db, SYSTEM, changes, box=BOX, ip=None, demo=True)


def _ldap(uid="lena", *, groups=(OPS_DN,), email=None, name=None, verified=True):
    return external.Identity(source="ldap", provider_id=None, external_id=f"uid={uid},{PEOPLE}",
                             email=f"{uid}@example.com" if email is None else email, email_verified=verified,
                             name=name or uid.title(), groups=None if groups is None else list(groups))


def _oidc(provider_id, subject="s-1", *, issuer=ISSUER, email="nora@example.com", verified=True, groups=("ops",),
          name="Nora"):
    return external.Identity(source="oidc", provider_id=provider_id, external_id=f"{issuer}|{subject}",
                             email=email, email_verified=verified, name=name,
                             groups=None if groups is None else list(groups))


def _rules(db, identity) -> external.Rules:
    if identity.source == "ldap":
        return external.rules_for_ldap(settings.load_ldap(db))
    return external.rules_for_provider(db.get(OidcProvider, identity.provider_id))


def _attempt(database, identity, rules=None) -> int | str:
    """The id of the account that signed in, or the reason of the refusal (whose audit event the
    session commits, as the sign-in pages must)."""
    with database.session() as db:
        try:
            return external.sign_in(db, identity, rules or _rules(db, identity), ip=IP).id
        except external.Refused as refused:
            return refused.reason


def _account(database, user_id) -> User:
    with database.session() as db:
        return db.get(User, user_id)


def _accounts(database) -> int:
    with database.session() as db:
        return db.scalar(select(func.count()).select_from(User))


def _memberships(database, user_id) -> dict[str, str]:
    """{group name: source of the membership}."""
    with database.session() as db:
        return dict(db.execute(select(Group.name, GroupMember.source).join(GroupMember, GroupMember.group_id == Group.id)
                               .where(GroupMember.user_id == user_id)).all())


def _events(database, *actions) -> list[tuple]:
    with database.session() as db:
        query = select(AuditEvent).order_by(AuditEvent.id)
        if actions:
            query = query.where(AuditEvent.action.in_(actions))
        return [(event.action, event.actor_id, event.actor_email, event.target_type, event.target_id, event.details,
                 event.ip) for event in db.scalars(query)]


def _sessions(database, user_id) -> int:
    with database.session() as db:
        return db.scalar(select(func.count()).select_from(UserSession).where(UserSession.user_id == user_id))


def _signed_in(database, user_id) -> None:
    with database.session() as db:
        web_sessions.create_session(db, db.get(User, user_id), max_age=web_sessions.DEFAULT_EXTERNAL_MAX_AGE,
                                    ip=None, user_agent=None)


# --- the first sign-in ----------------------------------------------------------------------------

def test_the_first_ldap_sign_in_creates_a_member_without_a_password(database, world):
    lena_id = _attempt(database, _ldap("lena", groups=[], name="Lena Svoboda"))
    lena = _account(database, lena_id)
    assert (lena.email, lena.name, lena.auth_source, lena.external_id, lena.password_hash, lena.instance_role,
            lena.disabled) == ("lena@example.com", "Lena Svoboda", "ldap", f"uid=lena,{PEOPLE}", None, "member", False)
    assert lena.last_login_at is not None
    with database.session() as db:
        assert db.scalar(select(Project.id).where(Project.kind == "personal", Project.owner_user_id == lena_id))
    assert _events(database, "user.created_from_ldap", "user.login") == [
        ("user.created_from_ldap", lena_id, "lena@example.com", "user", str(lena_id),
         {"email": "lena@example.com", "name": "Lena Svoboda", "external_id": f"uid=lena,{PEOPLE}"}, IP),
        ("user.login", lena_id, "lena@example.com", None, None, {"source": "ldap"}, IP)]


def test_a_later_sign_in_finds_the_account_by_the_entry_never_by_the_email(database, world):
    """S12: the entry (its normalized DN) names the account; a new e-mail in the directory changes
    neither the account it is nor its stored address."""
    lena_id = _attempt(database, _ldap("lena"))
    again = external.Identity(source="ldap", provider_id=None, external_id="UID=Lena , OU=People,DC=Example,DC=com",
                              email="lena.svoboda@example.com", email_verified=True, name="Lena", groups=[OPS_DN])
    assert _attempt(database, again) == lena_id
    assert _account(database, lena_id).email == "lena@example.com"
    assert _accounts(database) == 4


def test_the_first_oidc_sign_in_creates_an_account_named_by_issuer_and_subject(database, world):
    nora_id = _attempt(database, _oidc(world["staff"], email="Nora@Example.COM"))
    nora = _account(database, nora_id)
    assert (nora.email, nora.name, nora.auth_source, nora.external_id, nora.password_hash, nora.instance_role) == \
        ("nora@example.com", "Nora", "oidc", f"{ISSUER}|s-1", None, "member")
    assert _events(database, "user.created_from_oidc") == [
        ("user.created_from_oidc", nora_id, "nora@example.com", "user", str(nora_id),
         {"email": "nora@example.com", "name": "Nora", "external_id": f"{ISSUER}|s-1",
          "provider_id": world["staff"]}, IP)]
    assert _events(database, "user.login")[-1][5] == {"source": "oidc", "provider_id": world["staff"]}
    assert _attempt(database, _oidc(world["staff"], email="nora.new@example.com")) == nora_id


def test_a_name_that_does_not_fit_falls_back_to_the_email(database, world):
    lena_id = _attempt(database, _ldap("lena", name="Lena\x00"))
    assert _account(database, lena_id).name == "lena"
    leo_id = _attempt(database, _ldap("leo", name="  Leo   Novak  " + "x" * 300))
    assert _account(database, leo_id).name == ("Leo Novak " + "x" * 300)[:200]


def test_a_provider_without_groups_or_domains_creates_no_accounts(database, world):
    """S3 and M17: without either limit only an account an admin created beforehand gets in."""
    _change_provider(database, world["staff"], allowed_domains=[], required_groups=[])
    assert _attempt(database, _oidc(world["staff"])) == "not_allowed"
    assert _accounts(database) == 3


@pytest.mark.parametrize("email", [None, "", "not-an-address", "nora@example.com\n"])
def test_an_identity_without_a_usable_email_gets_no_account(database, world, email):
    assert _attempt(database, _oidc(world["staff"], email=email)) == "email_not_verified"
    assert _attempt(database, _ldap("lena", email=email or "")) == "email_not_verified"
    assert _accounts(database) == 3


def test_an_unverified_email_creates_no_account_unless_the_provider_is_trusted(database, world):
    """S12: email_verified false refuses; the switch for providers that never send it lets it in."""
    assert _attempt(database, _oidc(world["staff"], verified=False)) == "email_not_verified"
    assert _accounts(database) == 3
    _change_provider(database, world["staff"], trust_email_without_verified=True)
    nora_id = _attempt(database, _oidc(world["staff"], verified=False))
    assert _account(database, nora_id).external_id == f"{ISSUER}|s-1"


@pytest.mark.parametrize("email", ["mia@example.com", "MIA@Example.com "])
def test_an_email_of_another_account_is_refused_never_merged(database, world, email):
    """S3: the address of Mia's local account is refused through LDAP and a provider alike; her
    account stays as it was and the refusal names it."""
    mia = world["mia"]
    assert _attempt(database, _oidc(world["staff"], email=email)) == "email_conflict"
    assert _attempt(database, _ldap("mia2", email=email)) == "email_conflict"
    stored = _account(database, mia.id)
    assert (stored.auth_source, stored.external_id, stored.password_hash is not None) == ("local", None, True)
    assert _accounts(database) == 3
    assert [(action, actor, actor_email, target_type, target, details["reason"], details["source"])
            for action, actor, actor_email, target_type, target, details, _ip in
            _events(database, "user.sign_in_refused")] == [
        ("user.sign_in_refused", None, "mia@example.com", "user", str(mia.id), "email_conflict", "oidc"),
        ("user.sign_in_refused", None, "mia@example.com", "user", str(mia.id), "email_conflict", "ldap")]


def test_a_refusal_is_audited_with_the_source_and_the_entry(database, world):
    _change_provider(database, world["staff"], allowed_domains=[])
    _attempt(database, _oidc(world["staff"]))
    assert _events(database, "user.sign_in_refused") == [
        ("user.sign_in_refused", None, "nora@example.com", None, None,
         {"reason": "not_allowed", "source": "oidc", "provider_id": world["staff"], "external_id": f"{ISSUER}|s-1"},
         IP)]


# --- an account created beforehand (M17, R5) -----------------------------------------------------

def _created_beforehand(database, world, email="nora@example.com", provider="staff") -> int:
    with database.session() as db:
        return users_admin.create_oidc_account(db, world["admin"], email=email, name="Nora",
                                               provider_id=world[provider], ip="10.0.0.1").id


def test_an_admin_creates_an_oidc_account_beforehand(database, world):
    nora_id = _created_beforehand(database, world, email=" Nora@Example.com")
    nora = _account(database, nora_id)
    assert (nora.email, nora.name, nora.auth_source, nora.external_id, nora.password_hash, nora.instance_role,
            nora.link_provider_id) == ("nora@example.com", "Nora", "oidc", None, None, "member", world["staff"])
    with database.session() as db:
        assert db.scalar(select(Project.id).where(Project.kind == "personal", Project.owner_user_id == nora_id))
    assert _events(database, "user.created")[-1] == (
        "user.created", world["admin"].id, "admin@example.com", "user", str(nora_id),
        {"email": "nora@example.com", "name": "Nora", "role": "member", "via": "admin", "source": "oidc",
         "provider_id": world["staff"]}, "10.0.0.1")


def test_an_oidc_account_beforehand_is_checked_like_a_local_one(database, world):
    with database.session() as db, pytest.raises(Forbidden) as refused:
        users_admin.create_oidc_account(db, world["mia"], email="nora@example.com", name="Nora",
                                        provider_id=world["staff"], ip=None)
    assert str(refused.value) == ACCOUNT_FORBIDDEN
    with database.session() as db, pytest.raises(projects.Invalid) as invalid:
        users_admin.create_oidc_account(db, world["admin"], email="MIA@example.com", name="", provider_id=999999,
                                        ip=None)
    assert [(problem.field, problem.message) for problem in invalid.value.problems] == [
        ("name", "Enter a name."), ("email", EMAIL_TAKEN), ("provider_id", OPTION_UNKNOWN)]
    with database.session() as db, pytest.raises(projects.Invalid) as invalid:
        users_admin.create_oidc_account(db, SYSTEM, email="nora", name="Nora", provider_id=0, ip=None)
    assert [problem.field for problem in invalid.value.problems] == ["email", "provider_id"]
    assert _accounts(database) == 3


def test_a_provider_deleted_meanwhile_is_no_option(database, world, monkeypatch):
    """The provider is gone between the check and the insert: its foreign key says so, not EMAIL_TAKEN."""
    real, calls = users_admin._provider_exists, []

    def there_at_first(db, provider_id):
        calls.append(provider_id)
        return len(calls) == 1 or real(db, provider_id)

    monkeypatch.setattr(users_admin, "_provider_exists", there_at_first)
    with database.session() as db, pytest.raises(projects.Invalid) as invalid:
        users_admin.create_oidc_account(db, world["admin"], email="nora@example.com", name="Nora", provider_id=999999)
    assert [(problem.field, problem.message) for problem in invalid.value.problems] == [("provider_id", OPTION_UNKNOWN)]
    assert _accounts(database) == 3


def test_an_account_created_beforehand_is_linked_at_its_first_sign_in(database, world):
    """R5: through its provider, with a verified e-mail equal to its own (in another case too), the
    account gets the provider's issuer and subject and is the one that signs in from then on."""
    nora_id = _created_beforehand(database, world)
    assert _attempt(database, _oidc(world["staff"], email="NORA@example.com")) == nora_id
    nora = _account(database, nora_id)
    assert (nora.external_id, nora.link_provider_id, nora.email) == (f"{ISSUER}|s-1", None, "nora@example.com")
    assert _events(database, "user.linked_to_oidc") == [
        ("user.linked_to_oidc", nora_id, "nora@example.com", "user", str(nora_id),
         {"provider_id": world["staff"], "external_id": f"{ISSUER}|s-1"}, IP)]
    assert _attempt(database, _oidc(world["staff"], email="nora@elsewhere.example.com")) == "not_allowed"
    assert _attempt(database, _oidc(world["staff"], email="nora.svoboda@example.com")) == nora_id
    assert _accounts(database) == 4


def test_an_account_created_beforehand_gets_in_where_nobody_else_would(database, world):
    """S3: a provider without groups or domains creates no accounts, but links one made beforehand."""
    _change_provider(database, world["staff"], allowed_domains=[])
    nora_id = _created_beforehand(database, world)
    assert _attempt(database, _oidc(world["staff"], "s-2", email="other@example.com")) == "not_allowed"
    assert _attempt(database, _oidc(world["staff"])) == nora_id


def test_an_account_created_beforehand_needs_a_verified_email(database, world):
    """S12, also where no domain asks for one (the provider limits nothing)."""
    _change_provider(database, world["staff"], allowed_domains=[])
    nora_id = _created_beforehand(database, world)
    assert _attempt(database, _oidc(world["staff"], verified=False)) == "email_not_verified"
    assert _account(database, nora_id).external_id is None
    assert _events(database, "user.sign_in_refused")[-1][3:5] == ("user", str(nora_id))


def test_an_account_created_beforehand_links_only_through_its_provider(database, world):
    nora_id = _created_beforehand(database, world, email="nora@example.org", provider="partner")
    assert _attempt(database, _oidc(world["staff"], email="nora@example.org")) == "not_allowed"  # S13: the domain
    _change_provider(database, world["staff"], allowed_domains=["example.org"])
    assert _attempt(database, _oidc(world["staff"], email="nora@example.org")) == "email_conflict"
    nora = _account(database, nora_id)
    assert (nora.external_id, nora.link_provider_id) == (None, world["partner"])
    assert _attempt(database, _oidc(world["partner"], issuer=OTHER_ISSUER, email="nora@example.org")) == nora_id


def test_an_account_created_beforehand_still_meets_the_required_groups(database, world):
    """S13 holds for an account created beforehand too."""
    _change_provider(database, world["staff"], allowed_domains=[], required_groups=["staff"])
    nora_id = _created_beforehand(database, world)
    assert _attempt(database, _oidc(world["staff"], groups=["ops"])) == "not_allowed"
    assert _account(database, nora_id).external_id is None
    assert _attempt(database, _oidc(world["staff"], groups=["ops", "staff"])) == nora_id


def test_a_disabled_account_created_beforehand_is_not_linked(database, world):
    nora_id = _created_beforehand(database, world)
    with database.session() as db:
        users_admin.disable(db, world["admin"], nora_id)
    assert _attempt(database, _oidc(world["staff"])) == "disabled"
    assert _account(database, nora_id).external_id is None


# --- S13: groups and domains, at every sign-in -----------------------------------------------------

@pytest.mark.parametrize(("email", "claims", "outcome"), [
    ("nora@example.com", ["staff"], "created"),
    ("nora@example.com", ["ops", "contractors"], "created"),
    ("nora@example.org", ["staff"], "not_allowed"),
    ("nora@sub.example.com", ["staff"], "not_allowed"),
    ("nora@notexample.com", ["staff"], "not_allowed"),
    ("nora@example.com", ["ops"], "not_allowed"),
    ("nora@example.com", [], "not_allowed"),
    ("nora@example.com", None, "not_allowed"),
])
def test_required_groups_and_allowed_domains_must_both_hold(database, world, email, claims, outcome):
    """S13: one of the required groups and an allowed domain; a source that sent no groups meets no
    required group."""
    _change_provider(database, world["staff"], required_groups=["staff", "contractors"])
    found = _attempt(database, _oidc(world["staff"], email=email, groups=claims))
    assert (found if isinstance(found, str) else "created") == outcome
    assert _accounts(database) == (4 if outcome == "created" else 3)


def test_the_domain_counts_only_with_a_verified_email(database, world):
    _change_provider(database, world["staff"], required_groups=["staff"])
    assert _attempt(database, _oidc(world["staff"], verified=False, groups=["staff"])) == "email_not_verified"


def test_somebody_out_of_the_required_group_is_refused_at_the_next_sign_in(database, world):
    """Review Focus 2: Nora leaves the group "staff" at the provider. Her next sign-in is refused,
    her account stays as it is, and the sessions she has end now (at the latest they would after
    FLOWYARD_EXTERNAL_SESSION_HOURS). Back in the group, she gets in again."""
    _change_provider(database, world["staff"], required_groups=["staff"])
    nora_id = _attempt(database, _oidc(world["staff"], groups=["staff", "ops"]))
    _signed_in(database, nora_id)
    assert _attempt(database, _oidc(world["staff"], groups=["ops"])) == "not_allowed"
    nora = _account(database, nora_id)
    assert (nora.disabled, nora.instance_role, _memberships(database, nora_id)) == (False, "member", {"Ops": f"oidc:{world['staff']}"})
    assert _sessions(database, nora_id) == 0
    assert _events(database, "user.sign_in_refused")[-1] == (
        "user.sign_in_refused", nora_id, "nora@example.com", "user", str(nora_id),
        {"reason": "not_allowed", "source": "oidc", "provider_id": world["staff"], "external_id": f"{ISSUER}|s-1",
         "sessions_ended": 1}, IP)
    assert _attempt(database, _oidc(world["staff"], email="nora@example.org", groups=["staff"])) == "not_allowed"
    assert _attempt(database, _oidc(world["staff"], groups=["staff"])) == nora_id


def test_the_required_ldap_group_is_checked_at_every_sign_in(database, world):
    """S13 for LDAP: the required group, by its normalized DN (S18)."""
    _change_ldap(database, required_group="CN=Staff, OU=Groups, DC=Example, DC=com")
    assert _attempt(database, _ldap("lena", groups=[OPS_DN])) == "not_allowed"
    assert _accounts(database) == 3
    lena_id = _attempt(database, _ldap("lena", groups=["cn=STAFF,ou=groups,dc=example,dc=com"]))
    assert _account(database, lena_id).auth_source == "ldap"
    assert _attempt(database, _ldap("lena", groups=[])) == "not_allowed"
    assert _attempt(database, _ldap("lena", groups=None)) == "not_allowed"
    assert _attempt(database, _ldap("lena", groups=[STAFF_DN])) == lena_id


def test_a_disabled_account_is_refused_and_left_as_it_is(database, world):
    lena_id = _attempt(database, _ldap("lena", groups=[OPS_DN]))
    with database.session() as db:
        users_admin.disable(db, world["admin"], lena_id)
    assert _attempt(database, _ldap("lena", groups=[ADMINS_DN])) == "disabled"
    lena = _account(database, lena_id)
    assert (lena.disabled, lena.instance_role, _memberships(database, lena_id)) == (True, "member", {"Ops": "ldap"})


def test_a_source_turned_off_signs_nobody_in(database, world):
    """A sign-in that was under way when LDAP or the provider was turned off (S16) is refused."""
    lena_id = _attempt(database, _ldap("lena"))
    _change_ldap(database, enabled=False)
    assert _attempt(database, _ldap("lena")) == "not_allowed"
    _change_provider(database, world["staff"], enabled=False)
    assert _attempt(database, _oidc(world["staff"])) == "not_allowed"
    assert _accounts(database) == 4 and _account(database, lena_id).disabled is False


def test_an_identity_must_belong_to_its_provider(database, world):
    """The account of a provider is "<its issuer>|<subject>": another issuer through it is refused."""
    assert _attempt(database, _oidc(world["staff"], issuer=OTHER_ISSUER)) == "not_allowed"
    assert _attempt(database, _oidc(world["staff"], issuer=ISSUER + "x")) == "not_allowed"
    assert _attempt(database, _oidc(world["staff"], "")) == "not_allowed"
    assert _accounts(database) == 3


def test_an_entry_that_is_no_dn_is_refused(database, world):
    identity = external.Identity(source="ldap", provider_id=None, external_id="not a dn", email="lena@example.com",
                                 email_verified=True, name="Lena", groups=[])
    assert _attempt(database, identity) == "not_allowed"


def test_an_external_id_longer_than_1000_bytes_is_refused(database, world):
    """R8: the unique index of PostgreSQL holds an external id of 1000 bytes, not more."""
    longest = dataclasses.replace(_ldap("lena", groups=[]), external_id="uid=" + "ž" * 498)
    assert len(longest.external_id.encode()) == 1000
    lena_id = _attempt(database, longest)
    assert _account(database, lena_id).external_id == longest.external_id
    too_long = dataclasses.replace(_ldap("leo", groups=[]), external_id=longest.external_id + "a")
    assert _attempt(database, too_long) == "not_allowed"
    assert _events(database, "user.sign_in_refused")[-1][5]["external_id"] == too_long.external_id[:200]
    oidc = _oidc(world["staff"], "x" * (1000 - len(ISSUER)))
    assert len(oidc.external_id.encode()) == 1001
    assert _attempt(database, oidc) == "not_allowed"
    assert _accounts(database) == 4


def test_a_wrong_identity_is_a_programming_error():
    with pytest.raises(ValueError):
        external.Identity(source="saml", provider_id=None, external_id="x", email=None, email_verified=False,
                          name=None, groups=None)
    with pytest.raises(ValueError):
        external.Identity(source="oidc", provider_id=None, external_id="x", email=None, email_verified=False,
                          name=None, groups=None)
    with pytest.raises(ValueError):
        external.Identity(source="ldap", provider_id=1, external_id="x", email=None, email_verified=False,
                          name=None, groups=None)


# --- S4: the mappings --------------------------------------------------------------------------------

def test_the_mappings_add_and_remove_only_their_memberships(database, world):
    """Lena comes in through cn=ops and gets Ops from LDAP. Adam puts her into Sales and Kitchen by
    hand. When the directory takes cn=ops away, Ops goes; Sales and Kitchen stay."""
    found = world["groups"]
    lena_id = _attempt(database, _ldap("lena", groups=[OPS_DN, "cn=nothing,dc=example,dc=com"]))
    assert _memberships(database, lena_id) == {"Ops": "ldap"}
    with database.session() as db:
        groups.add_member(db, world["admin"], found["Sales"], lena_id)
        groups.add_member(db, world["admin"], found["Kitchen"], lena_id)
    assert _attempt(database, _ldap("lena", groups=[])) == lena_id
    assert _memberships(database, lena_id) == {"Sales": "manual", "Kitchen": "manual"}
    assert _attempt(database, _ldap("lena", groups=["CN=Ops,OU=Groups,DC=example,DC=com"])) == lena_id
    assert _memberships(database, lena_id) == {"Ops": "ldap", "Sales": "manual", "Kitchen": "manual"}


def test_a_manual_membership_in_a_mapped_group_stays(database, world):
    lena_id = _attempt(database, _ldap("lena", groups=[]))
    with database.session() as db:
        groups.add_member(db, world["admin"], world["groups"]["Ops"], lena_id)
    for claims in ([OPS_DN], [], [OPS_DN]):
        assert _attempt(database, _ldap("lena", groups=claims)) == lena_id
        assert _memberships(database, lena_id) == {"Ops": "manual"}


def test_a_source_that_sent_no_groups_changes_no_membership_and_no_role(database, world):
    """S5.2: no answer about the groups is no answer; an empty list is "none"."""
    lena_id = _attempt(database, _ldap("lena", groups=[OPS_DN, ADMINS_DN]))
    before = _events(database)
    assert _attempt(database, _ldap("lena", groups=None)) == lena_id
    assert (_memberships(database, lena_id), _account(database, lena_id).instance_role) == ({"Ops": "ldap"}, "admin")
    assert [event[0] for event in _events(database)[len(before):]] == ["user.login"]
    assert _attempt(database, _ldap("lena", groups=[])) == lena_id
    assert (_memberships(database, lena_id), _account(database, lena_id).instance_role) == ({}, "member")


def test_a_membership_whose_mapping_is_gone_goes_too(database, world):
    """A membership the source made belongs to the source: without its mapping row it goes."""
    lena_id = _attempt(database, _ldap("lena", groups=[OPS_DN]))
    _change_ldap(database, mappings=[{"group": ADMINS_DN, "role": "admin"}])
    assert _attempt(database, _ldap("lena", groups=[OPS_DN])) == lena_id
    assert _memberships(database, lena_id) == {}


def test_the_memberships_of_a_provider_are_its_own(database, world):
    staff = world["staff"]
    _change_provider(database, staff, mappings=[{"claim": "ops", "group_id": world["groups"]["Ops"]},
                                                {"claim": "sales", "group_id": world["groups"]["Sales"]},
                                                {"claim": "gone", "group_id": 999999}])
    nora_id = _attempt(database, _oidc(staff, groups=["ops", "sales", "gone", "OPS"]))
    assert _memberships(database, nora_id) == {"Ops": f"oidc:{staff}", "Sales": f"oidc:{staff}"}
    assert _attempt(database, _oidc(staff, groups=["Sales"])) == nora_id  # a claim is compared exactly
    assert _memberships(database, nora_id) == {}


def test_the_sync_records_what_it_added_and_removed(database, world):
    found = world["groups"]
    _change_ldap(database, mappings=[{"group": OPS_DN, "group_id": found["Ops"]},
                                     {"group": STAFF_DN, "group_id": found["Sales"]}])
    lena_id = _attempt(database, _ldap("lena", groups=[OPS_DN]))
    assert _attempt(database, _ldap("lena", groups=[STAFF_DN])) == lena_id
    assert _attempt(database, _ldap("lena", groups=[STAFF_DN])) == lena_id
    assert _events(database, "group.synced") == [
        ("group.synced", lena_id, "lena@example.com", "user", str(lena_id),
         {"source": "ldap", "added": [{"id": found["Ops"], "name": "Ops"}], "removed": []}, IP),
        ("group.synced", lena_id, "lena@example.com", "user", str(lena_id),
         {"source": "ldap", "added": [{"id": found["Sales"], "name": "Sales"}],
          "removed": [{"id": found["Ops"], "name": "Ops"}]}, IP)]


# --- S14 and S11: the role -----------------------------------------------------------------------

def test_the_admin_rows_decide_the_role_at_every_sign_in(database, world):
    lena_id = _attempt(database, _ldap("lena", groups=[ADMINS_DN]))
    assert _account(database, lena_id).instance_role == "admin"
    _signed_in(database, lena_id)
    assert _attempt(database, _ldap("lena", groups=[OPS_DN])) == lena_id
    assert _account(database, lena_id).instance_role == "member"
    assert _sessions(database, lena_id) == 0  # R3: a new role ends the account's sessions
    assert [details for action, *_rest, details, _ip in _events(database, "user.role_changed")] == [
        {"from": "member", "to": "admin", "source": "ldap", "sessions_ended": 0},
        {"from": "admin", "to": "member", "source": "ldap", "sessions_ended": 1}]


def test_without_admin_rows_the_role_is_left_alone(database, world):
    _change_ldap(database, mappings=[{"group": OPS_DN, "group_id": world["groups"]["Ops"]}])
    lena_id = _attempt(database, _ldap("lena", groups=[ADMINS_DN]))
    assert _account(database, lena_id).instance_role == "member"
    with database.session() as db:
        users_admin.set_role(db, world["owner"], lena_id, "admin")
    assert _attempt(database, _ldap("lena", groups=[])) == lena_id
    assert _account(database, lena_id).instance_role == "admin"


def test_a_provider_makes_admins_through_its_claim(database, world):
    nora_id = _attempt(database, _oidc(world["staff"], groups=["flowyard-admins"]))
    assert _account(database, nora_id).instance_role == "admin"
    assert _attempt(database, _oidc(world["staff"], groups=["ops"])) == nora_id
    assert _account(database, nora_id).instance_role == "member"


def test_no_source_makes_an_owner(database, world):
    """Review Focus 3 and S11: a mapping row "-> owner" written past the checks counts for nothing,
    a Mapping cannot say owner, and nobody gives an account from a source the role owner."""
    with database.session() as db:
        db.get(OidcProvider, world["staff"]).mappings = [{"claim": "boss", "role": "owner"},
                                                         {"claim": "flowyard-admins", "role": "admin"}]
        rules = external.rules_for_provider(db.get(OidcProvider, world["staff"]))
    assert [(mapping.value, mapping.role) for mapping in rules.mappings] == [("flowyard-admins", "admin")]
    nora_id = _attempt(database, _oidc(world["staff"], groups=["boss"]))
    assert _account(database, nora_id).instance_role == "member"
    with pytest.raises(ValueError):
        external.Mapping("boss", role="owner")
    with pytest.raises(ValueError):
        external.Mapping("boss")
    with database.session() as db, pytest.raises(projects.Invalid):
        users_admin.set_role(db, SYSTEM, nora_id, "owner")
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(User).where(User.auth_source != "local",
                                                                     User.instance_role == "owner")) == 0


def test_the_role_from_a_source_is_locked_by_hand(database, world):
    """R4: with "-> admin" rows the source decides the role (role_managed_by_source); set_role
    refuses a change, Settings offers none. Without such rows, and for a local account, it may."""
    lena_id = _attempt(database, _ldap("lena", groups=[]))
    nora_id = _attempt(database, _oidc(world["staff"], groups=[]))
    beforehand = _created_beforehand(database, world, email="kim@example.com")
    with database.session() as db:
        accounts = {key: db.get(User, user_id) for key, user_id in (
            ("lena", lena_id), ("nora", nora_id), ("kim", beforehand), ("mia", world["mia"].id))}
        assert {key: external.role_managed_by_source(db, user) for key, user in accounts.items()} == \
            {"lena": True, "nora": True, "kim": True, "mia": False}
        assert users_admin.actions(db, world["owner"])[lena_id].roles == ()
    for user_id in (lena_id, nora_id):
        with database.session() as db, pytest.raises(Forbidden) as refused:
            users_admin.set_role(db, world["owner"], user_id, "admin")
        assert str(refused.value) == ROLE_FROM_SOURCE
    with database.session() as db:
        assert not users_admin.set_role(db, world["owner"], lena_id, "member").changed  # nothing to change
    assert _account(database, lena_id).instance_role == "member"
    _change_ldap(database, mappings=[])
    _change_provider(database, world["staff"], mappings=[])
    with database.session() as db:
        assert not external.role_managed_by_source(db, db.get(User, lena_id))
        assert users_admin.actions(db, world["owner"])[lena_id].roles == ("admin", "member")
        assert users_admin.set_role(db, world["owner"], lena_id, "admin").changed
        assert users_admin.set_role(db, world["owner"], nora_id, "admin").changed


def test_the_lock_follows_the_provider_of_the_account(database, world):
    nora_id = _attempt(database, _oidc(world["staff"], groups=[]))
    kim_id = _created_beforehand(database, world, email="kim@example.org", provider="partner")
    with database.session() as db:
        db.execute(OidcProvider.__table__.delete().where(OidcProvider.id == world["staff"]))
    with database.session() as db:
        nora, kim = db.get(User, nora_id), db.get(User, kim_id)
        assert (external.provider_of(db, nora), external.role_managed_by_source(db, nora)) == (None, False)
        assert external.provider_of(db, kim).id == world["partner"]


def test_the_sentence_of_the_lock_is_translated():
    assert i18n.translate(ROLE_FROM_SOURCE, "cs") == "Roli řídí adresář."
    assert i18n.translate(ROLE_FROM_SOURCE, "en") == ROLE_FROM_SOURCE


# --- S15: no API keys of their own ---------------------------------------------------------------

def test_accounts_from_a_source_have_no_api_keys_of_their_own(database, world):
    """R6: even as admins, and with an exception that would allow them."""
    lena_id = _attempt(database, _ldap("lena", groups=[ADMINS_DN]))
    nora_id = _attempt(database, _oidc(world["staff"], groups=["flowyard-admins"]))
    with database.session() as db:
        for user_id in (lena_id, nora_id):
            user = db.get(User, user_id)
            user.api_keys_override = "allow"
            assert user.instance_role == "admin" and not api_keys.may_own_keys(db, user)
        with pytest.raises(Forbidden):
            users_admin.set_api_keys_override(db, world["owner"], lena_id, "allow")


# --- two sign-ins at once ------------------------------------------------------------------------

def _in_a_thread(database, identity) -> tuple[threading.Thread, list[object]]:
    outcome: list[object] = []

    def run() -> None:
        try:
            outcome.append(_attempt(database, identity))
        except Exception as error:  # the test shows what went wrong
            outcome.append(f"{type(error).__name__}: {error}")

    return threading.Thread(target=run), outcome


@pytest.mark.parametrize("source", ["ldap", "oidc"])
def test_two_first_sign_ins_at_once_make_one_account(database, world, source):
    """The first sign-in has inserted the account but not committed it when the second looks: the
    second finds none, its insert meets the first one's at the unique key and it signs into that
    account instead of failing (PostgreSQL; on SQLite the first holds the write lock and the
    second waits)."""
    identity = _ldap("lena", groups=[OPS_DN]) if source == "ldap" else _oidc(world["staff"])
    thread, outcome = _in_a_thread(database, identity)
    with database.session() as other:
        first = external.sign_in(other, identity, _rules(other, identity), ip=IP)
        thread.start()
        thread.join(1)
    thread.join(30)
    assert outcome == [first.id], outcome
    assert _accounts(database) == 4
    assert list(_memberships(database, first.id)) == ["Ops"]


def test_two_sign_ins_of_one_account_at_once_sync_it_once(database, world):
    """The second sign-in waits for the account the first locked, then finds its memberships."""
    lena_id = _attempt(database, _ldap("lena", groups=[]))
    identity = _ldap("lena", groups=[OPS_DN, ADMINS_DN])
    thread, outcome = _in_a_thread(database, identity)
    with database.session() as other:
        external.sign_in(other, identity, _rules(other, identity), ip=IP)
        thread.start()
        thread.join(1)
    thread.join(30)
    assert outcome == [lena_id], outcome
    assert (_memberships(database, lena_id), _account(database, lena_id).instance_role) == ({"Ops": "ldap"}, "admin")
    assert len(_events(database, "group.synced")) == 1 and len(_events(database, "user.role_changed")) == 1
