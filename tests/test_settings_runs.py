# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Runs (design of runs, B9; plan 13, Task 6): the limits of runs within their ranges,
the internal hosts HTTP Request may call, how much room the files take; admins only."""
from __future__ import annotations

import html

from flowyard import instance_settings
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login

FIELDS = {"data_store_kb": "512", "max_minutes": "20", "file_max_mb": "50", "files_max_mb": "500", "keep_days": "60",
          "keep_per_workflow": "200", "versions_kept": "40", "http_allowed_hosts": "10.0.0.5\n*.corp.test:443"}


def test_an_admin_saves_the_limits_and_the_hosts(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/settings?section=runs").text
    assert 'action="/settings/runs"' in page
    assert 'value="1024"' in page
    assert "0 B" in html.unescape(page)
    answer = client.post("/settings/runs", data={"csrf_token": form_token(client, "/settings?section=runs"), **FIELDS})
    assert answer.status_code == 303 and "saved=runs_saved" in answer.headers["location"]
    with client.app.state.database.session() as db:
        assert (instance_settings.run_data_store_bytes(db), instance_settings.run_max_minutes(db),
                instance_settings.run_keep_days(db), instance_settings.run_keep_per_workflow(db)) == (512 * 1024, 20, 60, 200)
        assert instance_settings.http_allowed_hosts(db) == ["10.0.0.5", "*.corp.test:443"]


def test_a_value_out_of_its_range_or_a_host_that_is_no_pattern_is_refused_at_its_field(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings?section=runs")
    for field, value in (("max_minutes", "0"), ("keep_days", "abc"), ("file_max_mb", "4096"),
                         ("http_allowed_hosts", "http://nope")):
        answer = client.post("/settings/runs", data={"csrf_token": token, **FIELDS, field: value})
        assert answer.status_code == 422, field
        assert f'id="field-{field}"' in answer.text and 'aria-invalid="true"' in answer.text, field
    with client.app.state.database.session() as db:
        assert instance_settings.run_max_minutes(db) == 10  # nothing of a refused form is saved
