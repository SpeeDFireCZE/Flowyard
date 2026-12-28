# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in through an LDAP directory (flowyard.auth.ldap; design of sign-in through LDAP and
OpenID Connect, S1, S5, S8, S17, Review Focus 4; plan 05, Task 3). Scenarios adapted from
Flowyard's prototype (same author):
- the user filter is filled with the escaped name, exactly one entry may match, an empty password is
  refused before the directory is asked;
- the person binds as their own entry; the groups are the normalized DNs of the group search, and
  {username} there is the entry's uid, not what was typed (an e-mail typed found no memberUid group
  in the prototype and the sync then removed every membership);
- a directory that cannot be reached or whose search fails is Unavailable (the sign-in page says
  "wrong e-mail or password"), quickly, and never counts as "no groups";
- the demo directory (FLOWYARD_LDAP_DEMO_FILE) stands in for a server;
- the connection test finds a person and their groups without their password, for admins only."""
from __future__ import annotations

import dataclasses
import json
import socket
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from ldap3 import MOCK_SYNC, MODIFY_DELETE, NONE, Connection, Server
from sqlalchemy import select

from flowyard import groups, users_admin
from flowyard.auth import external, ldap, settings
from flowyard.models import AuditEvent, GroupMember, User
from flowyard.roles import Forbidden
from flowyard.secret_box import SecretBox
from tests._speed import slower
from tests.test_users_admin import _user

BOX = SecretBox(Fernet.generate_key().decode())
SYSTEM = users_admin.SYSTEM
BASE = "dc=example,dc=org"
SERVICE = f"cn=flowyard,ou=services,{BASE}"
SERVICE_PASSWORD = "service-password-1"
LENA = f"uid=lena,ou=people,{BASE}"
OMAR = f"uid=omar,ou=people,{BASE}"
OPS = f"cn=ops,ou=groups,{BASE}"
SUPPORT = f"cn=support,ou=groups,{BASE}"
LENA_PASSWORD = "lena-password-1"
DEMO = Path(__file__).resolve().parent / "fixtures" / "ldap_demo.json"


class MockDirectory:
    """An LDAP server of ldap3's MOCK_SYNC (no network): two people and two groups."""

    def __init__(self) -> None:
        self.server = Server("test-directory", get_info=NONE)
        self.writer = Connection(self.server, user=SERVICE, password=SERVICE_PASSWORD, client_strategy=MOCK_SYNC)
        add = self.writer.strategy.add_entry
        add(BASE, {"objectClass": ["top", "dcObject", "organization"], "dc": "example", "o": "Example"})
        add(f"ou=people,{BASE}", {"objectClass": ["organizationalUnit"], "ou": "people"})
        add(f"ou=groups,{BASE}", {"objectClass": ["organizationalUnit"], "ou": "groups"})
        add(SERVICE, {"objectClass": ["person"], "cn": "flowyard", "sn": "service", "userPassword": SERVICE_PASSWORD})
        add(LENA, {"objectClass": ["inetOrgPerson"], "uid": "lena", "cn": "Lena Ldap", "sn": "Ldap",
                   "mail": "lena@example.org", "userPassword": LENA_PASSWORD})
        add(OMAR, {"objectClass": ["inetOrgPerson"], "uid": "omar", "cn": "Omar Org", "sn": "Org",
                   "mail": "omar@example.org", "userPassword": "omar-password-1"})
        add(OPS, {"objectClass": ["groupOfNames"], "cn": "ops", "member": [LENA]})
        add(SUPPORT, {"objectClass": ["groupOfNames"], "cn": "support", "member": [LENA, OMAR]})
        assert self.writer.bind()


@pytest.fixture
def directory():
    return MockDirectory()


@pytest.fixture
def world(database):
    """Olivia is an admin, Mia a member; LDAP is on with the service account, Ops is mapped from
    cn=ops."""
    with database.session() as db:
        people = {key: _user(db, key, name, role) for key, name, role in (("owner", "Olivia", "admin"),
                                                                          ("mia", "Mia", "member"))}
        ops = groups.create(db, people["owner"], name="Ops", description="", may_have_api_keys=False).id
    with database.session() as db:
        settings.save_ldap(db, SYSTEM, {"enabled": True, "server_url": "ldap://directory.example.org",
                                         "security": "starttls", "bind_dn": SERVICE, "bind_password": SERVICE_PASSWORD,
                                         "base_dn": BASE, "group_base_dn": f"ou=groups,{BASE}",
                                         "mappings": [{"group": OPS, "group_id": ops}]},
                           box=BOX, ip=None, demo=False)
    return {**people, "ops": ops}


