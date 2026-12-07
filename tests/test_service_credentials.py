# SPDX-License-Identifier: AGPL-3.0-or-later
"""The credentials of services and the guard of their connections (spec 2026-11-29-flowyard-services-design.md;
plan 22, Task 1)."""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from flowyard import projects
from flowyard.credentials import runtime, service, store
from flowyard.net import connect
from flowyard.net.guard import BlockedTarget
from flowyard.secret_box import SecretBox
from tests._world import build

BOX = SecretBox([Fernet.generate_key().decode()])


@pytest.fixture
def world(database):
    people, ids = build(database)
    return database, people, ids


def test_a_service_credential_takes_its_fields_some_of_them_optional(world):
    database, people, ids = world
    with database.session() as db:
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Mail", type="smtp",
                              production={"host": "smtp.example.com", "user": "ada", "password": "pa55", "from": "ada@example.com"})
        assert store.get(BOX, made, "production") == {"host": "smtp.example.com", "port": "", "security": "starttls",
                                                      "user": "ada", "password": "pa55", "from": "ada@example.com"}
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Bad", type="smtp",
                       production={"host": "", "security": "loud", "port": "99999", "user": "u", "password": "p"})
    assert {(problem.field, problem.message) for problem in refused.value.problems} >= {
        ("production.host", "Fill this in."), ("production.security", "This value does not fit here."),
        ("production.port", "A port is a number from 1 to 65535.")}


def test_every_kind_has_its_fields_and_masks_its_secrets():
    assert set(service.FIELDS) >= {"smtp", "ftp", "ssh", "smb", "postgres", "mysql"}
    values = runtime.Values({"host": "h", "user": "u", "password": "s3cret", "private_key": "-----KEY-----"}, ["h"], "ssh", "S")
    assert set(runtime.secrets_of(values)) >= {"s3cret", "-----KEY-----"}


def test_a_connection_goes_only_where_the_guard_lets_it():
    with pytest.raises(BlockedTarget):
        connect.checked_address("127.0.0.1", 21, [])
    assert connect.checked_address("127.0.0.1", 21, ["127.0.0.1"]) == "127.0.0.1"
    with pytest.raises(BlockedTarget):
        connect.checked_address("files.example.com", 22, [], resolver=lambda host, port: ["10.0.0.5"])
    assert connect.checked_address("files.example.com", 22, [], resolver=lambda host, port: ["93.184.216.34"]) == "93.184.216.34"


def test_the_values_set_are_those_written(world):
    database, people, ids = world
    with database.session() as db:
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Db", type="postgres",
                              production={"host": "db.example.com", "database": "shop", "user": "ada"})
        assert store.names(BOX, made, "production") == ["database", "host", "ssl", "user"]


def test_the_form_s_order_of_fields_keeps_each_kind_s_own():
    from flowyard.web.credentials import VALUE_FIELDS

    for kind, names in service.FIELDS.items():
        assert [name for name in VALUE_FIELDS if name in names] == list(names), kind


def test_an_optional_value_can_be_removed_on_edit(world):
    """Review of plan 22: a value left empty keeps its value; CLEAR removes an optional one (the port back to the
    service's own, a private key for a password); a required one stays required."""
    database, people, ids = world
    with database.session() as db:
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Box", type="ssh",
                              production={"host": "box.example.com", "port": "2222", "user": "ada", "private_key": "KEY"})
        service.update(db, people["mia"], BOX, made.id, production={"port": service.CLEAR, "private_key": service.CLEAR,
                                                                    "password": "pa55"})
        assert store.get(BOX, made, "production") == {"host": "box.example.com", "port": "", "user": "ada",
                                                      "password": "pa55", "private_key": "", "host_key": ""}
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.update(db, people["mia"], BOX, made.id, production={"host": service.CLEAR, "password": service.CLEAR})
    assert {(problem.field, problem.message) for problem in refused.value.problems} == {
        ("production.host", "Fill this in."), ("production.password", "A password or a private key.")}


def test_a_service_host_is_a_name_or_an_address(world):
    database, people, ids = world
    with database.session() as db:
        for number, (host, kept) in enumerate((("files_01.corp", "files_01.corp"), ("fd00::5", "fd00::5"),
                                               ("[fd00::5]", "fd00::5"), ("Db.Example.com", "db.example.com"))):
            made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name=f"Db {number}", type="postgres",
                                  production={"host": host, "database": "shop", "user": "ada"})
            assert store.get(BOX, made, "production")["host"] == kept
            assert runtime.Values(store.get(BOX, made, "production"), [kept], "postgres", "Db").hosts == [kept]
    for host in ("db.example.com:5432", "https://db.example.com", "db example", "a/b", "-x.example.com"):
        with database.session() as db, pytest.raises(projects.Invalid) as refused:
            service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Bad", type="postgres",
                           production={"host": host, "database": "shop", "user": "ada"})
        assert [(problem.field, problem.message) for problem in refused.value.problems] == [
            ("production.host", "A host is a name such as db.example.com or an address such as 10.0.0.5.")], host


def test_a_choice_is_taken_whatever_its_case_and_ftp_may_sign_in_as_anonymous(world):
    database, people, ids = world
    with database.session() as db:
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Mail", type="smtp",
                              production={"host": "smtp.example.com", "security": "STARTTLS", "from": "a@example.com"})
        assert store.get(BOX, made, "production")["security"] == "starttls"
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Files", type="ftp",
                              production={"host": "ftp.example.com"})
        assert store.get(BOX, made, "production")["user"] == ""
    assert service.CHOICES[("postgres", "ssl")] == ("prefer", "require", "verify-full", "disable")
    assert service.CHOICES[("mysql", "ssl")] == ("preferred", "required", "verify_identity", "disabled")
