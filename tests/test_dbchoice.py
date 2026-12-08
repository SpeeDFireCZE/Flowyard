# SPDX-License-Identifier: AGPL-3.0-or-later
"""The database chosen at the first start (spec 2026-11-30-flowyard-database-choice-and-docker-design.md; plan 27):
where the database comes from, the stored choice, the check of a database and the page that asks."""
from __future__ import annotations

import os
import secrets
import stat

import pytest
import sqlalchemy

from flowyard import dbchoice
from flowyard.config import ConfigError, load_settings
from tests.conftest import _pg_host, _pg_user, pg_admin_url

WEIRD = "p@ss:w/o%rd #1"


def env_for(tmp_path, **more):
    return {"FLOWYARD_DATA_DIR": str(tmp_path / "data"), **more}


def test_the_order_of_where_the_database_comes_from(tmp_path):
    data = tmp_path / "data"
    none = load_settings(env_for(tmp_path))
    assert none.database_chosen is False
    dbchoice.save(data, {"kind": "postgresql", "host": "db.example", "port": 5433, "database": "fy", "user": "fy",
                         "password": "pw"})
    stored = load_settings(env_for(tmp_path))
    assert stored.database_chosen and stored.database_url == "postgresql+psycopg://fy:pw@db.example:5433/fy"
    variable = load_settings(env_for(tmp_path, FLOWYARD_DATABASE_URL="sqlite:////tmp/other.db"))
    assert variable.database_chosen and variable.database_url == "sqlite:////tmp/other.db"
    (data / "database.json").unlink()
    (data / "flowyard.db").write_bytes(b"")  # an installation from before the choice: SQLite, never asked
    old = load_settings(env_for(tmp_path))
    assert old.database_chosen and old.database_url == f"sqlite:///{data / 'flowyard.db'}"


