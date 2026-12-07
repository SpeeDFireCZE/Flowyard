# SPDX-License-Identifier: AGPL-3.0-or-later
"""API keys in the domain (flowyard.api_keys): personal keys of a user and service keys of the
instance, who may have and manage them, the limit on keys of one's own and their last use (design
of users and API keys, R7, R8, R12, R13).

- A key is "fy_" + token_urlsafe(32); the database keeps only its SHA-256 and 6 characters after
  the prefix, and the whole key is returned once, by the call that makes it.
- A personal key belongs to a user who may have keys (R8: an owner or admin always, else the
  user's exception, else one of their groups); an account from LDAP or OIDC may not (yet).
- A service key is made and managed by the owners and admins; its scopes are "everything" or
  some of the read scopes.
- The limit on active keys of one's own holds also when two requests make a key at once.
Every change records its audit event; a change to the same records nothing."""
# Adapted from Jellyscope (tests/test_api_keys.py, same author): the permission for a key of one's
# own by group and exception, the limit, and the once-a-minute record of the last use.
import hashlib
import re
import threading
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from flowyard import api_keys, groups, instance_settings, projects, users_admin
from flowyard.models import ApiKey, Group, User, utcnow
from flowyard.roles import Forbidden
from tests._world import events_after, last_event

TOKEN = re.compile(r"fy_[A-Za-z0-9_-]{43}")
OWN_KEYS_FORBIDDEN = "Your account may not have API keys of its own."
KEYS_FORBIDDEN = "Only the admins of the instance manage its API keys."
OWN_KEY_LIMIT = "You have as many API keys of your own as an account may have (limit: {max}). Revoke one first."
SCOPES_MISSING = "Choose at least one area."
SCOPES_UNKNOWN = "Choose everything, or areas from the list."
PERSONAL_HAS_NO_SCOPES = "A key of one's own reads what its owner may; it has no areas of its own."
NAME_MISSING = "Enter a name.#of an API key"
NAME_TOO_LONG = "The name can have at most {max} characters.#of an API key"
NAME_NOT_ALLOWED = "The name contains characters that are not allowed.#of an API key"


def _user(db, key, name, role="member", *, source="local", disabled=False, override=None) -> User:
    user = User(email=f"{key}@example.com", name=name, instance_role=role, auth_source=source, disabled=disabled,
                api_keys_override=override)
    db.add(user)
    db.flush()
    projects.ensure_personal_project(db, user)
    return user


@pytest.fixture
def people(database):
    """Olivia the owner, Adam an admin, Dora a disabled admin, Mia and Otto members, Lee an admin
    from LDAP. Mia is in the group Keys, which may have keys; Otto in Plain, which may not."""
    with database.session() as db:
        found = {"owner": _user(db, "owner", "Olivia", "admin"), "admin": _user(db, "admin", "Adam", "admin"),
                 "dora": _user(db, "dora", "Dora", "admin", disabled=True), "mia": _user(db, "mia", "Mia"),
                 "otto": _user(db, "otto", "Otto"), "lee": _user(db, "lee", "Lee", "admin", source="ldap")}
        keys = groups.create(db, found["owner"], name="Keys", description="", may_have_api_keys=True)
        plain = groups.create(db, found["owner"], name="Plain", description="", may_have_api_keys=False)
        groups.add_member(db, found["owner"], keys.id, found["mia"].id)
        groups.add_member(db, found["owner"], plain.id, found["otto"].id)
    return found


def _fresh(db, user) -> User:
    return db.get(User, user.id)


def _personal(database, user, name="Laptop") -> tuple[int, str]:
    with database.session() as db:
        key, token = api_keys.create_personal(db, _fresh(db, user), name=name)
        return key.id, token


def _service(database, actor, name="Grafana", scopes=("*",)) -> tuple[int, str]:
    with database.session() as db:
        key, token = api_keys.create_service(db, _fresh(db, actor), name=name, scopes=list(scopes))
        return key.id, token


def _key(database, key_id) -> ApiKey | None:
    with database.session() as db:
        return db.get(ApiKey, key_id)


