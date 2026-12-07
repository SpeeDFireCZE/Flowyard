# SPDX-License-Identifier: AGPL-3.0-or-later
"""The instance's time zone in Settings → Interface (design of runs, B9; plan 13, Task 3)."""
from __future__ import annotations

import html
import re
from zoneinfo import ZoneInfo

from flowyard import instance_settings
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login


def test_an_admin_sets_the_time_zone_and_an_unknown_one_is_refused_at_its_field(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=interface").text
    assert 'name="time_zone"' in page and 'value="UTC"' in page and '<option value="Europe/Prague">' in page
    token = form_token(client, "/settings?section=interface")
    answer = client.post("/settings/interface/time-zone", data={"csrf_token": token, "time_zone": "Europe/Prague"})
    assert answer.status_code == 303 and "saved=time_zone_saved" in answer.headers["location"]
    with client.app.state.database.session() as db:
        assert instance_settings.time_zone(db) == ZoneInfo("Europe/Prague")
    refused = client.post("/settings/interface/time-zone", data={"csrf_token": token, "time_zone": "Mars/Olympus"})
    assert refused.status_code == 422
    assert "Unknown time zone: write it as Region/City, e.g. Europe/Prague." in html.unescape(refused.text)
    assert 'aria-invalid="true"' in refused.text


def test_a_refused_time_zone_shows_what_was_typed(client, owner):
    """Review of plan 13, M8: as the other refused forms of the settings."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=interface")
    refused = client.post("/settings/interface/time-zone", data={"csrf_token": token, "time_zone": "Europe/Prag"})
    field = re.search(r'<input[^>]*id="field-time_zone"[^>]*>', refused.text).group(0)
    assert refused.status_code == 422 and 'value="Europe/Prag"' in field
