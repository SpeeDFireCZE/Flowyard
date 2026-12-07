# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Updates, the window of a new version and the restart (design of the log and
updates, A3, A6, A7, D4, D5): owners check, change the repository and the daily check, update and
restart; admins read the version and the notes; members see neither. GitHub is never asked: the
check's fetch is replaced, and so are the update itself and the restart."""
from __future__ import annotations

import json
import re

import pytest

from flowyard import __version__, instance_settings, restart, updates
from flowyard.models import AuditEvent
from flowyard.web import status
from tests._world import sign_in
from tests.test_settings_users import build_settings_world, page_of, post, redirected, text_of

NOTES = "### ✨ Features\n- Add <b>colours</b> to projects"


@pytest.fixture
def world(client):
    people, _ids = build_settings_world(client.app.state.database)
    return people


@pytest.fixture
def restarts(monkeypatch):
    calls = []
    monkeypatch.setattr(restart, "schedule", lambda app, delay=1.0: calls.append(delay))
    return calls


@pytest.fixture
def newer(client):
    """The last check found 9.9.0, newer than the running version."""
    with client.app.state.database.session() as db:
        instance_settings.set(db, updates.LATEST_KEY, "9.9.0")
        instance_settings.set(db, updates.LATEST_URL_KEY, "https://github.com/SpeeDFireCZE/flowyard/releases/tag/v9.9.0")
        instance_settings.set(db, updates.RELEASES_KEY, json.dumps({"releases": [
            {"version": "9.9.0", "url": "https://github.com/SpeeDFireCZE/flowyard/releases/tag/v9.9.0",
             "published_at": "2026-11-27T10:00:00Z", "body": NOTES}], "more": ""}))
        db.commit()


@pytest.fixture
def may_update(monkeypatch):
    monkeypatch.setattr(updates, "why_no_update", lambda settings, root=updates.ROOT: None)


def updates_page(client, person, query=""):
    sign_in(client, person)
    return page_of(client, f"/settings?section=updates{query}")


def test_the_owner_sees_the_version_and_the_controls(client, world):
    page = updates_page(client, world["owner"])
    main = text_of(page.find("main")[0])
    assert f"v{__version__}" in main and "SpeeDFireCZE/flowyard" in main
    actions = {form.attrs.get("action") for form in page.find("form")}
    assert {"/settings/updates/check", "/settings/updates/repository", "/settings/updates/daily",
            "/settings/restart"} <= actions


def test_every_admin_changes_the_updates(client, world):
    """W1: what only the owner of the instance did, every admin does."""
    page = updates_page(client, world["admin"])
    actions = {form.attrs.get("action") for form in page.find("form")}
    assert {"/settings/updates/check", "/settings/updates/repository", "/settings/updates/daily",
            "/settings/restart"} <= actions


def test_a_member_sees_no_updates(client, world):
    sign_in(client, world["mia"])
    assert client.get("/settings?section=updates").status_code == 403


def test_the_check_stores_what_github_said(client, world, monkeypatch):
    monkeypatch.setattr(updates, "_fetch", lambda repository, client: (200, [
        {"tag_name": "v9.9.0", "body": NOTES, "html_url": "https://github.com/x/y", "published_at": ""}]))
    sign_in(client, world["owner"])
    assert redirected(post(client, "/settings/updates/check"), "/settings?section=updates&saved=update_checked")
    page = page_of(client, "/settings?section=updates")
    assert "Version 9.9.0 is available." in text_of(page.find("main")[0])


def test_no_release_yet(client, world, monkeypatch):
    monkeypatch.setattr(updates, "_fetch", lambda repository, client: (404, None))
    sign_in(client, world["owner"])
    post(client, "/settings/updates/check")
    assert "No release yet." in text_of(page_of(client, "/settings?section=updates").find("main")[0])


def test_the_repository_and_the_daily_check(client, world):
    sign_in(client, world["owner"])
    assert redirected(post(client, "/settings/updates/repository", {"repository": "someone/fork"}),
                      "/settings?section=updates&saved=update_repository_saved")
    refused = post(client, "/settings/updates/repository", {"repository": "not a repository"})
    assert refused.status_code == 422 and 'id="field-repository-error"' in refused.text
    assert redirected(post(client, "/settings/updates/daily", {"check_daily": "1"}),
                      "/settings?section=updates&saved=update_daily_saved")
    with client.app.state.database.session() as db:
        state = updates.state(db)
        assert (state.repository, state.check_daily) == ("someone/fork", True)


def test_every_write_needs_the_form_token(client, world):
    sign_in(client, world["owner"])
    for path in ("/settings/updates/check", "/settings/updates/repository", "/settings/updates/daily",
                 "/settings/restart", "/settings/update"):
        assert client.post(path, data={}).status_code == 403, path