def _problems(refused) -> list[tuple]:
    return [(problem.field, problem.message, dict(problem.values)) for problem in refused.value.problems]


# --- the key itself ------------------------------------------------------------------------------

def test_a_key_is_shown_once_and_stored_only_as_its_hash(database, people):
    key_id, token = _personal(database, people["owner"])
    assert TOKEN.fullmatch(token)
    stored = _key(database, key_id)
    assert stored.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert stored.preview == token[3:9]
    assert token not in {str(value) for value in vars(stored).values()}
    assert (stored.kind, stored.user_id, stored.created_by, stored.name) == \
        ("personal", people["owner"].id, people["owner"].id, "Laptop")
    assert (stored.disabled_at, stored.last_used_at) == (None, None)


def test_every_key_is_new(database, people):
    tokens = {_personal(database, people["owner"], f"Key {number}")[1] for number in range(5)}
    assert len(tokens) == 5
    assert api_keys.fingerprint("fy_x") == hashlib.sha256(b"fy_x").hexdigest()


def test_the_name_is_stripped_and_checked(database, people):
    key_id, _token = _personal(database, people["owner"], "  Laptop  ")
    assert _key(database, key_id).name == "Laptop"
    assert _personal(database, people["owner"], "x" * 60)[0]
    for name, problem in (("", (NAME_MISSING, {})), ("   ", (NAME_MISSING, {})),
                          ("x" * 61, (NAME_TOO_LONG, {"max": 60})), ("bad\nname", (NAME_NOT_ALLOWED, {})),
                          ("tab\there", (NAME_NOT_ALLOWED, {}))):
        with pytest.raises(projects.Invalid) as refused:
            _personal(database, people["owner"], name)
        assert _problems(refused) == [("name", *problem)]
        with pytest.raises(projects.Invalid) as refused:
            _service(database, people["owner"], name)
        assert _problems(refused) == [("name", *problem)]


def test_making_a_key_is_recorded_without_the_key(database, people):
    last = last_event(database)
    key_id, token = _personal(database, people["mia"], "Laptop")
    service_id, service_token = _service(database, people["admin"], "Grafana", ["projects:read", "workflows:read"])
    assert events_after(database, last) == [
        ("api_key.created", people["mia"].id, "api_key", str(key_id), {"name": "Laptop", "kind": "personal"}, None),
        ("api_key.created", people["admin"].id, "api_key", str(service_id),
         {"name": "Grafana", "kind": "service", "scopes": ["workflows:read", "projects:read"]}, None),
    ]
    assert token not in repr(events_after(database, last)) and service_token not in repr(events_after(database, last))


# --- who may have keys of their own (R8) ---------------------------------------------------------

@pytest.mark.parametrize(("who", "override", "allowed"), [
    ("owner", None, True), ("admin", None, True), ("owner", "deny", True), ("admin", "deny", True),
    ("mia", None, True),  # through the group Keys
    ("otto", None, False),  # Plain may not
    ("otto", "allow", True), ("mia", "deny", False),  # the exception beats the groups
    ("dora", None, False), ("dora", "allow", False),  # disabled
    ("lee", None, False), ("lee", "allow", False),  # an account from LDAP may not have keys yet
])
def test_who_may_have_keys_of_their_own(database, people, who, override, allowed):
    with database.session() as db:
        user = _fresh(db, people[who])
        user.api_keys_override = override
        db.flush()
        assert api_keys.may_own_keys(db, user) is allowed


def test_leaving_the_group_takes_the_permission_away(database, people):
    with database.session() as db:
        keys = db.scalar(select(Group).where(Group.name == "Keys"))
        groups.remove_member(db, _fresh(db, people["owner"]), keys.id, people["mia"].id)
        assert api_keys.may_own_keys(db, _fresh(db, people["mia"])) is False
        groups.update(db, _fresh(db, people["owner"]), keys.id, may_have_api_keys=False)
        groups.add_member(db, _fresh(db, people["owner"]), keys.id, people["mia"].id)
        assert api_keys.may_own_keys(db, _fresh(db, people["mia"])) is False


def test_an_oidc_account_may_not_have_keys(database, people):
    with database.session() as db:
        user = _user(db, "sso", "Sam", "owner", source="oidc", override="allow")
        assert api_keys.may_own_keys(db, user) is False


