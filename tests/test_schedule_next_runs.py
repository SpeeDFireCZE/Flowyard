# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 63: the step window's builder of a cron asks the server for the rule in words and its next five runs, in the
instance's time zone (POST /api/v1/schedule/next-runs)."""
from __future__ import annotations

import pytest

from flowyard import instance_settings
from flowyard.models import User
from tests._world import API, build, sign_in

ROUTE = "/api/v1/schedule/next-runs"


@pytest.fixture
def signed_in(client):
    people, _ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        instance_settings.set(db, "instance.time_zone", "Europe/Prague")
    client.mia_id = people["mia"].id
    return sign_in(client, people["mia"])


def test_the_next_five_runs_in_the_instances_zone(signed_in):
    answer = signed_in.post(ROUTE, json={"cron": "0 8 * * 1-5"}, headers=API)
    assert answer.status_code == 200
    found = answer.json()
    assert found["zone"] == "Europe/Prague" and len(found["runs"]) == 5
    assert all(run.endswith(("+01:00", "+02:00")) and run[11:16] == "08:00" for run in found["runs"])
    assert found["says"] == "At 8:00, Monday to Friday."


def test_the_words_come_in_the_readers_language(signed_in):
    with signed_in.app.state.database.session() as db:
        db.get(User, signed_in.mia_id).language = "cs"
        db.commit()
    answer = signed_in.post(ROUTE, json={"cron": "* 7-18 * * 1-5"}, headers=API)
    assert answer.json()["says"] == "Každou minutu od 7:00 do 18:59, ve dnech pondělí až pátek."


@pytest.mark.parametrize(("cron", "said"), [("* 24 * * *", "Hour: 24 is not from 0 to 23."),
                                             ("0 0 30 2 *", "This cron never runs."),
                                             ("", "A cron has five parts: minute, hour, day of the month, month, "
                                                  "day of the week.")])
def test_a_cron_that_does_not_read_or_never_runs_is_said_in_words(signed_in, cron, said):
    answer = signed_in.post(ROUTE, json={"cron": cron}, headers=API)
    assert answer.status_code == 422 and answer.json() == {"error": said}


def test_a_text_too_long_is_refused(signed_in):
    assert signed_in.post(ROUTE, json={"cron": "1," * 150}, headers=API).status_code == 422


def test_nobody_signed_out_asks(client):
    assert client.post(ROUTE, json={"cron": "* * * * *"}, headers=API).status_code == 401
