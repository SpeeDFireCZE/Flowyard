# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 55, Task 3 (spec 2026-12-06; the owner, 6. 12.: the move shown live): the copy reports the rows it wrote, the
maintenance keeps the move's phase and counts, an admin's waiting page asks them once a second and draws a bar."""
from __future__ import annotations

import re

import pytest

from flowyard import dbmove, maintenance
from flowyard.models import AuditEvent, utcnow
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, login
from tests.test_dbmove import _counts

PROGRESS = "/settings/database/move-progress"


@pytest.fixture
def stopped():
    yield
    maintenance.end()


def test_the_copy_reports_rows_as_it_goes(database, database_url, tmp_path, monkeypatch):
    monkeypatch.setattr(dbmove, "BATCH", 1000)
    with database.session() as db:
        db.add_all([AuditEvent(action="user.login", details={}, at=utcnow()) for _ in range(2500)])
        db.commit()
    target = f"sqlite:///{tmp_path / 'target.db'}"
    dbmove.prepare(target)
    seen = []
    report = dbmove.copy(database.engine, target, progress=lambda table, done, total: seen.append((table, done, total)))
    total = sum(_counts(database_url).values())
    assert {one[2] for one in seen} == {total} == {report.rows}  # every call knows all the rows from the start
    done = [one[1] for one in seen]
    assert done == sorted(done) and done[0] == 0 and done[-1] == total
    audits = [one[1] for one in seen if one[0] == "audit_events"]
    assert len(audits) >= 3  # its table start and after each of its batches (1000, 2000, 2500)


def test_the_progress_answer_follows_the_move(client, owner, stopped):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert client.get(PROGRESS).json() == {"running": False, "phase": None, "says": "", "table": None, "done": 0,
                                           "total": 0, "seconds": 0, "failed": None}
    assert maintenance.try_begin(maintenance.MOVING)
    maintenance.progress("copying", table="executions", done=1200, total=4800)
    found = client.get(PROGRESS).json()
    assert found["running"] is True and found["phase"] == "copying" and found["table"] == "executions"
    assert (found["done"], found["total"]) == (1200, 4800) and found["seconds"] >= 0 and found["says"]
    assert "no-store" in client.get(PROGRESS).headers["cache-control"]


def test_only_an_instance_admin_reads_it(client, owner):
    from tests._world import build, sign_in

    assert client.get(PROGRESS, follow_redirects=False).status_code in (303, 401)
    people, _ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    assert client.get(PROGRESS).status_code == 403


def test_a_failed_move_is_said_on_the_answer(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    client.app.state.move_failure = "The table executions could not be copied: boom"
    try:
        found = client.get(PROGRESS).json()
    finally:
        client.app.state.move_failure = None
    assert found["running"] is False and found["failed"] == "The table executions could not be copied: boom"


def test_the_waiting_page_of_a_move_has_its_bar_and_asks_every_second():
    from flowyard.web.settings import updates

    moving = updates.waiting_page("Moving", "Wait", "/settings?section=database", progress=PROGRESS)
    html = moving.body.decode()
    nonce = re.search(r'<script nonce="([^"]+)"', html).group(1)
    assert '<progress id="move-bar"' in html and PROGRESS in html and "1000" in html
    assert f"'nonce-{nonce}'" in moving.headers["content-security-policy"]
    plain = updates.waiting_page("Restarting", "Wait", "/settings?section=updates").body.decode()
    assert "<progress" not in plain and PROGRESS not in plain
    assert 'rel="icon" href="/static/favicon.svg"' in plain  # no 404 for a favicon while it waits
