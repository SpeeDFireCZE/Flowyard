# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 63 (the owner, 8. 12.): a schedule by cron. The server's reading of cron counts the slots; the editor reads the
same cases (frontend/src/cron.cases.json) only to light its buttons."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from flowyard import cron

CASES = json.loads((Path(__file__).resolve().parents[1] / "frontend/src/cron.cases.json").read_text(encoding="utf-8"))
PRAGUE = ZoneInfo("Europe/Prague")


def local(text):
    return datetime.fromisoformat(text).replace(tzinfo=PRAGUE)


@pytest.mark.parametrize("case", CASES["read"], ids=lambda case: case["text"])
def test_a_cron_reads_as_the_shared_cases_say(case):
    found = cron.parse(case["text"])
    weekdays = sorted((day + 1) % 7 for day in found.weekdays)  # back to cron's Sunday 0
    assert [sorted(found.minutes), sorted(found.hours), sorted(found.days), sorted(found.months), weekdays] \
        == case["rows"]


@pytest.mark.parametrize("text", CASES["refused"])
def test_a_cron_that_does_not_read_is_refused(text):
    with pytest.raises(cron.CronError):
        cron.parse(text)


def test_a_refusal_says_which_part_and_why():
    with pytest.raises(cron.CronError) as refused:
        cron.parse("* 24 * * *")
    assert (refused.value.message, refused.value.values) == (
        cron.OUT_OF_RANGE, {"part_label": "Hour", "value": "24", "low": 0, "high": 23})
    with pytest.raises(cron.CronError) as refused:
        cron.parse("* * * *")
    assert refused.value.message == cron.FIVE_PARTS


def test_a_part_written_in_full_is_not_restricted():  # Review Focus 2
    found = cron.parse("0 8 1-31 * 1-5")
    assert not found.days_restricted and found.weekdays_restricted
    assert not cron.parse("0 8 * * 0-6").weekdays_restricted


def test_weekday_hours_every_minute():
    runs = cron.next_runs("* 7-18 * * 1-5", local("2026-12-11T18:58"), PRAGUE, 3)  # a Friday
    assert [run.astimezone(PRAGUE).isoformat()[:16] for run in runs] == \
        ["2026-12-11T18:59", "2026-12-14T07:00", "2026-12-14T07:01"]
    assert all(run.tzinfo == UTC for run in runs)


def test_a_day_written_in_full_keeps_to_the_weekdays():  # Review Focus 2
    runs = cron.next_runs("0 8 1-31 * 1-5", local("2026-12-11T09:00"), PRAGUE, 2)  # a Friday
    assert [run.astimezone(PRAGUE).date().isoformat() for run in runs] == ["2026-12-14", "2026-12-15"]


def test_both_day_parts_restricted_run_on_either():
    runs = cron.next_runs("0 8 1 * 1", local("2026-12-01T09:00"), PRAGUE, 3)  # 1. 12. 2026 is a Tuesday
    assert [run.astimezone(PRAGUE).date().isoformat() for run in runs] == ["2026-12-07", "2026-12-14", "2026-12-21"]
    first = cron.next_runs("0 8 1 * 1", local("2026-12-28T09:00"), PRAGUE, 1)[0]
    assert first.astimezone(PRAGUE).date().isoformat() == "2027-01-01"


def test_summer_time_skips_the_missing_slot_and_runs_the_repeated_once():  # Review Focus 1
    spring = cron.next_runs("30 2 * * *", local("2026-03-28T03:00"), PRAGUE, 2)
    assert [run.astimezone(PRAGUE).isoformat()[:16] for run in spring] == ["2026-03-30T02:30", "2026-03-31T02:30"]
    autumn = cron.next_runs("30 2 * * *", local("2026-10-24T03:00"), PRAGUE, 2)
    assert [run.astimezone(UTC).isoformat()[:16] for run in autumn] == ["2026-10-25T00:30", "2026-10-26T01:30"]
    # within the repeated hour, after its first 02:30, the second 02:30 does not run
    second = datetime(2026, 10, 25, 0, 45, tzinfo=UTC)  # 02:45 of the first pass
    assert cron.next_runs("30 2 * * *", second, PRAGUE, 1)[0] == datetime(2026, 10, 26, 1, 30, tzinfo=UTC)


def test_rare_days_run_and_impossible_ones_never():  # Review Focus 4
    assert cron.next_runs("0 0 29 2 *", local("2026-12-08T00:00"), PRAGUE, 1)[0].astimezone(PRAGUE).year == 2028
    assert cron.next_runs("0 0 29 2 *", local("2097-03-01T00:00"), PRAGUE, 1)[0].astimezone(PRAGUE).year == 2104
    for text in ("0 0 30 2 *", "0 0 31 4,6,9,11 *"):
        with pytest.raises(cron.CronError) as refused:
            cron.next_runs(text, local("2026-12-08T00:00"), PRAGUE, 1)
        assert refused.value.message == cron.NEVER


def test_the_slot_is_strictly_after():
    after = local("2026-12-08T08:00")
    assert cron.next_after(cron.parse("0 8 * * *"), after, PRAGUE).astimezone(PRAGUE).isoformat()[:16] \
        == "2026-12-09T08:00"



def test_every_hour_keeps_its_rhythm_through_the_repeated_hour():
    """Review of plans 63 and 68, Minor 1: */15 skipped 75 minutes of real time on 25. 10.; a fixed hour (30 2 * * *)
    still runs once (test_summer_time_skips_the_missing_slot_and_runs_the_repeated_once)."""
    runs = cron.next_runs("*/15 * * * *", datetime(2026, 10, 25, 0, 30, tzinfo=UTC), PRAGUE, 8)
    assert [run.isoformat()[11:16] for run in runs] == ["00:45", "01:00", "01:15", "01:30", "01:45", "02:00", "02:15",
                                                        "02:30"]
