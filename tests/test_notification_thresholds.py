# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 55, Task 2: the limits of the two looked-at troubles (a full disk, a slow database) on their events' cards in
Settings → Notifications, saved with the event's texts; a limit typed wrong is refused at its field."""
from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from flowyard import watch
from flowyard.models import AuditEvent
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login

PAGE = "/settings?section=notifications"
TEXTS = {"failed_title": "", "failed_text": "", "recovered_title": "", "recovered_text": ""}


def card(page: str, name: str) -> str:
    return re.search(rf'<section class="card form-card" data-event="{name}">(.*?)</section>', page, re.DOTALL).group(1)


def save(client, name: str, **limits):
    return client.post(f"/settings/notifications/events/{name}",
                       data={"csrf_token": form_token(client, PAGE), "on": "1", **TEXTS, **limits})


def test_the_disk_and_database_cards_show_their_limits(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get(PAGE).text
    disk, database = card(page, "disk"), card(page, "database")
    assert 'name="disk_percent" value="10"' in disk and 'name="disk_gb" value="2"' in disk
    assert 'name="db_seconds" value="2"' in database and 'name="db_probes" value="3"' in database
    assert "disk_percent" not in card(page, "store")


def test_saved_limits_are_used_by_the_watch_and_audited(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert save(client, "disk", disk_percent="15", disk_gb="2,5").status_code == 303  # a decimal comma too
    assert save(client, "database", db_seconds="1.5", db_probes="5").status_code == 303
    with client.app.state.database.session() as db:
        assert watch.thresholds(db) == {"disk_percent": 15.0, "disk_gb": 2.5, "db_seconds": 1.5, "db_probes": 5.0}
        changed = [event.details for event in db.scalars(select(AuditEvent).where(
            AuditEvent.action == "settings.changed", AuditEvent.target_id.like("watch.%")))]
    assert {"changes": {"watch.disk_percent": {"from": 10.0, "to": 15.0}}} in changed
    page = client.get(PAGE).text
    assert 'name="disk_gb" value="2.5"' in card(page, "disk") and 'name="db_probes" value="5"' in card(page, "database")


@pytest.mark.parametrize(("name", "field", "typed"), [
    ("disk", "disk_percent", "x"), ("disk", "disk_percent", "-1"), ("disk", "disk_percent", "101"),
    ("disk", "disk_gb", "0"), ("database", "db_seconds", "0"), ("database", "db_probes", "0"),
    ("database", "db_probes", "2.5")])
def test_wrong_limits_are_refused_at_their_fields(client, owner, name, field, typed):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    limits = {"disk": {"disk_percent": "10", "disk_gb": "2"}, "database": {"db_seconds": "2", "db_probes": "3"}}[name]
    refused = save(client, name, **{**limits, field: typed})
    assert refused.status_code == 422
    assert f'id="field-{name}-{field}"' in refused.text and 'aria-invalid="true"' in card(refused.text, name)
    with client.app.state.database.session() as db:
        assert watch.thresholds(db) == watch.DEFAULTS


def test_an_empty_limit_is_the_default_again(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    save(client, "disk", disk_percent="20", disk_gb="5")
    assert save(client, "disk", disk_percent="", disk_gb="5").status_code == 303
    with client.app.state.database.session() as db:
        assert watch.thresholds(db)["disk_percent"] == 10.0


def test_default_texts_leave_the_limits(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    save(client, "database", db_seconds="4", db_probes="3")
    client.post("/settings/notifications/events/database/reset", data={"csrf_token": form_token(client, PAGE)})
    with client.app.state.database.session() as db:
        assert watch.thresholds(db)["db_seconds"] == 4.0
