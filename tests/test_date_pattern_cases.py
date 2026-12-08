# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 64: the editor's sample of a date pattern (frontend/src/settings/datePattern.js) and the server's formatting
read the same cases, so the window never shows what a run would write otherwise."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from flowyard.nodes.data import _directives

CASES = json.loads((Path(__file__).resolve().parents[1] / "frontend/src/settings/datePattern.cases.json")
                   .read_text(encoding="utf-8"))
WHEN = datetime.fromisoformat(CASES["date"].replace("Z", "+00:00"))


@pytest.mark.parametrize(("pattern", "zone", "expected"), CASES["cases"])
def test_the_server_writes_the_pattern_as_the_editor_shows_it(pattern, zone, expected):
    assert WHEN.astimezone(ZoneInfo(zone)).strftime(_directives(pattern)) == expected