def test_a_choice_is_written_whole_and_for_flowyard_only(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    dbchoice.save(data, {"kind": "sqlite"})
    path = data / "database.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(one.name for one in data.iterdir()) == ["database.json"]  # no temporary file left
    assert dbchoice.load(data) == {"kind": "sqlite"}
    assert dbchoice.url_of({"kind": "sqlite"}, data) == f"sqlite:///{data / 'flowyard.db'}"


def test_a_password_with_any_characters_connects(tmp_path):
    """Review Focus 1: the URL keeps the password whole, an IPv6 host too."""
    choice = {"kind": "postgresql", "host": "::1", "port": 5432, "database": "fy db", "user": "us@er", "password": WEIRD}
    url = sqlalchemy.make_url(dbchoice.url_of(choice, tmp_path))
    assert (url.password, url.username, url.host, url.database, url.port) == (WEIRD, "us@er", "::1", "fy db", 5432)
    if not os.environ.get("PGPASSFILE"):
        return
    role = f"flowyard_test_choice_{secrets.token_hex(4)}"
    admin = sqlalchemy.create_engine(pg_admin_url(),
                                     isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            # a role's password takes no parameter; WEIRD has no quote of its own
            conn.execute(sqlalchemy.text(f"CREATE ROLE {role} LOGIN PASSWORD '{WEIRD}'"))
        # the suite's server (FLOWYARD_TEST_PG_HOST), not a name of this machine's (GitHub's tests failed, 7. 12.)
        made = {"kind": "postgresql", "host": _pg_host(), "port": 5432, "database": "postgres", "user": role,
                "password": WEIRD}
        engine = sqlalchemy.create_engine(dbchoice.url_of(made, tmp_path))
        try:
            with engine.connect() as conn:
                assert conn.execute(sqlalchemy.text("SELECT current_user")).scalar() == role
        finally:
            engine.dispose()
    finally:
        with admin.connect() as conn:
            conn.execute(sqlalchemy.text(f"DROP ROLE IF EXISTS {role}"))
        admin.dispose()


@pytest.mark.parametrize("written", ["{not json", '{"kind": "oracle"}', '["sqlite"]'])
def test_a_damaged_choice_is_said_not_asked_again(tmp_path, written):
    """Review Focus 4: a choice made is never replaced silently."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "database.json").write_text(written)
    with pytest.raises(ConfigError, match="database.json"):
        load_settings(env_for(tmp_path))


# --- the check and the page (Task 2) -------------------------------------------------------------------

import re  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

LOCAL = "http://127.0.0.1:8460"
PG = {"kind": "postgresql", "host": _pg_host(), "port": "5432", "database": "postgres", "user": _pg_user()}


@pytest.fixture
def page(tmp_path):
    chosen = []
    settings = load_settings(env_for(tmp_path))
    app = dbchoice.choice_app(settings, chosen.append)
    client = TestClient(app, base_url=LOCAL)
    return client, chosen, tmp_path / "data"


def token_of(client):
    return re.search(r'name="token" value="([^"]+)"', client.get("/").text).group(1)


def post(client, **fields):
    return client.post("/choose-database", data={"token": token_of(client), **fields})


def test_the_page_asks_on_every_address_and_healthz_waits(page):
    client, chosen, data = page
    for path in ("/", "/setup", "/workflows/1/editor"):
        answer = client.get(path)
        assert answer.status_code == 200 and "Choose the database" in answer.text, path
    assert client.get("/healthz").json() == {"status": "choose_database"}
    czech = client.get("/", headers={"Accept-Language": "cs"}).text
    assert "Vyber databázi" in czech and 'lang="cs"' in czech
    assert "script-src" in client.get("/").headers["content-security-policy"]


def test_a_name_an_attacker_controls_or_another_page_is_refused(page, tmp_path):
    client, chosen, data = page
    foreign = TestClient(client.app, base_url="http://attacker.example")
    assert foreign.get("/").status_code == 400
    assert client.post("/choose-database", data={"kind": "sqlite", "action": "save"}).status_code == 403  # no token
    token = token_of(client)
    assert client.post("/choose-database", data={"token": token, "kind": "sqlite", "action": "save"},
                       headers={"Origin": "http://attacker.example"}).status_code == 403
    assert chosen == [] and not (data / "database.json").exists()


def test_test_says_what_to_do(page):
    client, chosen, data = page
    works = post(client, kind="sqlite", action="test")
    assert works.status_code == 200 and "Flowyard can use this database." in works.text
    assert not (data / "flowyard.db").exists()  # a test leaves no file that would count as chosen
    closed = post(client, kind="postgresql", host="127.0.0.1", port="1", database="fy", user="fy", password="x",
                  action="test")
    assert closed.status_code == 200 and "data-choice-problem" in closed.text and chosen == []
    assert 'class="problems"' in closed.text  # shown as a problem, not a note
    assert "FLOWYARD_DATABASE_URL" not in closed.text  # here the form chooses, not the variable
    assert "Check that the database server runs at that address" in closed.text
    if not os.environ.get("PGPASSFILE"):
        return
    wrong = post(client, **PG, password="certainly-not-it", action="test")
    assert "password" in wrong.text.lower()
    role = f"flowyard_test_choice_{secrets.token_hex(4)}"
    admin = sqlalchemy.create_engine(pg_admin_url(), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sqlalchemy.text(f"CREATE ROLE {role} LOGIN PASSWORD 'role-pw-1'"))
        refused = post(client, **{**PG, "user": role}, password="role-pw-1", action="test")
        assert f"GRANT CREATE ON SCHEMA public TO {role}" in refused.text
    finally:
        with admin.connect() as conn:
            conn.execute(sqlalchemy.text(f"DROP ROLE IF EXISTS {role}"))
        admin.dispose()
    assert chosen == []


def test_save_writes_and_starts_once(page):
    """Review Focus 2."""
    client, chosen, data = page
    token = token_of(client)  # once: after a save every address says that Flowyard starts
    first = client.post("/choose-database", data={"token": token, "kind": "sqlite", "action": "save"})
    second = client.post("/choose-database", data={"token": token, "kind": "sqlite", "action": "save"})
    assert "Flowyard starts with SQLite in" in first.text and 'http-equiv="refresh"' in first.text
    assert second.status_code == 200 and chosen == [{"kind": "sqlite"}]
    assert dbchoice.load(data) == {"kind": "sqlite"}


def test_a_folder_flowyard_cannot_write_is_said(page):
    """Review Focus 3: Docker's ./data made by root."""
    client, chosen, data = page
    token = token_of(client)
    data.chmod(0o500)
    try:
        answer = client.post("/choose-database", data={"token": token, "kind": "sqlite", "action": "save"})
    finally:
        data.chmod(0o700)
    assert answer.status_code == 200 and "chown" in answer.text and chosen == []


def test_ten_a_minute(page):
    client, chosen, data = page
    token = token_of(client)
    answers = [client.post("/choose-database", data={"token": token, "kind": "postgresql", "host": "127.0.0.1",
                                                     "port": "1", "database": "fy", "user": "fy", "action": "test"})
               for _ in range(11)]
    assert [one.status_code for one in answers] == [200] * 10 + [429]


def test_the_password_never_comes_back(page):
    client, chosen, data = page
    answer = post(client, kind="postgresql", host="127.0.0.1", port="1", database="fy", user="fy",
                  password="s3cret-pw-never-shown", action="test")
    assert "s3cret-pw-never-shown" not in answer.text and 'value="127.0.0.1"' in answer.text


# --- the review of plan 27 -----------------------------------------------------------------------------

def saving_page(tmp_path, monkeypatch, url_seen=None, **more):
    """A page whose check always works (PostgreSQL without a server); the URLs it was asked to check."""
    seen = [] if url_seen is None else url_seen
    monkeypatch.setattr(dbchoice, "check", lambda url: seen.append(url))
    chosen = []
    app = dbchoice.choice_app(load_settings(env_for(tmp_path, **more)), chosen.append)
    return app, chosen, seen


PG_FORM = {"kind": "postgresql", "host": "db.example", "port": "5432", "database": "fy", "user": "fy", "password": "pw"}


def test_behind_an_https_proxy_the_admin_saves(tmp_path, monkeypatch):
    """Review C1: the browser's Origin is the public address the proxy answers on."""
    app, chosen, _seen = saving_page(tmp_path, monkeypatch, FLOWYARD_PUBLIC_URL="https://flowyard.example.com")
    client = TestClient(app, base_url="http://flowyard.example.com")
    token = token_of(client)
    answer = client.post("/choose-database", data={"token": token, "kind": "sqlite", "action": "save"},
                         headers={"Origin": "https://flowyard.example.com"})
    assert answer.status_code == 200 and chosen == [{"kind": "sqlite"}]


def test_the_host_is_a_name_or_an_ip_address(tmp_path, monkeypatch):
    """Review I3: nothing of the URL comes in through the host; an IPv6 address may come in brackets."""
    app, chosen, seen = saving_page(tmp_path, monkeypatch)
    client = TestClient(app, base_url=LOCAL)
    for host in ("127.0.0.1?connect_timeout=0&x=", "a/b", "a b", "h@x"):
        answer = post(client, **{**PG_FORM, "host": host}, action="test")
        assert answer.status_code == 422 and "The host is a name or an IP address." in answer.text, host
    assert post(client, **{**PG_FORM, "host": "[fd00::5]"}, action="test").status_code == 200
    assert sqlalchemy.make_url(seen[-1]).host == "fd00::5"
    data = tmp_path / "data"
    (data / "database.json").write_text('{"kind": "postgresql", "host": "a/b", "port": 5432, "database": "d", '
                                        '"user": "u", "password": "p"}')
    with pytest.raises(ConfigError, match="database.json"):
        load_settings(env_for(tmp_path))


@pytest.mark.parametrize("written", [
    '{"kind": "postgresql", "host": "h", "port": "abc", "database": "d", "user": "u", "password": "p"}',
    '{"kind": "postgresql", "host": "h", "port": 99999999, "database": "d", "user": "u", "password": "p"}',
    '{"kind": "postgresql", "host": "h", "port": true, "database": "d", "user": "u", "password": "p"}',
    '{"kind": "postgresql", "host": "h", "port": 5432, "database": 7, "user": "u", "password": "p"}',
    b'{"kind": "\xff"}'])
def test_every_damaged_choice_is_a_configuration_error(tmp_path, written):
    """Review I4: never a traceback (a restart loop in Docker)."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "database.json").write_bytes(written if isinstance(written, bytes) else written.encode())
    with pytest.raises(ConfigError, match="database.json"):
        load_settings(env_for(tmp_path))


def test_after_test_the_password_is_asked_again(tmp_path, monkeypatch):
    """Review I5: Test works, and the next Save needs the password, which never comes back."""
    app, chosen, _seen = saving_page(tmp_path, monkeypatch)
    client = TestClient(app, base_url=LOCAL)
    works = post(client, **PG_FORM, action="test")
    assert "Flowyard can use this database." in works.text and "Type the password again, then Save." in works.text
    assert re.search(r'<input id="choice-password"[^>]*autofocus', works.text) and 'value="pw"' not in works.text


def test_postgres_fields_with_sqlite_chosen_are_refused_and_the_choice_is_named(tmp_path, monkeypatch):
    """Review I6: a form filled for PostgreSQL never saves SQLite silently; the page says what was chosen."""
    app, chosen, _seen = saving_page(tmp_path, monkeypatch)
    client = TestClient(app, base_url=LOCAL)
    refused = post(client, **{**PG_FORM, "kind": "sqlite"}, action="save")
    assert refused.status_code == 422 and "Choose PostgreSQL, or leave its password empty." in refused.text
    assert chosen == []
    started = post(client, **PG_FORM, action="save")
    assert "PostgreSQL fy at db.example:5432" in started.text


def test_a_second_save_says_the_first_choice(tmp_path, monkeypatch):
    """Review M13."""
    app, chosen, _seen = saving_page(tmp_path, monkeypatch)
    first, second = TestClient(app, base_url=LOCAL), TestClient(app, base_url=LOCAL)
    token_first, token_second = token_of(first), token_of(second)
    first.post("/choose-database", data={"token": token_first, **PG_FORM, "action": "save"})
    answer = second.post("/choose-database", data={"token": token_second, "kind": "sqlite", "action": "save"})
    assert "Another choice was saved first: PostgreSQL fy at db.example:5432" in answer.text
    assert chosen == [{**{k: v for k, v in PG_FORM.items() if k != "port"}, "port": 5432}]


def test_while_flowyard_starts_every_address_says_so(tmp_path, monkeypatch):
    """Review M12: the page stays up while the database is made ready, its address never closed meanwhile."""
    app, chosen, _seen = saving_page(tmp_path, monkeypatch)
    client = TestClient(app, base_url=LOCAL)
    post(client, kind="sqlite", action="save")
    assert 'http-equiv="refresh"' in client.get("/workflows").text
    assert client.get("/healthz").json() == {"status": "starting"}


def test_a_folder_that_becomes_unwritable_says_the_chown(tmp_path, monkeypatch):
    """Review I8: the answer of a save that cannot write the choice."""
    app, chosen, _seen = saving_page(tmp_path, monkeypatch)

    def refuse(*_args):
        raise PermissionError("no")

    monkeypatch.setattr(dbchoice, "save", refuse)
    answer = post(TestClient(app, base_url=LOCAL), **PG_FORM, action="save")
    assert "Flowyard cannot write to its data folder" in answer.text and "chown -R" in answer.text and chosen == []


def test_odd_input_is_refused_not_a_server_error(tmp_path, monkeypatch):
    """Review M9, M10, M11: a token not in ASCII, a port in other digits, a body too large."""
    app, chosen, _seen = saving_page(tmp_path, monkeypatch)
    client = TestClient(app, base_url=LOCAL)
    token_of(client)
    assert client.post("/choose-database", data={"token": "žluťoučký", "kind": "sqlite"}).status_code == 403
    assert post(client, **{**PG_FORM, "port": "²"}, action="test").status_code == 422
    assert client.post("/choose-database", content=b"x" * (3 * 1024 * 1024),
                       headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 413


def test_after_a_refused_postgresql_sqlite_is_saved(tmp_path, monkeypatch):
    """A PostgreSQL that did not answer leaves its host in the form (the password never comes back): switching to
    SQLite and saving takes SQLite; only a password typed with SQLite chosen says to choose PostgreSQL."""
    app, chosen, _seen = saving_page(tmp_path, monkeypatch)
    client = TestClient(app, base_url=LOCAL)
    answer = post(client, **{**PG_FORM, "kind": "sqlite", "password": ""}, action="save")
    assert answer.status_code == 200 and chosen == [{"kind": "sqlite"}]


def test_postgresql_s_fields_hide_while_sqlite_is_chosen():
    """The owner, 3. 12. (TODO): PostgreSQL's fields stay hidden until PostgreSQL is chosen, so nobody fills them in
    and saves with SQLite still chosen. A style, no script (the page works without JavaScript); the walk-through sees
    it in a browser."""
    from pathlib import Path

    css = (Path(__file__).resolve().parents[1] / "flowyard/static/css/elements.css").read_text()
    assert ('.choose-database-form:has(input[name="kind"][value="sqlite"]:checked) .choose-database-postgres '
            '{ display: none; }') in css
