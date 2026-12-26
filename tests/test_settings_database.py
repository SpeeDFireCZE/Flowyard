# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 48, Task 3: Settings → Database (spec 2026-12-05 database move): the database used now, Test of another, Move
the data (maintenance, the copy, database.json, the restart); a failure keeps the old one; the variable decides
alone. The move's thread and the restart are run inline here."""
from __future__ import annotations

import dataclasses
import html
import json

import pytest
from sqlalchemy import create_engine, func, select, text

from flowyard import dbchoice, dbmove, maintenance, restart
from flowyard.web.settings import database as database_page
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests.test_forms import Page


@pytest.fixture
def settings(settings):  # noqa: F811 - the database chosen on the page, as an instance without the variable
    return dataclasses.replace(settings, database_from="choice")


@pytest.fixture
def inline(monkeypatch):
    restarts = []
    monkeypatch.setattr(database_page, "_in_the_background", lambda work: work())
    monkeypatch.setattr(restart, "schedule", lambda app, delay=1.0: restarts.append(app))
    yield restarts
    maintenance.end()


def page(client):
    return html.unescape(client.get("/settings?section=database").text)


def post(client, address, **values):
    token = form_token(client, "/settings?section=database")
    return client.post(address, data={"csrf_token": token, **values})


def pg_values(url):
    from sqlalchemy import make_url

    found = make_url(url)
    return {"kind": "postgresql", "host": found.host, "port": str(found.port or 5432), "database": found.database,
            "user": found.username, "password": found.password or ""}


@pytest.fixture
def pg_target():
    from tests.test_dbmove import throwaway_pg

    with throwaway_pg() as url:
        yield url


def test_only_admins_see_and_move(client, owner):
    from tests._world import build, sign_in

    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    shown = page(client)
    assert 'action="/settings/database/test"' in shown and "SQLite" in shown
    people, _ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    assert client.get("/settings?section=database").status_code == 403


def test_test_says_reachable_and_empty(client, owner, inline, pg_target):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    answer = post(client, "/settings/database/test", **pg_values(pg_target))
    assert "reachable and empty" in html.unescape(answer.text).lower()


def test_a_target_with_data_is_refused_before_maintenance(client, owner, inline, pg_target):
    dbmove.prepare(pg_target)
    dbmove.copy(client.app.state.database.engine, pg_target)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    answer = post(client, "/settings/database/move", understood="1", **pg_values(pg_target))
    assert answer.status_code == 422 and "holds Flowyard's data already (" in html.unescape(answer.text)
    assert not maintenance.on() and inline == []


def test_a_move_saves_the_choice_and_restarts(client, owner, inline, pg_target):
    settings = client.app.state.settings
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    answer = post(client, "/settings/database/move", understood="1", **pg_values(pg_target))
    assert answer.status_code == 200 and len(inline) == 1
    saved = json.loads((settings.data_dir / dbchoice.FILE).read_text())
    assert saved["kind"] == "postgresql" and saved["database"] == pg_values(pg_target)["database"]
    engine = create_engine(pg_target)
    try:
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM users")) >= 1
            moved = connection.execute(text("SELECT details FROM audit_events WHERE action = 'database.moved'")).all()
    finally:
        engine.dispose()
    assert moved and "password" not in json.dumps([str(one) for one in moved]).lower()


def test_a_failed_move_ends_maintenance_and_keeps_the_old_one(client, owner, inline, pg_target, monkeypatch):
    settings = client.app.state.settings

    def broken(*_args, **_kwargs):
        raise dbmove.MoveFailed("workflows", "disk full")

    monkeypatch.setattr(dbmove, "copy", broken)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    post(client, "/settings/database/move", understood="1", **pg_values(pg_target))
    assert not maintenance.on() and inline == [] and not (settings.data_dir / dbchoice.FILE).exists()
    shown = page(client)
    assert "workflows" in shown and "disk full" in shown


def test_the_move_needs_its_box_ticked(client, owner, inline, pg_target):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert post(client, "/settings/database/move", **pg_values(pg_target)).status_code == 422
    assert inline == []


def test_the_variable_decides_and_nothing_is_offered(client, owner, monkeypatch):
    monkeypatch.setattr(client.app.state, "settings", dataclasses.replace(client.app.state.settings,
                                                                          database_from="variable"))
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    shown = page(client)
    assert "FLOWYARD_DATABASE_URL" in shown and 'action="/settings/database/move"' not in shown
    assert post(client, "/settings/database/move", understood="1", kind="sqlite").status_code == 422
    assert func and select  # (imported for the readers of the tables above)


def test_a_move_to_sqlite_takes_its_path(client, owner, tmp_path):  # plan 75, task 4
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    shown = page(client)
    assert 'name="path"' in shown and "database-sqlite" in shown and "database-postgres" in shown
    target = tmp_path / "moved.sqlite"
    answer = post(client, "/settings/database/test", kind="sqlite", path=str(target))
    assert answer.status_code == 200 and str(target) in html.unescape(answer.text)
    refused = post(client, "/settings/database/test", kind="sqlite", path="notes.txt")
    assert refused.status_code == 422 and ".sqlite3" in html.unescape(refused.text)


@pytest.mark.parametrize("typed,at", [
    ({}, "database-host"), ({"host": "db.example.com"}, "database-name"),
    ({"host": "db.example.com", "database": "flowyard"}, "database-user"),
    ({"host": "a b", "database": "flowyard", "user": "flowyard"}, "database-host"),
    ({"host": "db.example.com", "database": "flowyard", "user": "flowyard", "port": "x"}, "database-port"),
    ({"kind": "sqlite", "path": "elsewhere.txt"}, "database-path"),
    ({"kind": "sqlite", "password": "typed for the other"}, "database-kind")])
def test_what_is_wrong_is_said_at_its_field(client, owner, typed, at):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    refused = post(client, "/settings/database/test", **{"kind": "postgresql", **typed})
    assert refused.status_code == 422
    marked = Page(refused.text).by_id(f"field-{at}")
    assert marked is not None and marked.attrs.get("aria-invalid") == "true", at
    assert Page(refused.text).described_by(marked).strip()