def mocked(db, mock: MockDirectory, **changes) -> ldap.Ldap3Directory:
    config = dataclasses.replace(settings.load_ldap(db), **changes)
    return ldap.Ldap3Directory(config, settings.ldap_bind_password(db, BOX), server=mock.server)


def sign_in(database, mock, username, password, **changes):
    """The account's id, or the name of the exception."""
    with database.session() as db:
        try:
            user = ldap.authenticate(db, username, password, directory=mocked(db, mock, **changes), ip="10.0.0.7")
        except (ldap.WrongPassword, ldap.Unavailable, external.Refused) as error:
            db.commit()  # the refusal's audit event, as the sign-in page keeps it
            return type(error).__name__
        db.commit()
        return user.id


def test_a_person_of_the_directory_signs_in_and_gets_the_mapped_groups(database, world, directory):
    account = sign_in(database, directory, "lena", LENA_PASSWORD)
    with database.session() as db:
        lena = db.get(User, account)
        assert (lena.email, lena.name, lena.auth_source, lena.instance_role) == ("lena@example.org", "Lena Ldap", "ldap",
                                                                               "member")
        assert lena.external_id == LENA.lower()
        assert db.scalar(select(GroupMember.group_id).where(GroupMember.user_id == account)) == world["ops"]
    assert sign_in(database, directory, "lena@example.org", LENA_PASSWORD) == account  # the default filter takes the e-mail


def test_a_wrong_or_empty_password_fails_and_an_empty_one_asks_nobody(database, world, directory, monkeypatch):
    assert sign_in(database, directory, "lena", "wrong") == "WrongPassword"
    asked = []
    monkeypatch.setattr(ldap.Ldap3Directory, "find_user", lambda self, name: asked.append(name))
    assert sign_in(database, directory, "lena", "") == "WrongPassword"
    assert asked == []
    with database.session() as db:
        assert db.scalar(select(User).where(User.auth_source == "ldap")) is None


@pytest.mark.parametrize("typed", ["*", "lena)(uid=*", "lena*", "(uid=lena)", "*)(|(uid=*"])
def test_the_typed_name_is_escaped_in_the_filter(database, world, directory, typed):
    assert sign_in(database, directory, typed, LENA_PASSWORD) == "Refused"


def test_an_address_is_found_whatever_name_the_filter_takes(database, world, directory):
    """The nightly check asks for it before it deletes an account: by a filter for the uid alone nobody had it."""
    asked = ["lena@example.org", "Omar@Example.org", "nobody@example.org", "*"]
    with database.session() as db:
        for changes in ({}, {"user_filter": "(uid={username})"}):
            assert mocked(db, directory, **changes).with_address(asked) == {"lena@example.org", "Omar@Example.org"}
        assert mocked(db, directory, user_filter="(&(uid={username})(sn=Org))").with_address(asked) == {"Omar@Example.org"}


def test_exactly_one_entry_may_match(database, world, directory):
    directory.writer.strategy.add_entry(f"uid=lena2,ou=people,{BASE}", {
        "objectClass": ["inetOrgPerson"], "uid": "lena2", "cn": "Lena Two", "sn": "Two", "mail": "lena@example.org",
        "userPassword": LENA_PASSWORD})
    assert sign_in(database, directory, "lena@example.org", LENA_PASSWORD) == "Refused"
    assert sign_in(database, directory, "nobody", LENA_PASSWORD) == "Refused"
    with database.session() as db:
        reasons = [event.details["reason"] for event in db.scalars(
            select(AuditEvent).where(AuditEvent.action == "user.sign_in_refused"))]
    assert reasons == [external.NOT_FOUND_IN_DIRECTORY, external.NOT_FOUND_IN_DIRECTORY]