def test_a_new_version_shows_on_every_page_with_its_notes(client, world, newer, may_update):
    sign_in(client, world["owner"])
    page = page_of(client, "/")
    button = [element for element in page.find(cls="version-new")]
    assert button and "9.9.0" in text_of(button[0])
    dialog = page.by_id("update-dialog")
    assert dialog is not None
    text = client.get("/").text
    assert "<h4>✨ Features</h4>" in text and "&lt;b&gt;colours&lt;/b&gt;" in text
    assert 'action="/settings/update"' in text
    notes = [element for element in page.find(cls="release-notes")]
    assert notes and notes[0].attrs.get("tabindex") == "0" and notes[0].attrs.get("aria-label")


def test_the_window_says_why_an_update_cannot_run(client, world, newer, monkeypatch):
    monkeypatch.setattr(updates, "why_no_update", lambda settings, root=updates.ROOT: updates.NO_BRANCH)
    sign_in(client, world["owner"])
    text = client.get("/").text
    assert "This copy does not follow a branch, so it cannot update itself." in text
    assert 'action="/settings/update"' not in text


def test_an_admin_sees_the_notes_with_the_button(client, world, newer, may_update):
    sign_in(client, world["admin"])
    text = client.get("/").text
    assert "9.9.0" in text and 'action="/settings/update"' in text


def test_no_window_while_nothing_is_newer(client, world):
    sign_in(client, world["owner"])
    page = page_of(client, "/")
    assert not page.find(cls="version-new") and page.by_id("update-dialog") is None


def test_an_update_ends_on_the_waiting_page(client, world, newer, may_update, restarts, monkeypatch):
    monkeypatch.setattr(updates, "update", lambda db, settings, **kw: updates.UpdateResult(True, updates.UPDATED))
    sign_in(client, world["owner"])
    response = post(client, "/settings/update")
    assert response.status_code == 200
    assert "{{" not in response.text and "{%" not in response.text
    policy = response.headers["content-security-policy"]
    nonce = re.search(r"'nonce-([A-Za-z0-9_-]+)'", policy)[1]
    assert f'<script nonce="{nonce}">' in response.text
    assert str(status.STARTED_AT) in response.text
    assert restarts == [1.0]


def test_a_failed_update_says_why_and_does_not_restart(client, world, newer, may_update, restarts, monkeypatch):
    monkeypatch.setattr(updates, "update", lambda db, settings, **kw: updates.UpdateResult(
        False, "The new version could not be downloaded: {output}", {"output": "fatal: refusing"}))
    sign_in(client, world["owner"])
    response = post(client, "/settings/update")
    assert response.status_code == 422
    assert "The new version could not be downloaded: fatal: refusing" in response.text
    assert restarts == []


def test_other_pages_keep_the_strict_policy(client, world):
    sign_in(client, world["owner"])
    policy = client.get("/settings?section=updates").headers["content-security-policy"]
    assert "script-src 'self';" in policy and "nonce" not in policy


def test_the_restart_answers_with_the_waiting_page(client, world, restarts):
    sign_in(client, world["owner"])
    response = post(client, "/settings/restart")
    assert response.status_code == 200 and str(status.STARTED_AT) in response.text
    assert "/settings?section=updates#version" in response.text  # where it goes once Flowyard is back
    assert restarts == [1.0]
    with client.app.state.database.session() as db:
        assert db.query(AuditEvent).filter_by(action="server.restarted").count() == 1


def test_a_restart_waits_for_a_running_update(client, world, restarts):
    sign_in(client, world["owner"])

    assert updates.UPDATE_LOCK.acquire(blocking=False)
    try:
        response = post(client, "/settings/restart")
    finally:
        updates.UPDATE_LOCK.release()
    assert response.status_code == 422 and "An update is already running." in response.text
    assert restarts == []


def test_a_second_click_gets_the_waiting_page(client, world, newer, may_update, restarts, monkeypatch):
    runs = []
    monkeypatch.setattr(updates, "update", lambda db, settings, **kw: runs.append(1) or updates.UpdateResult(
        True, updates.UPDATED))
    sign_in(client, world["owner"])
    first, second = post(client, "/settings/update"), post(client, "/settings/update")
    assert (first.status_code, second.status_code) == (200, 200)
    assert str(status.STARTED_AT) in second.text
    assert runs == [1] and restarts == [1.0]  # the second click starts nothing
    assert post(client, "/settings/restart").status_code == 200 and restarts == [1.0]


def test_an_update_already_running_shows_the_waiting_page(client, world, newer, may_update, restarts, monkeypatch):
    monkeypatch.setattr(updates, "update", lambda db, settings, **kw: updates.UpdateResult(False, updates.RUNNING))
    sign_in(client, world["owner"])
    response = post(client, "/settings/update")
    assert response.status_code == 200 and str(status.STARTED_AT) in response.text
    assert restarts == []


def test_the_check_records_where_from(client, world, monkeypatch):
    monkeypatch.setattr(updates, "_fetch", lambda repository, client: (200, []))
    sign_in(client, world["owner"])
    post(client, "/settings/updates/check")
    with client.app.state.database.session() as db:
        assert db.query(AuditEvent).filter_by(action="update.checked").one().ip


def test_healthz_says_when_the_process_started(client):
    assert client.get("/healthz").json()["started"] == status.STARTED_AT