@pytest.mark.parametrize("who", ["otto", "dora", "lee"])
def test_who_may_not_have_keys_makes_none(database, people, who):
    with pytest.raises(Forbidden) as refused:
        _personal(database, people[who])
    assert refused.value.message == OWN_KEYS_FORBIDDEN
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(ApiKey)) == 0


# --- the limit on keys of one's own --------------------------------------------------------------

def _set_limit(database, value: str) -> None:
    with database.session() as db:
        instance_settings.set(db, instance_settings.API_OWN_KEY_LIMIT_KEY, value)


def test_the_limit_is_an_instance_setting(database, people):
    with database.session() as db:
        assert api_keys.own_limit(db) == 5
    _set_limit(database, "2")
    with database.session() as db:
        assert api_keys.own_limit(db) == 2


def test_the_limit_counts_only_the_active_keys_of_one_account(database, people):
    _set_limit(database, "2")
    first, _ = _personal(database, people["mia"], "One")
    _personal(database, people["mia"], "Two")
    with pytest.raises(projects.Invalid) as refused:
        _personal(database, people["mia"], "Three")
    assert _problems(refused) == [(None, OWN_KEY_LIMIT, {"max": 2})]
    _personal(database, people["owner"], "Olivia's own")  # another account has its own count
    _service(database, people["owner"], "Service 1")  # service keys are never limited
    _service(database, people["owner"], "Service 2")
    _service(database, people["owner"], "Service 3")
    with database.session() as db:
        api_keys.disable(db, _fresh(db, people["admin"]), first)
    assert _personal(database, people["mia"], "Three")[0]  # a disabled key does not count


def test_a_limit_of_zero_is_off_and_a_lower_limit_keeps_the_keys(database, people):
    _set_limit(database, "0")
    for number in range(7):
        _personal(database, people["mia"], f"Key {number}")
    _set_limit(database, "1")
    with pytest.raises(projects.Invalid):
        _personal(database, people["mia"], "One more")
    with database.session() as db:
        assert len(api_keys.list_own(db, _fresh(db, people["mia"]))) == 7
        assert all(not row.disabled for row in api_keys.list_own(db, _fresh(db, people["mia"])))


def test_two_keys_made_at_once_keep_the_limit(database, people, monkeypatch):
    """Two requests count the keys at the same moment: the second waits for the first one's lock,
    counts again and is refused - on SQLite and on PostgreSQL."""
    _set_limit(database, "1")
    barrier = threading.Barrier(2, timeout=10)
    original = api_keys._lock_owner

    def lock_together(*args, **kwargs):
        barrier.wait()
        return original(*args, **kwargs)

    monkeypatch.setattr(api_keys, "_lock_owner", lock_together)
    outcomes = {}

    def run(name):
        try:
            _personal(database, people["mia"], name)
            outcomes[name] = "done"
        except projects.Invalid as refused:
            outcomes[name] = [problem.message for problem in refused.problems]
        except Exception as error:  # the test shows whatever else went wrong
            outcomes[name] = repr(error)

    threads = [threading.Thread(target=run, args=(name,)) for name in ("First", "Second")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(outcomes.values(), key=str) == sorted(["done", [OWN_KEY_LIMIT]], key=str), outcomes
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(ApiKey)) == 1


# --- service keys ----------------------------------------------------------------------------------

@pytest.mark.parametrize(("given", "stored"), [
    (["*"], ["*"]),
    (["users:read", "workflows:read"], ["workflows:read", "users:read"]),  # the order of API_SCOPES
    (["projects:read", "projects:read"], ["projects:read"]),
    (list(api_keys.API_SCOPES), list(api_keys.API_SCOPES)),  # every one listed is not "everything"
])
def test_a_service_key_reads_everything_or_the_chosen_areas(database, people, given, stored):
    key_id, token = _service(database, people["admin"], scopes=given)
    key = _key(database, key_id)
    assert TOKEN.fullmatch(token)
    assert (key.kind, key.user_id, key.created_by, key.scopes) == ("service", None, people["admin"].id, stored)


