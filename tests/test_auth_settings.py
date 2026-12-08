# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stored sign-in settings (flowyard.auth.settings): local sign-in on or off, one LDAP directory
and any number of OpenID Connect providers (design of sign-in through LDAP and OpenID Connect,
S1, S2, S11, S16 and section 4).

- only an owner of the instance (or manage.py) changes them; an admin and a member get
  roles.Forbidden and nothing is written;
- every field is checked, and a refusal names the field;
- the LDAP bind password and the client secrets are stored encrypted, an empty field keeps the
  stored one, and neither the settings as shown nor any representation or audit event holds them;
- a new target (the directory's address, security, certificate check or bind DN; the provider's
  issuer) needs the secret again, so the stored one never goes to another server (S11, Review
  Focus 3);
- turning LDAP, a provider or local sign-in off, and deleting a provider, ends the sessions of the
  accounts it signed in (S16); sessions_to_end() counts them beforehand;
- every change records its audit event, a save that changes nothing records none."""
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, func, select, update

from flowyard import accounts, instance_settings, projects, users_admin, web_sessions
from flowyard.auth import checks, settings
from flowyard.models import AuditEvent, Group, OidcProvider, Setting, User, UserSession
from flowyard.projects import FieldProblem, Invalid, NotFound
from flowyard.roles import Forbidden
from flowyard.secret_box import SecretBox

BOX = SecretBox([Fernet.generate_key().decode()])
PUBLIC = "https://flowyard.example.com"
BIND_PASSWORD = "bind-password-1"
CLIENT_SECRET = "client-secret-1"
ISSUER = "https://idp.example.com/realms/staff"
OTHER_ISSUER = "https://login.example.org"
SYSTEM = users_admin.SYSTEM

SIGN_IN_FORBIDDEN = "Only an admin of the instance changes how people sign in."
LDAP_ADDRESS = "Enter the address as ldap://host or ldaps://host, a port may follow."
LDAP_ADDRESS_MISSING = "Enter the directory's address before you turn LDAP on."
LDAPS_ADDRESS = "LDAPS needs an ldaps:// address."
LDAPS_SECURITY = "An ldaps:// address needs the security LDAPS."
OPTION_UNKNOWN = "Choose one of the options."
DN_INVALID = "Enter a DN such as {example}."
BASE_DN_MISSING = "Enter the base DN before you turn LDAP on."
USER_FILTER_MISSING = "Enter the user filter."
FILTER_FORM = "Enter one LDAP filter in parentheses, such as {example}."
USER_FILTER_PLACEHOLDER = "The filter must contain {username}."
GROUP_FILTER_PLACEHOLDER = "The filter must contain {dn} or {username}."
USER_FILTER_BRACES = "Besides {username}, the filter can have no braces."
GROUP_FILTER_BRACES = "Besides {dn} and {username}, the filter can have no braces."
ATTRIBUTE_INVALID = "Enter an attribute name such as {example}."
TOO_LONG = "This can have at most {max} characters."
NOT_ALLOWED = "This contains characters that are not allowed."
GROUP_GONE = "Choose an existing group."
NEVER_OWNER = "A directory or provider can only make an account an admin or a member."
TOO_MANY = "This can have at most {max} rows."
PASSWORD_AGAIN = "Enter the password again: the stored one goes only to the server it was entered for."
SECRET_AGAIN = "Enter the client secret again: the stored one goes only to the provider it was entered for."
NAME_MISSING = "Enter a name.#of an identity provider"
NAME_TOO_LONG = "The name can have at most {max} characters.#of an identity provider"
ISSUER_FORM = "Enter the issuer as an https:// address."
ISSUER_OR_INTERNAL = "Give the issuer, or an internal address with its path, such as http://keycloak:8080/realms/acme."
ISSUER_TAKEN = "Another provider has this issuer."
CLIENT_ID_MISSING = "Enter the client ID."
CLIENT_SECRET_MISSING = "Enter the client secret."
SCOPES_FORM = "Separate the scopes with spaces, such as {example}."
SCOPES_OPENID = "The scopes must include openid."
CLAIM_MISSING = "Enter the name of a claim, such as {example}."
DOMAIN_INVALID = "Enter domains such as {example}."
GROUP_VALUE_MISSING = "Enter the group as the provider names it."
PUBLIC_URL_NEEDED = "Set FLOWYARD_PUBLIC_URL first: the provider sends people back to that address."

VALID_LDAP = {"enabled": True, "server_url": "ldaps://ldap.example.com:636", "security": "ldaps",
              "bind_dn": "cn=flowyard,ou=services,dc=example,dc=com", "base_dn": "ou=people,dc=example,dc=com",
              "bind_password": BIND_PASSWORD}
VALID_PROVIDER = {"name": "Staff SSO", "issuer": ISSUER, "client_id": "flowyard", "client_secret": CLIENT_SECRET,
                  "enabled": True}


def _user(db, key, role="member", *, source="local", external_id=None, link_provider_id=None) -> User:
    user = User(email=f"{key}@example.com", name=key.title(), instance_role=role, auth_source=source,
                password_hash=accounts.hash_password("a-good-password-1") if source == "local" else None,
                external_id=external_id, link_provider_id=link_provider_id)
    db.add(user)
    db.flush()
    projects.ensure_personal_project(db, user)
    return user


@pytest.fixture
def people(database):
    """Olivia owns the instance and Adam is an admin, Mia a local member; Lena and Leo come from LDAP."""
    with database.session() as db:
        found = {key: _user(db, key, role) for key, role in (("olivia", "admin"), ("adam", "admin"),
                                                              ("mia", "member"))}
        found["lena"] = _user(db, "lena", source="ldap", external_id="uid=lena,ou=people,dc=example,dc=com")
        found["leo"] = _user(db, "leo", source="ldap", external_id="uid=leo,ou=people,dc=example,dc=com")
    return found


def _sign_in(database, *users: User) -> None:
    with database.session() as db:
        for user in users:
            web_sessions.create_session(db, db.get(User, user.id), max_age=timedelta(hours=1), ip=None,
                                        user_agent=None)


def _sessions(database, user: User) -> int:
    with database.session() as db:
        return db.scalar(select(func.count()).select_from(UserSession).where(UserSession.user_id == user.id))


def _events(database) -> list[tuple]:
    """The audit events but those of the personal projects the people get."""
    with database.session() as db:
        return [(event.action, event.actor_id, event.actor_email, event.target_type, event.target_id, event.details,
                 event.ip) for event in db.scalars(select(AuditEvent).where(AuditEvent.action != "project.created")
                                                   .order_by(AuditEvent.id))]


def _save_ldap(database, actor, changes, **options):
    with database.session() as db:
        return settings.save_ldap(db, actor, changes, box=BOX, ip="10.0.0.1", **options)


def _save_provider(database, actor, provider_id, changes, *, public_origin=PUBLIC):
    with database.session() as db:
        provider = settings.save_provider(db, actor, provider_id, changes, box=BOX, public_origin=public_origin,
                                          ip="10.0.0.1")
        return provider.id


def _problems(raised) -> list[FieldProblem]:
    return raised.value.problems


def _group(database, name) -> int:
    with database.session() as db:
        group = Group(name=name, name_key=name.lower(), description="")
        db.add(group)
        db.flush()
        return group.id


def _settings_rows(database) -> dict[str, tuple[str, bool]]:
    with database.session() as db:
        return {row.key: (row.value, row.is_secret) for row in db.scalars(select(Setting))}


# --- what is stored when nothing is ----------------------------------------------------------------

def test_defaults_without_stored_settings(database):
    with database.session() as db:
        assert instance_settings.local_sign_in_enabled(db) is True
        config = settings.load_ldap(db)
        assert settings.providers(db) == []
        assert settings.ldap_bind_password(db, BOX) is None
    assert config == settings.LdapConfig(
        enabled=False, server_url="", security="starttls", verify_certificate=True, bind_dn="", base_dn="",
        user_filter="(|(uid={username})(mail={username}))", email_attribute="mail", name_attribute="cn",
        group_base_dn="", group_filter="(&(objectClass=groupOfNames)(member={dn}))", required_group="",
        mappings=[], bind_password_set=False)


# --- only an admin (W1: every admin) -----------------------------------------------------------------

@pytest.mark.parametrize("who", ["mia", "lena"])
def test_only_an_admin_changes_the_sign_in_settings(database, people, who):
    _save_provider(database, people["olivia"], None, VALID_PROVIDER)
    with database.session() as db:
        provider_id = db.scalar(select(OidcProvider.id))
    before = (_settings_rows(database), _events(database))
    actor = people[who]
    calls = [lambda db: settings.save_ldap(db, actor, {"enabled": False}, box=BOX, ip=None),
             lambda db: settings.save_provider(db, actor, None, VALID_PROVIDER | {"issuer": OTHER_ISSUER}, box=BOX,
                                               public_origin=PUBLIC, ip=None),
             lambda db: settings.save_provider(db, actor, provider_id, {"enabled": False}, box=BOX,
                                               public_origin=PUBLIC, ip=None),
             lambda db: settings.delete_provider(db, actor, provider_id, ip=None),
             lambda db: settings.set_local_enabled(db, actor, False, ip=None)]
    for call in calls:
        with database.session() as db, pytest.raises(Forbidden) as refused:
            call(db)
        assert refused.value.message == SIGN_IN_FORBIDDEN
    assert (_settings_rows(database), _events(database)) == before
    with database.session() as db:
        assert db.get(OidcProvider, provider_id).enabled is True


def test_a_disabled_owner_changes_nothing(database, people):
    with database.session() as db:
        db.get(User, people["olivia"].id).disabled = True
    with database.session() as db, pytest.raises(Forbidden):
        settings.set_local_enabled(db, db.get(User, people["olivia"].id), False, ip=None)


def test_manage_py_turns_local_sign_in_back_on(database, people):
    _save_ldap(database, people["olivia"], VALID_LDAP)  # another way on: the last one cannot go off
    with database.session() as db:
        assert settings.set_local_enabled(db, people["olivia"], False, ip=None) is True
    with database.session() as db:
        assert settings.set_local_enabled(db, SYSTEM, True, ip=None) is True
        assert instance_settings.local_sign_in_enabled(db) is True
    *_, (action, actor_id, actor_email, target_type, target_id, details, _ip) = _events(database)
    assert (action, actor_id, actor_email, target_type, target_id) == \
        ("auth.settings_changed", None, "manage.py", "settings", "auth.local_enabled")
    assert details == {"changed": ["local_enabled"], "from": {"local_enabled": False}, "to": {"local_enabled": True},
                       "sessions_ended": 0}


# --- LDAP: storing and checking ---------------------------------------------------------------------

def test_ldap_settings_are_stored_with_the_password_encrypted(database, people):
    config = _save_ldap(database, people["olivia"], VALID_LDAP)
    assert config.enabled and config.server_url == "ldaps://ldap.example.com:636" and config.bind_password_set
    with database.session() as db:
        assert settings.load_ldap(db) == config
        assert settings.ldap_bind_password(db, BOX) == BIND_PASSWORD
    rows = _settings_rows(database)
    value, secret = rows[instance_settings.LDAP_PASSWORD_KEY]
    assert secret is True and BIND_PASSWORD not in value and BOX.decrypt(value) == BIND_PASSWORD
    assert rows["ldap.enabled"] == ("1", False)
    assert not [key for key, (text, _secret) in rows.items() if BIND_PASSWORD in text]


def test_texts_are_stripped_and_an_empty_password_keeps_the_stored_one(database, people):
    _save_ldap(database, people["olivia"], VALID_LDAP)
    config = _save_ldap(database, people["olivia"], {"base_dn": "  ou=staff,dc=example,dc=com ", "bind_password": ""})
    assert config.base_dn == "ou=staff,dc=example,dc=com" and config.bind_password_set
    with database.session() as db:
        assert settings.ldap_bind_password(db, BOX) == BIND_PASSWORD


def test_the_password_can_be_forgotten(database, people):
    _save_ldap(database, people["olivia"], VALID_LDAP)
    config = _save_ldap(database, people["olivia"], {"forget_bind_password": True})
    assert config.bind_password_set is False
    with database.session() as db:
        assert settings.ldap_bind_password(db, BOX) is None
    assert instance_settings.LDAP_PASSWORD_KEY not in _settings_rows(database)
    *_, (action, *_rest, details, _ip) = _events(database)
    assert action == "auth.settings_changed" and details["changed"] == ["bind_password"]


def test_a_save_that_changes_nothing_records_nothing(database, people):
    _save_ldap(database, people["olivia"], VALID_LDAP)
    before = _events(database)
    _save_ldap(database, people["olivia"], {"server_url": "ldaps://ldap.example.com:636", "enabled": None,
                                            "bind_password": ""})
    assert _events(database) == before


@pytest.mark.parametrize(("change", "field", "message", "values"), [
    ({"server_url": "http://ldap.example.com"}, "server_url", LDAP_ADDRESS, {}),
    ({"server_url": "ldap://user@ldap.example.com"}, "server_url", LDAP_ADDRESS, {}),
    ({"server_url": "ldap://ldap.example.com/dc=example"}, "server_url", LDAP_ADDRESS, {}),
    ({"server_url": "ldap://ldap.example.com:99999"}, "server_url", LDAP_ADDRESS, {}),
    ({"server_url": "ldap://"}, "server_url", LDAP_ADDRESS, {}),
    ({"server_url": ""}, "server_url", LDAP_ADDRESS_MISSING, {}),
    ({"server_url": "ldap://ldap.example.com"}, "security", LDAPS_ADDRESS, {}),
    ({"server_url": "ldaps://ldap.example.com", "security": "starttls"}, "security", LDAPS_SECURITY, {}),
    ({"security": "plain"}, "security", OPTION_UNKNOWN, {}),
    ({"bind_dn": "just text"}, "bind_dn", DN_INVALID, {"example": "dc=example,dc=com"}),
    ({"base_dn": "just text"}, "base_dn", DN_INVALID, {"example": "dc=example,dc=com"}),
    ({"group_base_dn": "dc=example,"}, "group_base_dn", DN_INVALID, {"example": "dc=example,dc=com"}),
    ({"required_group": "staff"}, "required_group", DN_INVALID, {"example": "cn=staff,ou=groups,dc=example,dc=com"}),
    ({"base_dn": ""}, "base_dn", BASE_DN_MISSING, {}),
    ({"user_filter": ""}, "user_filter", USER_FILTER_MISSING, {}),
    ({"user_filter": "uid={username}"}, "user_filter", FILTER_FORM, {"example": "(uid={username})"}),
    ({"user_filter": "(uid={username}"}, "user_filter", FILTER_FORM, {"example": "(uid={username})"}),
    ({"user_filter": "(uid={username}))("}, "user_filter", FILTER_FORM, {"example": "(uid={username})"}),
    ({"user_filter": "(uid=lena)"}, "user_filter", USER_FILTER_PLACEHOLDER, {"username": "{username}"}),
    ({"user_filter": "(&(uid={username})(memberOf={dn}))"}, "user_filter", USER_FILTER_BRACES,
     {"username": "{username}"}),
    ({"user_filter": "(uid={user})"}, "user_filter", USER_FILTER_PLACEHOLDER, {"username": "{username}"}),
    ({"group_filter": "member={dn}"}, "group_filter", FILTER_FORM, {"example": "(member={dn})"}),
    ({"group_filter": "(member=x)"}, "group_filter", GROUP_FILTER_PLACEHOLDER,
     {"dn": "{dn}", "username": "{username}"}),
    ({"group_filter": "(&(member={dn})(cn={0}))"}, "group_filter", GROUP_FILTER_BRACES,
     {"dn": "{dn}", "username": "{username}"}),
    ({"user_filter": "(uid={username})" + "x" * 1000}, "user_filter", TOO_LONG, {"max": 1000}),
    ({"base_dn": "dc=example,\ndc=com"}, "base_dn", NOT_ALLOWED, {}),
    ({"email_attribute": "mail; drop"}, "email_attribute", ATTRIBUTE_INVALID, {"example": "mail"}),
    ({"name_attribute": ""}, "name_attribute", ATTRIBUTE_INVALID, {"example": "cn"}),
    ({"mappings": [{"group": "cn=ops", "role": "owner"}]}, "mappings", NEVER_OWNER, {}),
    ({"mappings": [{"group": "not a dn", "role": "admin"}]}, "mappings", DN_INVALID,
     {"example": "cn=staff,ou=groups,dc=example,dc=com"}),
    ({"mappings": [{"group": "cn=ops", "group_id": 999}]}, "mappings", GROUP_GONE, {}),
    ({"mappings": [{"group": f"cn=g{n}", "role": "admin"} for n in range(201)]}, "mappings", TOO_MANY,
     {"max": 200}),
])
def test_invalid_ldap_settings_are_refused_at_their_field(database, people, change, field, message, values):
    with pytest.raises(Invalid) as refused:
        _save_ldap(database, people["olivia"], {**VALID_LDAP, **change})
    assert _problems(refused) == [FieldProblem(field, message, values)]
    assert _settings_rows(database) == {} and _events(database) == []


def test_ldap_can_be_off_without_an_address(database, people):
    config = _save_ldap(database, people["olivia"], {"enabled": False, "base_dn": "dc=example,dc=com"})
    assert config.enabled is False and config.server_url == ""


def test_the_demo_directory_needs_no_address(database, people):
    config = _save_ldap(database, people["olivia"], {"enabled": True, "base_dn": "dc=example,dc=com"}, demo=True)
    assert config.enabled is True and config.server_url == ""


def test_several_problems_are_reported_together(database, people):
    with pytest.raises(Invalid) as refused:
        _save_ldap(database, people["olivia"], {**VALID_LDAP, "server_url": "http://x", "user_filter": "(uid=x)"})
    assert [problem.field for problem in _problems(refused)] == ["server_url", "user_filter"]


def test_mappings_and_the_required_group_are_kept_by_normalized_dn(database, people):
    ops = _group(database, "Ops")
    config = _save_ldap(database, people["olivia"], {**VALID_LDAP, "required_group": "CN=Staff, OU=Groups,DC=Example",
                                                     "mappings": [{"group": "CN=Ops,DC=Example", "group_id": ops},
                                                                  {"group": "cn=ops,dc=example", "group_id": ops},
                                                                  {"group": " CN=Admins ,DC=Example", "role": "admin"}]})
    assert config.required_group == "cn=staff,ou=groups,dc=example"
    assert config.mappings == [{"group": "cn=ops,dc=example", "group_id": ops},
                               {"group": "cn=admins,dc=example", "role": "admin"}]
    assert checks.normalize_dn(" UID=Lena , OU=People,DC=Example ") == "uid=lena,ou=people,dc=example"


def test_a_mapping_to_a_deleted_group_is_left_out(database, people):
    ops, temp = _group(database, "Ops"), _group(database, "Temp")
    _save_ldap(database, people["olivia"], {**VALID_LDAP, "mappings": [{"group": "cn=ops", "group_id": ops},
                                                                       {"group": "cn=temp", "group_id": temp}]})
    with database.session() as db:
        db.execute(delete(Group).where(Group.id == temp))
    with database.session() as db:
        assert settings.load_ldap(db).mappings == [{"group": "cn=ops", "group_id": ops}]
    config = _save_ldap(database, people["olivia"], {"server_url": "ldaps://ldap.example.com:636"})
    assert config.mappings == [{"group": "cn=ops", "group_id": ops}]


def test_a_value_of_the_wrong_kind_is_a_programming_error(database, people):
    for changes in ({"enabled": "yes"}, {"server_url": 5}, {"unknown_field": "x"}, {"mappings": [{"group": "cn=x"}]},
                    {"mappings": [{"group": "cn=x", "group_id": "1"}]}):
        with pytest.raises((TypeError, ValueError)):
            _save_ldap(database, people["olivia"], changes)


# --- S11: a new target needs the secret again ---------------------------------------------------------

@pytest.mark.parametrize("change", [
    {"server_url": "ldap://collector.example.net:389", "security": "none"},
    {"security": "starttls", "server_url": "ldap://ldap.example.com"},
    {"verify_certificate": False},
    {"bind_dn": "cn=other,dc=example,dc=com"},
])
def test_a_new_target_of_the_bind_password_needs_it_again(database, people, change):
    _save_ldap(database, people["olivia"], VALID_LDAP)
    before = (_settings_rows(database), _events(database))
    with pytest.raises(Invalid) as refused:
        _save_ldap(database, people["olivia"], {**change, "bind_password": ""})
    assert _problems(refused) == [FieldProblem("bind_password", PASSWORD_AGAIN)]
    assert (_settings_rows(database), _events(database)) == before
    config = _save_ldap(database, people["olivia"], {**change, "bind_password": "a-new-password"})
    assert config.bind_password_set
    with database.session() as db:
        assert settings.ldap_bind_password(db, BOX) == "a-new-password"


def test_a_new_target_without_a_stored_password_needs_none(database, people):
    _save_ldap(database, people["olivia"], {key: value for key, value in VALID_LDAP.items() if key != "bind_password"})
    config = _save_ldap(database, people["olivia"], {"server_url": "ldaps://other.example.com"})
    assert config.server_url == "ldaps://other.example.com" and not config.bind_password_set


def test_forgetting_the_password_lets_the_target_change(database, people):
    _save_ldap(database, people["olivia"], VALID_LDAP)
    config = _save_ldap(database, people["olivia"], {"server_url": "ldaps://other.example.com",
                                                     "forget_bind_password": True})
    assert config.server_url == "ldaps://other.example.com" and not config.bind_password_set


def test_a_new_issuer_needs_the_client_secret_again(database, people):
    provider_id = _save_provider(database, people["olivia"], None, VALID_PROVIDER)
    before = _events(database)
    with pytest.raises(Invalid) as refused:
        _save_provider(database, people["olivia"], provider_id, {"issuer": OTHER_ISSUER, "client_secret": ""})
    assert _problems(refused) == [FieldProblem("client_secret", SECRET_AGAIN)]
    assert _events(database) == before
    with database.session() as db:
        assert db.get(OidcProvider, provider_id).issuer == ISSUER
    _save_provider(database, people["olivia"], provider_id, {"issuer": OTHER_ISSUER, "client_secret": "new-secret"})
    with database.session() as db:
        provider = settings.get_provider(db, provider_id)
        assert provider.issuer == OTHER_ISSUER and settings.provider_secret(provider, BOX) == "new-secret"


# --- OpenID Connect providers -----------------------------------------------------------------------

def test_a_new_provider_gets_the_defaults_and_an_encrypted_secret(database, people):
    provider_id = _save_provider(database, people["olivia"], None, VALID_PROVIDER)
    with database.session() as db:
        provider = settings.get_provider(db, provider_id)
        assert (provider.name, provider.issuer, provider.client_id, provider.scopes, provider.groups_claim,
                provider.allowed_domains, provider.required_groups, provider.mappings,
                provider.trust_email_without_verified, provider.enabled) == \
            ("Staff SSO", ISSUER, "flowyard", "openid email profile", "groups", [], [], [], False, True)
        assert CLIENT_SECRET not in provider.client_secret
        assert BOX.decrypt(provider.client_secret) == CLIENT_SECRET
        assert settings.provider_secret(provider, BOX) == CLIENT_SECRET
        assert [p.id for p in settings.providers(db)] == [provider_id]
    (action, actor_id, _email, target_type, target_id, details, ip), = _events(database)
    assert (action, actor_id, target_type, target_id, ip) == \
        ("oidc.provider_created", people["olivia"].id, "oidc_provider", str(provider_id), "10.0.0.1")
    assert details["to"]["issuer"] == ISSUER and "client_secret" in details["changed"]


def test_providers_are_listed_by_name(database, people):
    _save_provider(database, people["olivia"], None, VALID_PROVIDER | {"name": "zeta"})
    _save_provider(database, people["olivia"], None, VALID_PROVIDER | {"name": "Alpha", "issuer": OTHER_ISSUER})
    with database.session() as db:
        assert [provider.name for provider in settings.providers(db)] == ["Alpha", "zeta"]


def test_provider_lists_are_cleaned(database, people):
    ops = _group(database, "Ops")
    provider_id = _save_provider(database, people["olivia"], None, VALID_PROVIDER | {
        "scopes": "  openid   email groups ", "allowed_domains": [" @Example.COM", "example.com", "", "staff.example.org"],
        "required_groups": [" staff ", "staff", "", "/flowyard/users"],
        "mappings": [{"claim": " ops ", "group_id": ops}, {"claim": "flowyard-admins", "role": "admin"}],
        "trust_email_without_verified": True})
    with database.session() as db:
        provider = db.get(OidcProvider, provider_id)
        assert provider.scopes == "openid email groups"
        assert provider.allowed_domains == ["example.com", "staff.example.org"]
        assert provider.required_groups == ["staff", "/flowyard/users"]
        assert provider.mappings == [{"claim": "ops", "group_id": ops}, {"claim": "flowyard-admins", "role": "admin"}]
        assert provider.trust_email_without_verified is True


@pytest.mark.parametrize(("change", "field", "message", "values"), [
    ({"name": "  "}, "name", NAME_MISSING, {}),
    ({"name": "x" * 101}, "name", NAME_TOO_LONG, {"max": 100}),
    ({"issuer": ""}, "issuer", ISSUER_OR_INTERNAL, {}),  # or an internal address with its path (plan 68)
    ({"issuer": "http://idp.example.com"}, "issuer", ISSUER_FORM, {}),
    ({"issuer": "https://user@idp.example.com"}, "issuer", ISSUER_FORM, {}),
    ({"issuer": "https://idp.example.com/?tenant=1"}, "issuer", ISSUER_FORM, {}),
    ({"issuer": "https://idp.example.com/#x"}, "issuer", ISSUER_FORM, {}),
    ({"issuer": "https://idp.example.com/a|b"}, "issuer", ISSUER_FORM, {}),
    ({"issuer": "https://idp.example.com/a b"}, "issuer", ISSUER_FORM, {}),
    ({"issuer": "https://" + "x" * 500}, "issuer", TOO_LONG, {"max": 500}),
    ({"client_id": " "}, "client_id", CLIENT_ID_MISSING, {}),
    ({"client_id": "x" * 256}, "client_id", TOO_LONG, {"max": 255}),
    ({"client_id": "fly\tyard"}, "client_id", NOT_ALLOWED, {}),
    ({"client_secret": ""}, "client_secret", CLIENT_SECRET_MISSING, {}),
    ({"client_secret": "x" * 1025}, "client_secret", TOO_LONG, {"max": 1024}),
    ({"scopes": "email profile"}, "scopes", SCOPES_OPENID, {}),
    ({"scopes": 'openid "email"'}, "scopes", SCOPES_FORM, {"example": "openid email profile"}),
    ({"groups_claim": ""}, "groups_claim", CLAIM_MISSING, {"example": "groups"}),
    ({"groups_claim": "my groups"}, "groups_claim", NOT_ALLOWED, {}),
    ({"allowed_domains": ["exa mple.com"]}, "allowed_domains", DOMAIN_INVALID, {"example": "example.com"}),
    ({"allowed_domains": ["mia@example.com"]}, "allowed_domains", DOMAIN_INVALID, {"example": "example.com"}),
    ({"allowed_domains": ["localhost"]}, "allowed_domains", DOMAIN_INVALID, {"example": "example.com"}),
    ({"required_groups": ["x" * 201]}, "required_groups", TOO_LONG, {"max": 200}),
    ({"required_groups": ["a\nb"]}, "required_groups", NOT_ALLOWED, {}),
    ({"required_groups": [f"g{n}" for n in range(201)]}, "required_groups", TOO_MANY, {"max": 200}),
    ({"mappings": [{"claim": "ops", "role": "owner"}]}, "mappings", NEVER_OWNER, {}),
    ({"mappings": [{"claim": "ops", "group_id": 999}]}, "mappings", GROUP_GONE, {}),
    ({"mappings": [{"claim": " ", "role": "admin"}]}, "mappings", GROUP_VALUE_MISSING, {}),
])
def test_invalid_provider_settings_are_refused_at_their_field(database, people, change, field, message, values):
    with pytest.raises(Invalid) as refused:
        _save_provider(database, people["olivia"], None, {**VALID_PROVIDER, **change})
    assert _problems(refused) == [FieldProblem(field, message, values)]
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(OidcProvider)) == 0
    assert _events(database) == []


def test_an_issuer_on_the_own_machine_may_use_http(database, people):
    provider_id = _save_provider(database, people["olivia"], None, VALID_PROVIDER | {"issuer": "http://127.0.0.1:8123"})
    with database.session() as db:
        assert db.get(OidcProvider, provider_id).issuer == "http://127.0.0.1:8123"


def test_two_providers_cannot_have_one_issuer(database, people):
    _save_provider(database, people["olivia"], None, VALID_PROVIDER)
    with pytest.raises(Invalid) as refused:
        _save_provider(database, people["olivia"], None, VALID_PROVIDER | {"name": "Again"})
    assert _problems(refused) == [FieldProblem("issuer", ISSUER_TAKEN)]


def test_a_provider_is_turned_on_only_with_a_public_address(database, people):
    with pytest.raises(Invalid) as refused:
        _save_provider(database, people["olivia"], None, VALID_PROVIDER, public_origin=None)
    assert _problems(refused) == [FieldProblem("enabled", PUBLIC_URL_NEEDED)]
    provider_id = _save_provider(database, people["olivia"], None, VALID_PROVIDER | {"enabled": False},
                                 public_origin=None)
    with database.session() as db:
        assert db.get(OidcProvider, provider_id).enabled is False


def test_an_empty_secret_keeps_the_stored_one_and_an_unknown_provider_is_not_found(database, people):
    provider_id = _save_provider(database, people["olivia"], None, VALID_PROVIDER)
    _save_provider(database, people["olivia"], provider_id, {"name": "Staff", "client_secret": ""})
    with database.session() as db:
        provider = db.get(OidcProvider, provider_id)
        assert provider.name == "Staff" and settings.provider_secret(provider, BOX) == CLIENT_SECRET
    *_, (action, _actor, _email, _type, _target, details, _ip) = _events(database)
    assert action == "oidc.provider_updated"
    assert details == {"changed": ["name"], "from": {"name": "Staff SSO"}, "to": {"name": "Staff"},
                       "sessions_ended": 0}
    for call in (lambda db: settings.save_provider(db, people["olivia"], provider_id + 1, {"name": "x"}, box=BOX,
                                                   public_origin=PUBLIC, ip=None),
                 lambda db: settings.delete_provider(db, people["olivia"], provider_id + 1, ip=None),
                 lambda db: settings.get_provider(db, 2**40)):
        with database.session() as db, pytest.raises(NotFound):
            call(db)


# --- secrets never shown ------------------------------------------------------------------------------

def test_no_secret_in_what_the_settings_show(database, people):
    ops = _group(database, "Ops")
    _save_ldap(database, people["olivia"], {**VALID_LDAP, "mappings": [{"group": "cn=ops", "group_id": ops}]})
    provider_id = _save_provider(database, people["olivia"], None, VALID_PROVIDER)
    with database.session() as db:
        shown = settings.public_settings(db)
        config, provider = settings.load_ldap(db), settings.get_provider(db, provider_id)
        stored_secret = provider.client_secret
        texts = [repr(shown), repr(config), str(config), repr(provider), str(provider),
                 repr(settings.providers(db))]
    assert shown["local_enabled"] is True
    assert shown["ldap"]["bind_password_set"] is True and shown["ldap"]["server_url"] == VALID_LDAP["server_url"]
    assert "bind_password" not in shown["ldap"]
    (listed,) = shown["providers"]
    assert listed["client_secret_set"] is True and "client_secret" not in listed and listed["id"] == provider_id
    for text in texts + [repr(event) for event in _events(database)]:
        for secret in (BIND_PASSWORD, CLIENT_SECRET, stored_secret):
            assert secret not in text


def test_secrets_of_providers_are_encrypted_values_of_the_instance(database, people):
    _save_ldap(database, people["olivia"], VALID_LDAP)
    provider_id = _save_provider(database, people["olivia"], None, VALID_PROVIDER)
    with database.session() as db:
        assert instance_settings.count_encrypted_values(db) == 2
    key = Fernet.generate_key().decode()
    assert instance_settings.forget_encryption_key(database, key) is None  # no key recorded yet: nothing to forget
    with database.session() as db:
        instance_settings.set(db, instance_settings.ENCRYPTION_KEY_ID_KEY, "old-key-id")
    assert instance_settings.forget_encryption_key(database, key) == 2
    with database.session() as db:
        provider = db.get(OidcProvider, provider_id)
        # The provider stays, without its secret and turned off: it needs the secret again.
        assert provider.client_secret is None and provider.enabled is False
        assert settings.provider_secret(provider, BOX) is None
        assert instance_settings.count_encrypted_values(db) == 0
    with pytest.raises(Invalid) as refused:
        _save_provider(database, people["olivia"], provider_id, {"enabled": True})
    assert _problems(refused) == [FieldProblem("client_secret", CLIENT_SECRET_MISSING)]


# --- S16: turning a way of signing in off ends the sessions -----------------------------------------

@pytest.fixture
def sso_people(database, people):
    """Two providers; Ivy signed in through the first, Ian was created beforehand to be linked to it
    (link_provider_id), Uma came through the second."""
    first = _save_provider(database, people["olivia"], None, VALID_PROVIDER)
    second = _save_provider(database, people["olivia"], None, VALID_PROVIDER | {"name": "Other", "issuer": OTHER_ISSUER})
    with database.session() as db:
        people["ivy"] = _user(db, "ivy", source="oidc", external_id=f"{ISSUER}|ivy-1")
        people["ian"] = _user(db, "ian", source="oidc", link_provider_id=first)
        people["uma"] = _user(db, "uma", source="oidc", external_id=f"{OTHER_ISSUER}|uma-1")
        # The same subject at an issuer that only starts like the first one.
        people["eve"] = _user(db, "eve", source="oidc", external_id=f"{ISSUER}-test|ivy-1")
    _sign_in(database, *people.values())
    return first, second


def test_turning_ldap_off_ends_the_sessions_of_directory_accounts(database, people, sso_people):
    _save_ldap(database, people["olivia"], VALID_LDAP)
    with database.session() as db:
        assert settings.sessions_to_end(db, ldap=True) == 2
    _save_ldap(database, people["olivia"], {"base_dn": "dc=example,dc=com", "bind_password": ""})  # still on
    assert _sessions(database, people["lena"]) == 1
    _save_ldap(database, people["olivia"], {"enabled": False})
    assert [_sessions(database, people[key]) for key in ("lena", "leo")] == [0, 0]
    assert [_sessions(database, people[key]) for key in ("olivia", "adam", "mia", "ivy", "uma")] == [1] * 5
    *_, (action, *_rest, details, _ip) = _events(database)
    assert action == "auth.settings_changed"
    assert details == {"changed": ["enabled"], "from": {"enabled": True}, "to": {"enabled": False},
                       "sessions_ended": 2}


def test_turning_a_provider_off_ends_the_sessions_of_its_accounts(database, people, sso_people):
    first, second = sso_people
    with database.session() as db:
        assert settings.sessions_to_end(db, provider_id=first) == 2
        assert settings.sessions_to_end(db, provider_id=second) == 1
        assert settings.sessions_to_end(db, provider_id=2**40) == 0
    _save_provider(database, people["olivia"], first, {"enabled": False})
    assert [_sessions(database, people[key]) for key in ("ivy", "ian")] == [0, 0]
    assert [_sessions(database, people[key]) for key in ("uma", "eve", "lena", "mia", "olivia")] == [1] * 5
    *_, (action, *_rest, details, _ip) = _events(database)
    assert (action, details) == ("oidc.provider_updated", {"changed": ["enabled"], "from": {"enabled": True},
                                                           "to": {"enabled": False}, "sessions_ended": 2})


def test_deleting_a_provider_ends_the_sessions_and_keeps_the_accounts(database, people, sso_people):
    first, _second = sso_people
    with database.session() as db:
        settings.delete_provider(db, people["olivia"], first, ip="10.0.0.1")
    assert [_sessions(database, people[key]) for key in ("ivy", "ian")] == [0, 0]
    assert [_sessions(database, people[key]) for key in ("uma", "eve")] == [1, 1]
    with database.session() as db:
        assert db.get(OidcProvider, first) is None
        ivy, ian = db.get(User, people["ivy"].id), db.get(User, people["ian"].id)
        assert ivy.external_id == f"{ISSUER}|ivy-1" and ian.link_provider_id is None
    *_, (action, actor_id, _email, target_type, target_id, details, ip) = _events(database)
    assert (action, actor_id, target_type, target_id, ip) == \
        ("oidc.provider_deleted", people["olivia"].id, "oidc_provider", str(first), "10.0.0.1")
    assert details == {"name": "Staff SSO", "issuer": ISSUER, "sessions_ended": 2}


def test_turning_local_sign_in_off_ends_the_sessions_of_local_accounts_but_the_admins(database, people, sso_people):
    with database.session() as db:
        assert settings.sessions_to_end(db, local=True) == 1
        assert settings.sessions_to_end(db) == 0
        assert settings.sessions_to_end(db, local=True, ldap=True) == 3
        assert settings.set_local_enabled(db, people["olivia"], True, ip=None) is False  # on already
    with database.session() as db:
        assert settings.set_local_enabled(db, people["olivia"], False, ip="10.0.0.1") is True
        assert instance_settings.local_sign_in_enabled(db) is False
    assert [_sessions(database, people[key]) for key in ("mia",)] == [0]
    assert [_sessions(database, people[key]) for key in ("olivia", "adam", "lena", "ivy")] == [1, 1, 1, 1]
    *_, (action, actor_id, _email, target_type, target_id, details, ip) = _events(database)
    assert (action, actor_id, target_type, target_id, ip) == \
        ("auth.settings_changed", people["olivia"].id, "settings", "auth.local_enabled", "10.0.0.1")
    assert details == {"changed": ["local_enabled"], "from": {"local_enabled": True},
                       "to": {"local_enabled": False}, "sessions_ended": 1}


def test_expired_sessions_are_not_counted(database, people):
    _sign_in(database, people["lena"])
    with database.session() as db:
        db.execute(update(UserSession).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
        assert settings.sessions_to_end(db, ldap=True) == 0
