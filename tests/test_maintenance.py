# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 48, Task 2: maintenance while the database moves (the owner, 5. 12.: maintenance, with a bar so that people
know): every page shows the bar; every write answers 503 with Retry-After and the sentence;
the schedules, the queue, the mailboxes, the chats and the tasks take nothing."""
from __future__ import annotations

import html

import pytest

from flowyard import i18n, instance_settings, maintenance
from flowyard.models import utcnow
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login


@pytest.fixture
def moving():
    assert maintenance.try_begin(maintenance.MOVING)
    yield
    maintenance.end()


def test_writes_are_refused_while_moving(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=log")
    assert maintenance.try_begin(maintenance.MOVING)
    try:
        answers = [client.post("/settings/log/app/rotation", data={"csrf_token": token, "at": "5", "unit": "mb", "backups": "2"}),
                   client.post("/webhook/anything", json={}),
                   client.post("/form/anything", data={"csrf_token": token}),
                   client.patch("/api/v1/workflows/1", json={"name": "x"}, headers={"X-Flowyard": "1"})]
    finally:
        maintenance.end()
    for answer in answers:
        assert answer.status_code == 503 and answer.headers["retry-after"] == "30", answer.request.url
        assert "moving to another database" in html.unescape(answer.text)
    assert answers[1].headers["content-type"].startswith("application/json")
    assert client.post("/settings/log/app/rotation", data={"csrf_token": token, "at": "5", "unit": "mb", "backups": "2"}
                       ).status_code == 303


def test_pages_show_the_bar(client, owner, moving):
    assert "data-maintenance" in client.get("/login").text
    login_page = client.get("/login")
    assert "moving to another database" in html.unescape(login_page.text)


def test_the_loops_take_nothing(database, moving):
    from flowyard import tasks
    from flowyard.runs import chats, mailboxes, queue, scheduler

    now = utcnow()
    with database.session() as db:
        assert scheduler.tick(db, now) == []
        assert queue.claim(db, "w", now) is None
        assert mailboxes._claim(db, now) == [] and chats._claim(db, None, now) == []
    ran = []
    runner = tasks.TaskRunner(database, None, None)
    runner_round = runner._round
    import flowyard.tasks as task_module

    original = task_module.run
    task_module.run = lambda *args, **kwargs: ran.append(args)
    try:
        runner_round(now)
    finally:
        task_module.run = original
    assert ran == []


def test_the_bar_says_in_the_reader_s_language_what_happens(client, owner):
    """The move's thread has no reader: its words were put into the bar in English."""
    with client.app.state.database.session() as db:
        instance_settings.set(db, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
    assert maintenance.try_begin(maintenance.MOVING)
    try:
        maintenance.progress("waiting")
        assert i18n.translate(maintenance.PHASES["waiting"], "cs") in html.unescape(client.get("/login").text)
        maintenance.progress("copying", table="users", done=3, total=40)
        page = html.unescape(client.get("/login").text)
        assert i18n.translate(maintenance.PHASES["copying"], "cs") in page and "users (7 %)" in page
        assert maintenance.state()["on"] and maintenance.state()["since"] is not None
    finally:
        maintenance.end()
    assert maintenance.state()["on"] is False and not maintenance.on()