@pytest.mark.parametrize(("scopes", "message"), [
    ([], SCOPES_MISSING), (["workflows:write"], SCOPES_UNKNOWN), (["*", "users:read"], SCOPES_UNKNOWN),
    (["Workflows:read"], SCOPES_UNKNOWN), ([""], SCOPES_UNKNOWN),
])
def test_unknown_scopes_are_refused(database, people, scopes, message):
    with pytest.raises(projects.Invalid) as refused:
        _service(database, people["owner"], scopes=scopes)
    assert _problems(refused) == [("scopes", message, {})]


def test_every_problem_of_a_service_key_comes_together(database, people):
    with pytest.raises(projects.Invalid) as refused:
        _service(database, people["owner"], name="", scopes=[])
    assert _problems(refused) == [("name", NAME_MISSING, {}), ("scopes", SCOPES_MISSING, {})]


@pytest.mark.parametrize("who", ["mia", "otto", "dora"])
def test_only_owners_and_admins_make_service_keys(database, people, who):
    with pytest.raises(Forbidden) as refused:
        _service(database, people[who])
    assert refused.value.message == KEYS_FORBIDDEN


def test_an_admin_from_ldap_makes_service_keys(database, people):
    assert _service(database, people["lee"])[0]


def test_scopes_of_a_key(database, people):
    service_id, _ = _service(database, people["owner"], scopes=["users:read"])
    everything_id, _ = _service(database, people["owner"], "All", scopes=["*"])
    personal_id, _ = _personal(database, people["owner"])
    assert api_keys.scopes_of(_key(database, service_id)) == frozenset({"users:read"})
    assert api_keys.scopes_of(_key(database, everything_id)) == frozenset({"*"})
    assert api_keys.scopes_of(_key(database, personal_id)) == frozenset({"*"})  # its owner's rights apply
    assert api_keys.grants(frozenset({"*"}), "insights:read")
    assert api_keys.grants(frozenset({"users:read"}), "users:read")
    assert not api_keys.grants(frozenset({"users:read"}), "projects:read")


@pytest.mark.parametrize("stored", [None, "*", {"*": True}, ["*", "users:read"], ["admin"], [1], "users:read"])
def test_scopes_broken_by_hand_never_mean_everything(database, people, stored):
    key_id, _ = _service(database, people["owner"], scopes=["users:read"])
    with database.session() as db:
        db.get(ApiKey, key_id).scopes = stored
    with database.session() as db:
        scopes = api_keys.scopes_of(db.get(ApiKey, key_id))
    assert "*" not in scopes and scopes <= {"users:read"}


# --- the lists -------------------------------------------------------------------------------------

def test_owners_and_admins_list_every_key_without_its_hash(database, people):
    mine, _ = _personal(database, people["mia"], "Mia's laptop")
    service, _ = _service(database, people["owner"], "Grafana", ["workflows:read"])
    adams, _ = _personal(database, people["admin"], "Adam's")
    for actor in ("owner", "admin", "lee"):
        with database.session() as db:
            rows = api_keys.list_all(db, _fresh(db, people[actor]))
        assert [row.id for row in rows] == [adams, service, mine]  # the newest first
    mia_row = rows[2]
    assert (mia_row.kind, mia_row.name, mia_row.owner_id, mia_row.owner_name, mia_row.scopes, mia_row.disabled) == \
        ("personal", "Mia's laptop", people["mia"].id, "Mia", None, False)
    service_row = rows[1]
    assert (service_row.kind, service_row.owner_id, service_row.owner_name, service_row.scopes) == \
        ("service", None, None, ("workflows:read",))
    assert service_row.preview == "fy_" + _key(database, service).preview
    assert not any(hasattr(row, "token_hash") for row in rows)


@pytest.mark.parametrize("who", ["mia", "otto", "dora"])
def test_nobody_else_lists_every_key(database, people, who):
    with database.session() as db, pytest.raises(Forbidden) as refused:
        api_keys.list_all(db, _fresh(db, people[who]))
    assert refused.value.message == KEYS_FORBIDDEN


