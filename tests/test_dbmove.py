# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 48, Task 1: the copy of every table into another database (spec 2026-12-05 database move): into a target
migrated to head, in the order of the foreign keys, counts compared; a target with data is named before anything;
a failure empties the target; PostgreSQL's ids go on past the copied ones."""
from __future__ import annotations

import contextlib
import secrets

import pytest
from sqlalchemy import create_engine, delete, func, select

from flowyard import dbmove
from flowyard.models import Base, Credential, Workflow
from tests._world import build


def _counts(url):
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return {table.name: connection.scalar(select(func.count()).select_from(table))
                    for table in Base.metadata.sorted_tables}
    finally:
        engine.dispose()


@pytest.fixture
def target(tmp_path):
    return f"sqlite:///{tmp_path / 'target.db'}"


@contextlib.contextmanager
def throwaway_pg():
    """A throwaway PostgreSQL database flowyard_test_move_*, dropped after (a skip without PostgreSQL)."""
    psycopg = pytest.importorskip("psycopg")
    from tests.conftest import _pg_host, _pg_user

    host, user = _pg_host(), _pg_user()
    name = f"flowyard_test_move_{secrets.token_hex(4)}"
    try:
        with psycopg.connect(f"host={host} user={user} dbname=postgres connect_timeout=5", autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}"')
    except psycopg.OperationalError:
        pytest.skip("no PostgreSQL here")
    try:
        yield f"postgresql+psycopg://{user}@{host}:5432/{name}"
    finally:
        with psycopg.connect(f"host={host} user={user} dbname=postgres", autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def pg_target():
    with throwaway_pg() as url:
        yield url


def test_every_row_is_copied(database, database_url, target):
    build(database)
    dbmove.prepare(target)
    assert dbmove.holds_data(target) == []
    report = dbmove.copy(database.engine, target)
    before, after = _counts(database_url), _counts(target)
    assert before == after and report.rows == sum(before.values()) > 0 and report.tables == len(before)


def test_a_target_with_data_is_named(database, target):
    build(database)
    dbmove.prepare(target)
    dbmove.copy(database.engine, target)
    assert "users" in dbmove.holds_data(target)


def test_a_failure_empties_the_target(database, target, monkeypatch):
    build(database)
    dbmove.prepare(target)
    real = dbmove._insert

    def broken(connection, table, rows):
        if table.name == "workflows":
            raise RuntimeError("disk full")
        real(connection, table, rows)

    monkeypatch.setattr(dbmove, "_insert", broken)
    with pytest.raises(dbmove.MoveFailed) as failed:
        dbmove.copy(database.engine, target)
    assert failed.value.table == "workflows" and "disk full" in failed.value.detail
    assert dbmove.holds_data(target) == []


def test_ids_go_on_after_the_copy(database, pg_target):
    from flowyard.db import Database

    build(database)
    dbmove.prepare(pg_target)
    dbmove.copy(database.engine, pg_target)
    moved = Database(pg_target)
    try:
        with moved.session() as db:
            highest = db.scalar(select(func.max(Workflow.id)))
            owner = db.scalar(select(Credential.created_by).limit(1)) or 1
            from flowyard import workflows
            from flowyard.models import User

            made = workflows.create(db, db.get(User, owner) or db.scalars(select(User)).first(), name="After the move")
            assert made.id > highest
    finally:
        moved.dispose()


@pytest.mark.parametrize("into", ["target", "pg_target"])
def test_no_number_is_given_again_after_a_move(database, into, request):
    """The newest credential was deleted, its step in production said that it is not there; after the move the next one made
    got its number, and the step sent that one's token."""
    from flowyard import workflows
    from flowyard.db import Database
    from flowyard.models import User

    people, ids = build(database)
    target = request.getfixturevalue(into)

    def make(db, name):
        credential = Credential(project_id=ids["finance"], name=name, name_key=name.lower(), type="bearer", created_by=people["mia"].id)
        db.add_all([credential, person := User(email=f"{name.lower()}@example.com", name=name)])
        db.flush()
        return credential.id, person.id, workflows.create(db, db.get(User, people["mia"].id), name=name, project_id=ids["finance"]).id

    with database.session() as db:
        gone = make(db, "Newest")
    with database.session() as db:
        for model, number in zip((Credential, User, Workflow), gone, strict=True):
            db.execute(delete(model).where(model.id == number))
    dbmove.prepare(target)
    dbmove.copy(database.engine, target)
    moved = Database(target)
    try:
        with moved.session() as db:
            assert make(db, "Next") == tuple(number + 1 for number in gone)
    finally:
        moved.dispose()


def test_looking_at_an_sqlite_file_that_is_not_there_makes_none(tmp_path):
    """A Test of the data folder's flowyard.db must not leave one behind (one would count as chosen at the start)."""
    path = tmp_path / "flowyard.db"
    assert dbmove.holds_data(f"sqlite:///{path}") == [] and not path.exists()
