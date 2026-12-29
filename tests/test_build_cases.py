# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 91: what the window of a value writes (frontend/src/build/operations.js) is worked out here as its cases say; the editor's tests
read the same file, so the two never part."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from flowyard.engine.expressions import default_engine
from flowyard.engine.sandbox import FlowyardSandbox
from flowyard.web.editor_texts import EDITOR_TEXTS

BUILD = Path(__file__).resolve().parents[1] / "frontend/src/build"
CASES = json.loads((BUILD / "operations.cases.json").read_text(encoding="utf-8"))


def worked_out(text, given=None):
    return default_engine.evaluate(text, {"json": {**CASES["data"], "v": given}})


@pytest.mark.parametrize("case", CASES["changes"], ids=lambda case: f"{case['id']} {case['expression']}")
def test_each_change_gives_what_its_case_says(case):
    found = worked_out(case["expression"], case["given"])
    assert found == case["gives"] and type(found) is type(case["gives"])


@pytest.mark.parametrize(("theirs", "ours"), CASES["same"])
def test_what_people_write_and_what_the_window_makes_of_it_are_the_same(theirs, ours):
    assert worked_out(theirs) == worked_out(ours)


@pytest.mark.parametrize("case", CASES["joined"], ids=lambda case: case["expression"])
def test_a_joined_value_gives_what_its_case_says(case):
    assert worked_out(case["expression"]) == case["gives"]


def test_every_filter_the_window_writes_is_there():
    named = set(re.findall(r'\bcall\("([a-z_]+)"', (BUILD / "operations.js").read_text(encoding="utf-8")))
    assert len(named) > 20 and named <= set(FlowyardSandbox().filters)


def test_every_word_of_the_changes_is_given_to_the_editor():
    """They are data (label, hint, choices), which the test of t("…") does not see: Count and Sort stayed English."""
    source = (BUILD / "operations.js").read_text(encoding="utf-8")
    said = set(re.findall(r'\b(?:label|hint): "([^"]+)"', source)) | set(re.findall(r'(?<!example: )(?<!\()\["[^"]*", "([^"]+)"\](?!\.includes)', source))
    words = {one for one in said if re.search("[A-Za-z]{2}", one)}
    assert {"Count", "Sort", "Text", "comma", "the first", "UPPERCASE"} <= words and words - set(EDITOR_TEXTS) == set()