def test_one_lists_only_ones_own_keys(database, people):
    first, _ = _personal(database, people["mia"], "One")
    second, _ = _personal(database, people["mia"], "Two")
    _personal(database, people["owner"], "Olivia's")
    _service(database, people["owner"])
    with database.session() as db:
        assert [row.id for row in api_keys.list_own(db, _fresh(db, people["mia"]))] == [second, first]
        assert api_keys.list_own(db, _fresh(db, people["otto"])) == []


def test_keys_stay_listed_after_the_permission_is_lost(database, people):
    """R13: the keys of somebody who may not have keys any more stay in the lists (and stop working)."""
    key_id, _ = _personal(database, people["mia"])
    with database.session() as db:
        users_admin.set_api_keys_override(db, _fresh(db, people["owner"]), people["mia"].id, "deny")
    with database.session() as db:
        assert [row.id for row in api_keys.list_own(db, _fresh(db, people["mia"]))] == [key_id]
        assert [row.id for row in api_keys.list_all(db, _fresh(db, people["owner"]))] == [key_id]


# --- disable, enable, revoke, scopes ------------------------------------------------------------------

def test_disable_and_enable_record_only_a_change(database, people):
    key_id, _ = _personal(database, people["mia"])
    last = last_event(database)
    with database.session() as db:
        row = api_keys.disable(db, _fresh(db, people["admin"]), key_id, ip="10.0.0.1")
        assert row.disabled is True
        assert api_keys.disable(db, _fresh(db, people["admin"]), key_id).disabled is True  # already: nothing
    assert _key(database, key_id).disabled_at is not None
    with database.session() as db:
        assert api_keys.enable(db, _fresh(db, people["owner"]), key_id).disabled is False
        api_keys.enable(db, _fresh(db, people["owner"]), key_id)
    assert _key(database, key_id).disabled_at is None
    details = {"name": "Laptop", "kind": "personal", "owner_id": people["mia"].id}
    assert events_after(database, last) == [
        ("api_key.disabled", people["admin"].id, "api_key", str(key_id), details, "10.0.0.1"),
        ("api_key.enabled", people["owner"].id, "api_key", str(key_id), details, None)]


def test_revoke_deletes_the_key_and_the_log_keeps_its_name(database, people):
    key_id, _ = _personal(database, people["mia"])
    service_id, _ = _service(database, people["owner"], "Grafana")
    last = last_event(database)
    with database.session() as db:
        api_keys.revoke(db, _fresh(db, people["mia"]), key_id, own=True)
        api_keys.revoke(db, _fresh(db, people["admin"]), service_id)
    assert _key(database, key_id) is None and _key(database, service_id) is None
    assert events_after(database, last) == [
        ("api_key.revoked", people["mia"].id, "api_key", str(key_id),
         {"name": "Laptop", "kind": "personal", "owner_id": people["mia"].id}, None),
        ("api_key.revoked", people["admin"].id, "api_key", str(service_id),
         {"name": "Grafana", "kind": "service", "owner_id": None}, None)]


def test_ones_own_keys_are_the_only_ones_revoked_as_ones_own(database, people):
    olivias, _ = _personal(database, people["owner"])
    service_id, _ = _service(database, people["owner"])
    for key_id in (olivias, service_id, 999999, 0, 2**40):
        with database.session() as db, pytest.raises(projects.NotFound):
            api_keys.revoke(db, _fresh(db, people["admin"]), key_id, own=True)
    assert _key(database, olivias) and _key(database, service_id)


@pytest.mark.parametrize("change", ["disable", "enable", "revoke", "set_scopes", "get"])
def test_a_member_manages_no_key(database, people, change):
    key_id, _ = _personal(database, people["mia"])  # even her own: an admin disabled it, she may not enable it
    last = last_event(database)
    with database.session() as db, pytest.raises(Forbidden) as refused:
        _call(db, change, _fresh(db, people["mia"]), key_id)
    assert refused.value.message == KEYS_FORBIDDEN
    assert events_after(database, last) == []


def _call(db, change, actor, key_id):
    if change == "set_scopes":
        return api_keys.set_scopes(db, actor, key_id, ["users:read"])
    return getattr(api_keys, change)(db, actor, key_id)