def test_the_group_filter_s_username_is_the_entry_s_uid(database, world, directory):
    directory.writer.strategy.add_entry(f"cn=posix-ops,ou=groups,{BASE}", {
        "objectClass": ["posixGroup"], "cn": "posix-ops", "gidNumber": "500", "memberUid": ["lena"]})
    with database.session() as db:
        found = mocked(db, directory, group_filter="(memberUid={username})")
        entry = found.find_user("lena@example.org")
        assert found.groups_of(entry) == [f"cn=posix-ops,ou=groups,{BASE}"]


def test_groups_are_normalized_dns(database, world, directory):
    with database.session() as db:
        found = mocked(db, directory)
        assert sorted(found.groups_of(found.find_user("lena"))) == [OPS, SUPPORT]


def test_a_directory_that_cannot_be_reached_is_unavailable_quickly(database, world):
    with socket.socket() as probe:  # a port nobody listens on
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with database.session() as db:
        config = dataclasses.replace(settings.load_ldap(db), server_url=f"ldap://127.0.0.1:{port}", security="none")
        found = ldap.Ldap3Directory(config, SERVICE_PASSWORD)
        started = time.monotonic()
        with pytest.raises(ldap.Unavailable):
            found.find_user("lena")
        assert time.monotonic() - started < ldap.TIMEOUT + slower()
        assert found.server().connect_timeout == ldap.TIMEOUT == 5


def test_a_service_account_that_cannot_bind_is_unavailable(database, world, directory):
    with database.session() as db:
        found = ldap.Ldap3Directory(settings.load_ldap(db), "not-the-password", server=directory.server)
        with pytest.raises(ldap.Unavailable):
            found.find_user("lena")


def test_a_failed_group_search_fails_the_sign_in_and_keeps_the_memberships(database, world, directory):
    account = sign_in(database, directory, "lena", LENA_PASSWORD)
    assert sign_in(database, directory, "lena", LENA_PASSWORD, group_base_dn="ou=nowhere,dc=example,dc=org") == "Unavailable"
    with database.session() as db:
        assert db.scalar(select(GroupMember.group_id).where(GroupMember.user_id == account)) == world["ops"]


def test_leaving_a_group_in_the_directory_leaves_it_here_at_the_next_sign_in(database, world, directory):
    account = sign_in(database, directory, "lena", LENA_PASSWORD)
    assert directory.writer.modify(OPS, {"member": [(MODIFY_DELETE, [LENA])]})
    assert sign_in(database, directory, "lena", LENA_PASSWORD) == account
    with database.session() as db:
        assert db.scalar(select(GroupMember).where(GroupMember.user_id == account)) is None


def test_starttls_comes_before_the_bind_and_certificates_are_checked(database, world, monkeypatch):
    with database.session() as db:
        config = settings.load_ldap(db)
    found = ldap.Ldap3Directory(config, SERVICE_PASSWORD)
    server = found.server()
    assert server.tls is not None and server.tls.validate == 2  # ssl.CERT_REQUIRED
    assert not server.ssl
    order = []

    class Recording:
        result = {"description": "success"}

        def open(self):
            order.append("open")

        def start_tls(self):
            order.append("start_tls")
            return True

        def bind(self):
            order.append("bind")
            return True

        def unbind(self):
            order.append("unbind")

    monkeypatch.setattr(ldap, "Connection", lambda *_given, **_more: Recording())  # the order is the point
    connection, bound = found._open(SERVICE, SERVICE_PASSWORD)  # noqa: SLF001
    connection.unbind()
    assert bound
    assert order == ["open", "start_tls", "bind", "unbind"]


def test_the_demo_directory_stands_in_for_a_server(database, world):
    demo = ldap.DemoDirectory.from_file(DEMO)
    people = json.loads(DEMO.read_text(encoding="utf-8"))["people"]
    first = people[0]
    with database.session() as db:
        user = ldap.authenticate(db, first["username"], first["password"], directory=demo, ip=None)
        assert user.email == first["email"] and user.auth_source == "ldap"
        with pytest.raises(ldap.WrongPassword):
            ldap.authenticate(db, first["username"], "nope", directory=demo, ip=None)
    entry = demo.find_user(first["email"].upper())
    assert entry is not None and demo.groups_of(entry) == [group.lower() for group in first["groups"]]


