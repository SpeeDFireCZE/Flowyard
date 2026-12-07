# SPDX-License-Identifier: AGPL-3.0-or-later
"""The review of plans 48 and 49 (5. 12.): each finding pinned by a test."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, select, text

from flowyard import dbchoice, dbmove, maintenance, restart
from flowyard.web.settings import database as database_page
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests.test_dbmove import throwaway_pg
from tests.test_settings_database import pg_values


@pytest.fixture
def settings(settings):  # noqa: F811 - the database chosen on the page
    import dataclasses

    return dataclasses.replace(settings, database_from="choice")


@pytest.fixture
def pg_target():
    with throwaway_pg() as url:
        yield url


# --- I1: one move at a time ------------------------------------------------------------------------------------------

def test_one_move_at_a_time():
    assert maintenance.try_begin(maintenance.MOVING) is True
    try:
        assert maintenance.try_begin(maintenance.MOVING) is False
    finally:
        maintenance.end()
    assert maintenance.try_begin(maintenance.MOVING) is True
    maintenance.end()


def test_a_second_move_is_refused_while_one_runs(client, owner, pg_target, monkeypatch):
    monkeypatch.setattr(database_page, "_in_the_background", lambda work: None)  # the first one never ends here
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=database")
    first = client.post("/settings/database/move", data={"csrf_token": token, "understood": "1", **pg_values(pg_target)})
    assert first.status_code == 200 and maintenance.on()
    try:
        maintenance.state()  # still the first one's
        assert maintenance.try_begin(maintenance.MOVING) is False
    finally:
        maintenance.end()


# --- I2: what maintenance stops ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("address", ["/webhook/anything", "/webhook-uat/anything", "/credentials/oauth2/callback",
                                     "/auth/oidc/1/callback"])
def test_calls_that_write_on_get_are_paused_too(client, address):
    maintenance.begin(maintenance.MOVING)
    try:
        answer = client.get(address)
    finally:
        maintenance.end()
    assert answer.status_code == 503 and answer.headers["retry-after"] == "30"


# --- I4 and M1: the copy --------------------------------------------------------------------------------------------

def test_wide_tables_go_in_small_batches():
    from flowyard.models import Base

    tables = {table.name: table for table in Base.metadata.sorted_tables}
    assert dbmove.batch_for(tables["execution_steps"]) <= 50 and dbmove.batch_for(tables["approvals"]) <= 50
    assert dbmove.batch_for(tables["users"]) == dbmove.BATCH


def test_an_empty_json_column_stays_empty(database, tmp_path):
    from flowyard.models import Execution
    from tests.test_run_upkeep import make_run
    from tests._world import add_user
    from flowyard import workflows

    with database.session() as db:
        user = add_user(db, "Uma", "member")
        flow = workflows.create(db, user, name="Kept").id
    make_run(database, flow, status="queued")
    target = f"sqlite:///{tmp_path / 'target.db'}"
    dbmove.prepare(target)
    dbmove.copy(database.engine, target)
    engine = create_engine(target)
    try:
        with engine.connect() as connection:
            before = connection.scalar(text("SELECT count(*) FROM executions WHERE response IS NULL"))
    finally:
        engine.dispose()
    with database.session() as db:
        assert before == db.scalar(select(__import__("sqlalchemy").func.count()).select_from(Execution)
                                   .where(Execution.response.is_(None))) >= 1


# --- M2: a failure after the choice was saved puts the old one back -------------------------------------------------

def test_a_failed_restart_puts_the_old_choice_back(client, owner, pg_target, monkeypatch):
    settings = client.app.state.settings
    monkeypatch.setattr(database_page, "_in_the_background", lambda work: work())

    def broken(app, delay=1.0):
        raise RuntimeError("cannot restart")

    monkeypatch.setattr(restart, "schedule", broken)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=database")
    client.post("/settings/database/move", data={"csrf_token": token, "understood": "1", **pg_values(pg_target)})
    assert not (settings.data_dir / dbchoice.FILE).exists() and not maintenance.on()
    assert dbmove.holds_data(pg_target) == []


# --- M5: files of a send that lost the race go ----------------------------------------------------------------------

def test_files_of_a_send_that_lost_are_not_kept(client, monkeypatch):
    from flowyard.models import RunFile
    from flowyard.runs import approvals
    from tests.test_fill_pages import csrf, waiting
    from tests._world import build

    _people, ids = build(client.app.state.database)
    run_id, token = waiting(client, ids)
    monkeypatch.setattr(approvals, "fill", lambda *args, **kwargs: False)
    client.post(f"/fill/{token}", data={"csrf_token": csrf(client, f"/fill/{token}"), "city": "Brno"},
                files={"photo": ("me.png", b"\x89PNG-data", "image/png")})
    with client.app.state.database.session() as db:
        assert db.scalars(select(RunFile).where(RunFile.execution_id == run_id)).all() == []
    folder = client.app.state.settings.data_dir / "files" / str(run_id)
    assert not folder.exists() or not any(folder.iterdir())
    assert json  # (the bodies above)