@pytest.mark.parametrize("change", ["disable", "enable", "revoke", "set_scopes", "get"])
@pytest.mark.parametrize("key_id", [999999, 0, -1, 2**40])
def test_unknown_keys_are_not_found(database, people, change, key_id):
    with database.session() as db, pytest.raises(projects.NotFound):
        _call(db, change, _fresh(db, people["owner"]), key_id)


@pytest.mark.parametrize("change", ["disable", "enable", "revoke"])
def test_an_admin_changes_the_keys_of_another_admin(database, people, change):
    """W1: the admins are equal, their keys too."""
    key_id, _ = _personal(database, people["owner"])
    with database.session() as db:
        _call(db, change, _fresh(db, people["admin"]), key_id)
    assert (_key(database, key_id) is None) == (change == "revoke")


def test_get_reads_one_key_for_an_owner_or_admin(database, people):
    key_id, _ = _personal(database, people["mia"])
    with database.session() as db:
        row = api_keys.get(db, _fresh(db, people["admin"]), key_id)
    assert (row.id, row.name, row.owner_name) == (key_id, "Laptop", "Mia")


def test_the_scopes_of_a_service_key_change(database, people):
    key_id, _ = _service(database, people["owner"], "Grafana", ["*"])
    last = last_event(database)
    with database.session() as db:
        row = api_keys.set_scopes(db, _fresh(db, people["admin"]), key_id, ["users:read", "projects:read"])
        assert row.scopes == ("projects:read", "users:read")
        api_keys.set_scopes(db, _fresh(db, people["admin"]), key_id, ["projects:read", "users:read"])  # the same
    assert _key(database, key_id).scopes == ["projects:read", "users:read"]
    assert events_after(database, last) == [
        ("api_key.permissions_changed", people["admin"].id, "api_key", str(key_id),
         {"name": "Grafana", "from": ["*"], "to": ["projects:read", "users:read"]}, None)]
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        api_keys.set_scopes(db, _fresh(db, people["admin"]), key_id, ["everything"])
    assert _problems(refused) == [("scopes", SCOPES_UNKNOWN, {})]


def test_a_personal_key_has_no_scopes_to_change(database, people):
    key_id, _ = _personal(database, people["mia"])
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        api_keys.set_scopes(db, _fresh(db, people["owner"]), key_id, ["users:read"])
    assert _problems(refused) == [("scopes", PERSONAL_HAS_NO_SCOPES, {})]


def test_a_service_key_outlives_whoever_made_it(database, people):
    """R12: a service key belongs to the instance."""
    key_id, _ = _service(database, people["admin"])
    with database.session() as db:
        users_admin.delete(db, _fresh(db, people["owner"]), people["admin"].id)
    key = _key(database, key_id)
    assert (key.kind, key.created_by, key.disabled_at) == ("service", None, None)
    with database.session() as db:
        assert [row.id for row in api_keys.list_all(db, _fresh(db, people["owner"]))] == [key_id]


# --- the last use --------------------------------------------------------------------------------------

def test_the_last_use_is_written_at_most_once_a_minute(database, people):
    key_id, _ = _personal(database, people["owner"])
    first = utcnow()
    key = _key(database, key_id)
    assert api_keys.needs_touch(key, first)  # never used
    with database.session() as db:
        api_keys.touch(db, key_id, first)
    key = _key(database, key_id)
    assert key.last_used_at == first
    assert not api_keys.needs_touch(key, first + timedelta(seconds=59))
    assert api_keys.needs_touch(key, first + timedelta(seconds=60))
    with database.session() as db:  # too soon: the condition of the UPDATE keeps the old value
        api_keys.touch(db, key_id, first + timedelta(seconds=30))
    assert _key(database, key_id).last_used_at == first
    with database.session() as db:
        api_keys.touch(db, key_id, first + timedelta(seconds=61))
    assert _key(database, key_id).last_used_at == first + timedelta(seconds=61)
    with database.session() as db:
        api_keys.touch(db, key_id, first + timedelta(seconds=10))  # never moves back
    assert _key(database, key_id).last_used_at == first + timedelta(seconds=61)