def test_directory_for_takes_the_demo_file_when_it_is_set(database, world, tmp_path):
    from flowyard.config import load_settings

    with_demo = load_settings({"FLOWYARD_DATA_DIR": str(tmp_path), "FLOWYARD_LDAP_DEMO_FILE": str(DEMO)})
    without = load_settings({"FLOWYARD_DATA_DIR": str(tmp_path)})
    with database.session() as db:
        assert isinstance(ldap.directory_for(db, with_demo, BOX), ldap.DemoDirectory)
        assert isinstance(ldap.directory_for(db, without, BOX), ldap.Ldap3Directory)


def test_the_connection_test_finds_a_person_without_their_password(database, world, directory):
    with database.session() as db:
        report = ldap.test_connection(db, db.get(User, world["owner"].id), "lena", directory=mocked(db, directory))
        assert (report.found, report.dn, report.email, report.name) == (True, LENA, "lena@example.org", "Lena Ldap")
        assert sorted(report.groups) == [OPS, SUPPORT] and report.problem is None
        missing = ldap.test_connection(db, db.get(User, world["owner"].id), "nobody", directory=mocked(db, directory))
        assert (missing.found, missing.problem) == (False, ldap.NOBODY_FOUND)
        with pytest.raises(Forbidden):
            ldap.test_connection(db, db.get(User, world["mia"].id), "lena", directory=mocked(db, directory))
        assert db.scalar(select(User).where(User.auth_source == "ldap")) is None  # it signs nobody in


def test_ldap_turned_off_signs_nobody_in(database, world, directory):
    with database.session() as db:
        settings.save_ldap(db, SYSTEM, {"enabled": False}, box=BOX, ip=None, demo=False)
    assert sign_in(database, directory, "lena", LENA_PASSWORD) == "Refused"


def test_the_app_warns_at_start_while_the_demo_directory_is_set(tmp_path, caplog):
    from flowyard.config import load_settings
    from flowyard.web import create_app

    app_settings = load_settings({"FLOWYARD_DATA_DIR": str(tmp_path), "FLOWYARD_LDAP_DEMO_FILE": str(DEMO)})
    with caplog.at_level("WARNING", logger="flowyard.web"):
        app = create_app(app_settings)
    app.state.database.dispose()
    assert any("FLOWYARD_LDAP_DEMO_FILE" in record.getMessage() for record in caplog.records)


# --- the review of plan 05 ------------------------------------------------------------------------------

def test_an_unknown_name_binds_once_too(database, world, directory, monkeypatch):
    """M5: an unknown name took one connection and bind less than a wrong password."""
    binds = []
    real = ldap.Ldap3Directory.bind_as
    monkeypatch.setattr(ldap.Ldap3Directory, "bind_as", lambda self, entry, password: binds.append(entry.dn)
                        or real(self, entry, password))
    assert sign_in(database, directory, "nobody", "whatever-1") == "Refused"
    assert len(binds) == 1


def test_a_partial_group_list_is_no_group_list(database, world, directory, monkeypatch):
    """M5: a group search cut at the server's size limit counted as complete, and the sync removed the
    memberships it did not see."""
    with database.session() as db:
        found = mocked(db, directory)
        entry = found.find_user("lena")

        class Cut:
            result = {"result": 4, "description": "sizeLimitExceeded"}
            entries: list = []

            def search(self, *args, **kwargs):
                return True

            def unbind(self):
                return True

        monkeypatch.setattr(found, "_service", lambda: Cut())
        with pytest.raises(ldap.Unavailable):
            found.groups_of(entry)


def test_an_unknown_name_is_audited_only_when_it_is_an_address(database, world, directory):
    """I2: the typed name went into the audit as actor_email, a password typed there too."""
    sign_in(database, directory, "Hunter2-secret!", "whatever-1")
    sign_in(database, directory, "nobody@example.org", "whatever-1")
    with database.session() as db:
        emails = [event.actor_email for event in db.scalars(
            select(AuditEvent).where(AuditEvent.action == "user.sign_in_refused").order_by(AuditEvent.id))]
    assert emails == [None, "nobody@example.org"]
