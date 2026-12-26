# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 56 (spec 2026-12-06 db pool; the owner, 6. 12.: as Jellyscope's pool, and better where it can be): the pool
of connections to PostgreSQL. SQLite stays as it was."""
from __future__ import annotations

import pytest
from sqlalchemy.pool import NullPool, QueuePool

from flowyard import db as db_module
from flowyard.config import load_settings
from tests.test_config import env_for

PG = "postgresql+psycopg://flowyard@db.example.com:5432/flowyard"


def engine_of(url, monkeypatch, **options):
    """The engine's pool and what it connects with (the URL's own arguments and connect_args together)."""
    made = {}
    real = db_module.create_engine

    def spy(address, **kwargs):
        made.update(kwargs.get("connect_args", {}))
        return real(address, **kwargs)

    monkeypatch.setattr(db_module, "create_engine", spy)
    engine = db_module.make_engine(url, **options)
    try:
        return engine.pool, {**engine.dialect.create_connect_args(engine.url)[1], **made}
    finally:
        engine.dispose()


def test_the_pool_takes_jellyscope_s_choices(monkeypatch):
    pool, arguments = engine_of(PG, monkeypatch, pool_size=12)
    assert isinstance(pool, QueuePool)
    assert (pool.size(), pool._max_overflow, pool._timeout, pool._recycle, pool._pre_ping, pool._pool.use_lifo) \
        == (12, 0, 10, 300, True, True)
    assert arguments["connect_timeout"] == 10


def test_keepalives_find_a_dead_connection_in_a_minute(monkeypatch):
    _pool, arguments = engine_of(PG, monkeypatch, pool_size=4)
    assert {key: arguments[key] for key in ("keepalives", "keepalives_idle", "keepalives_interval",
                                            "keepalives_count")} == {"keepalives": 1, "keepalives_idle": 30,
                                                                     "keepalives_interval": 10, "keepalives_count": 3}
    _pool, own = engine_of(PG + "?keepalives_idle=120&connect_timeout=3", monkeypatch, pool_size=4)
    assert own["keepalives_idle"] == "120" and own["connect_timeout"] == "3"  # the URL's own win


def test_without_a_pool_each_use_connects(monkeypatch):
    pool, arguments = engine_of(PG, monkeypatch, pooled=False)
    assert isinstance(pool, NullPool) and arguments["keepalives"] == 1


def test_sqlite_is_as_it_was(tmp_path, monkeypatch):
    pool, _arguments = engine_of(f"sqlite:///{tmp_path / 'f.db'}", monkeypatch, pool_size=3, pooled=False)
    assert not isinstance(pool, NullPool)


def test_the_variables_are_gone(tmp_path):
    """The owner, 6. 12.: the pool is chosen in Settings → Database, not by variables."""
    settings = load_settings(env_for(tmp_path, FLOWYARD_DB_POOL_SIZE="30", FLOWYARD_DB_POOL="0"))
    assert not hasattr(settings, "db_pool_size") and not hasattr(settings, "db_pool")


# Task 2: a full pool is a clear answer, and it is told.

def _route_that_finds_no_connection(client, path):
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    def no_connection():
        raise PoolTimeout("QueuePool limit of size 12 overflow 0 reached, connection timed out, timeout 10.00")

    client.app.router.add_api_route(path, no_connection, methods=["GET"])


def test_a_page_that_finds_no_free_connection_says_flowyard_is_busy(client, owner):
    from tests.conftest import sign_in_cookie

    _route_that_finds_no_connection(client, "/busy-page")
    sign_in_cookie(client, owner[0].id)
    page = client.get("/busy-page")
    assert page.status_code == 503 and page.headers["retry-after"] == "10"
    assert "every connection to the database is in use" in page.text
    assert 'class="sidebar"' not in page.text  # the side panel would ask the database again


def test_an_api_call_that_finds_no_free_connection_gets_json(client, owner):
    _route_that_finds_no_connection(client, "/api/v1/busy")
    answer = client.get("/api/v1/busy", headers={"X-Flowyard": "1"})
    assert answer.status_code == 503 and answer.json() == {"error": "busy"} and answer.headers["retry-after"] == "10"


def test_a_full_pool_is_told_as_a_slow_database(client, monkeypatch):
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    from flowyard import watch
    from flowyard.notifications import channels, events

    sent = []
    monkeypatch.setattr(channels, "send_all", lambda database, box, title, text: sent.append((title, text)) or {})

    def no_connection():
        raise PoolTimeout("QueuePool limit of size 12 overflow 0 reached")

    data = str(client.app.state.settings.data_dir.resolve())
    usage = lambda _path: __import__("collections").namedtuple("U", "total used free")(100 * watch.GB, 0, 100 * watch.GB)
    watcher = watch.Watch(client.app.state.database, client.app.state.settings, usage=usage, probe=no_connection)
    for _ in range(3):
        watcher.round()
    events.flush()
    size = client.app.state.database.engine.pool.size()  # PostgreSQL: FLOWYARD_DB_POOL_SIZE
    assert data and sent and f"All {size} connections to the database are in use." in sent[0][1]


# Task 3: the pool's state in Settings → Database.

def test_settings_database_shows_the_pool(client, owner):
    import re

    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, login

    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=database").text
    database = client.app.state.database
    if database.backend != "postgresql":
        assert "data-database-pool" not in page  # a file: no pool to speak of
        return
    found = re.search(r"<dd data-database-pool>(.*?)</dd>", page, re.DOTALL).group(1)
    assert re.fullmatch(r"\s*\d+ in use, \d+ open, at most " + str(database.engine.pool.size()) + r"\s*", found), found


def test_the_pool_s_state_says_in_use_open_and_the_most(monkeypatch):
    from flowyard.db import Database

    states = {}
    for pooled in (True, False):
        database = Database("postgresql+psycopg://flowyard@db.example.com:5432/flowyard")
        database.reconfigure(pool_size=7, pooled=pooled)
        states[pooled] = database.pool_status()
        database.dispose()
    assert states == {True: {"pooled": True, "in_use": 0, "open": 0, "size": 7}, False: {"pooled": False}}



# The owner, 6. 12.: the pool is set in the GUI, in Settings → Database, not by variables.

PAGE = "/settings?section=database"


def _signed_in(client):
    from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, login

    login(client, OWNER_EMAIL, OWNER_PASSWORD)


def _save(client, **fields):
    from tests.conftest import form_token

    return client.post("/settings/database/pool", data={"csrf_token": form_token(client, PAGE), **fields})


def test_the_card_of_the_pool_is_for_postgresql_only(client, owner):
    _signed_in(client)
    page = client.get(PAGE).text
    if client.app.state.database.backend != "postgresql":
        assert 'action="/settings/database/pool"' not in page
        assert _save(client, pool="1", pool_size="20").status_code == 404
        return
    default = client.app.state.settings.workers + 8
    assert 'action="/settings/database/pool"' in page and f'name="pool_size" value="{default}"' in page
    assert 'name="pool" value="1" checked' in page


@pytest.fixture
def postgres_only(client):
    if client.app.state.database.backend != "postgresql":
        pytest.skip("the pool of PostgreSQL")
    yield
    from flowyard import db_pool

    with client.app.state.database.session() as db:  # the default again, for the tests after
        db_pool.reset(db, None)
    db_pool.apply_saved(client.app.state.database, client.app.state.settings.workers)


def test_a_saved_pool_applies_at_once_and_is_audited(client, owner, postgres_only):
    from sqlalchemy import select

    from flowyard.models import AuditEvent

    _signed_in(client)
    database = client.app.state.database
    assert _save(client, pool="1", pool_size="20").status_code == 303
    assert database.engine.pool.size() == 20 and database.pool_status()["size"] == 20
    assert client.get(PAGE).status_code == 200  # the new pool answers
    assert _save(client, pool_size="20").status_code == 303  # unticked: without a pool
    assert database.pool_status() == {"pooled": False}
    assert isinstance(database.engine.pool, NullPool)
    with database.session() as db:
        changed = [event.target_id for event in db.scalars(select(AuditEvent).where(AuditEvent.action == "settings.changed"))]
    assert changed.count("database.pool_size") == 1 and changed.count("database.pool") == 1


@pytest.mark.parametrize("typed", ["x", "0", "101", "2.5"])
def test_a_wrong_size_is_refused_at_its_field(client, owner, postgres_only, typed):
    _signed_in(client)
    before = client.app.state.database.engine.pool.size()
    refused = _save(client, pool="1", pool_size=typed)
    assert refused.status_code == 422 and 'id="field-pool_size"' in refused.text and 'aria-invalid="true"' in refused.text
    assert client.app.state.database.engine.pool.size() == before


@pytest.mark.parametrize("sent,ticked", [({}, False), ({"pool": "1"}, True)])
def test_a_refused_size_leaves_the_box_as_it_was_sent(client, owner, postgres_only, sent, ticked):
    from tests.test_forms import Page

    _signed_in(client)
    refused = _save(client, pool_size="none", **sent)
    assert refused.status_code == 422 and ("checked" in Page(refused.text).field_named("pool").attrs) is ticked


def test_the_saved_pool_is_taken_at_the_start(client, owner, postgres_only):
    from flowyard import db_pool
    from flowyard.db import Database

    with client.app.state.database.session() as db:
        db_pool.save(db, "9", True, workers=4, actor=None, ip=None)
    started = Database(client.app.state.settings.database_url)
    try:
        db_pool.apply_saved(started, 4)
        assert started.engine.pool.size() == 9
    finally:
        started.dispose()


def test_a_pool_smaller_than_the_workers_and_two_is_refused():
    """Review of plans 55-59, Important 5: the workers, the loops and the pages share the pool; under the workers + 2
    most requests would wait and say "busy", Settings with them."""
    from flowyard import db_pool
    from flowyard.projects import Invalid

    assert db_pool.lowest(4) == 6
    with pytest.raises(Invalid) as refused:
        db_pool.save(None, "5", True, workers=4, actor=None, ip=None)
    assert refused.value.problems[0].values == {"low": 6, "high": 500}  # plan 75: room for 256 runs at once


def test_manage_puts_the_pool_back_to_its_defaults(monkeypatch, tmp_path, database_url, capsys):
    """The way back when the pool is set so that Flowyard cannot be used: manage.py reset-pool."""
    import manage
    from flowyard import db_pool, instance_settings
    from flowyard.db import Database
    from flowyard.dbmigrate import upgrade_to_head

    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", database_url)
    upgrade_to_head(database_url)
    database = Database(database_url)
    try:
        with database.session() as db:
            instance_settings.set(db, db_pool.SIZE_KEY, "40")
            instance_settings.set(db, db_pool.ON_KEY, "0")
    finally:
        database.dispose()
    assert manage.main(["reset-pool"]) == 0
    assert "defaults" in capsys.readouterr().out
    database = Database(database_url)
    try:
        with database.session() as db:
            assert db_pool.chosen(db, 4) == (12, True)
    finally:
        database.dispose()


def test_two_changes_at_once_leave_one_engine_and_dispose_the_others(monkeypatch, tmp_path):
    """Review of plans 55-59, Minor 12: two admins save the pool at once; each engine but the last is disposed and the
    sizes said are the engine's."""
    import threading
    import time as clock

    from flowyard import db as db_module

    class Engine:
        def __init__(self, size):
            self.size, self.disposed = size, False

        def dispose(self):
            self.disposed = True

    made = []

    def slow_engine(url, *, pool_size=None, pooled=True):
        clock.sleep(0.05)
        made.append(Engine(pool_size))
        return made[-1]

    database = db_module.Database(f"sqlite:///{tmp_path / 'one.db'}")
    first = database.engine
    database.backend = "postgresql"
    monkeypatch.setattr(db_module, "make_engine", slow_engine)
    monkeypatch.setattr(db_module, "sessionmaker", lambda *args, **kwargs: None)
    changes = [threading.Thread(target=database.reconfigure, kwargs={"pool_size": size, "pooled": True})
               for size in (20, 30)]
    for change in changes:
        change.start()
    for change in changes:
        change.join()
    first.dispose()
    assert [one for one in made if not one.disposed] == [database.engine]
    assert database.engine.size == database.pool_size
