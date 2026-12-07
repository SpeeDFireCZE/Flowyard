# SPDX-License-Identifier: AGPL-3.0-or-later
"""Golden workflows (design 0.1, 6.4; design of runs, B2): each file of tests/golden is a definition
with the outputs its steps must give; a change of the engine's rules shows here."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from flowyard.engine import walk
from tests._engine import context

GOLDEN = sorted((Path(__file__).parent / "golden").glob("*.json"))


@pytest.mark.parametrize("path", GOLDEN, ids=[path.stem for path in GOLDEN])
def test_a_golden_workflow_gives_its_outputs(path):
    case = json.loads(path.read_text(encoding="utf-8"))
    records = []
    outcome = walk.run(case["definition"], start_node_id=case["start"], first_items=case["first_items"],
                       context=context(), on_step=records.append)
    assert outcome.status == case["status"], (outcome.error_message, outcome.error_values)
    seen = {record.node_name: {"status": record.status,
                               "outputs": {name: [item["json"] for item in items]
                                           for name, items in record.outputs.items()}}
            for record in records}
    assert seen == case["steps"]
    assert [record.position for record in records] == list(range(len(records)))
    if "error_step" in case:
        assert outcome.error_node_id == next(node["id"] for node in case["definition"]["nodes"]
                                             if node["name"] == case["error_step"])


def test_there_are_golden_workflows():
    assert len(GOLDEN) >= 6
