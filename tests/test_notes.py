# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 62 (the owner, 8. 12.): sticky notes are part of a workflow's content, stuck to a step's side or free on the
canvas. The server keeps their shape (flowyard/engine/notes.py, from definitions._structure); a run ignores them."""
from __future__ import annotations

import copy

import pytest

from flowyard import definitions
from flowyard.engine import listed, notes, walk
from tests._engine import context, definition, edge, fields, node


def _flow(with_notes=None):
    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", "1")), 200)],
                      [edge("m", "s")])
    if with_notes is not None:
        flow["notes"] = with_notes
    return flow


GOOD = [{"id": "n1", "text": "Token is Pavel's\nsecond line", "step": "s", "side": "right"},
        {"id": "n2", "text": "x", "position": [40, 80.5]}]


def _note_errors(flow):
    errors, _warnings = definitions.check(flow, full=True)
    return [problem for problem in errors if problem.message in (notes.BAD_NOTES, notes.BAD_NOTE_TEXT, notes.BAD_NOTE_PLACE,
                                                                    notes.NOTE_OF_NO_STEP)]


def test_a_workflow_keeps_stuck_and_free_notes():
    assert _note_errors(_flow(GOOD)) == []
    assert _note_errors(_flow()) == []  # an old definition without notes stays valid
    assert listed(_flow(GOOD), "notes") == GOOD


def _changed(change):
    found = copy.deepcopy(GOOD)
    change(found)
    return found


@pytest.mark.parametrize("bad", [
    "not a list",
    [{"id": f"n{index}", "text": "x", "position": [0, 0]} for index in range(notes.MAX_NOTES + 1)],
    _changed(lambda found: found[0].pop("id")),
    _changed(lambda found: found[1].update(id="n1")),
    _changed(lambda found: found[0].update(id="n" * (notes.MAX_ID + 1))),
    _changed(lambda found: found[0].update(text=7)),
    _changed(lambda found: found[0].update(text="x" * (notes.MAX_TEXT + 1))),
    _changed(lambda found: found[0].update(text="bad\x00one")),
    _changed(lambda found: found[0].update(side="middle")),
    _changed(lambda found: found[0].update(position=[1, 2])),
    _changed(lambda found: (found[1].pop("position"))),
    _changed(lambda found: found[1].update(position=[1, "2"])),
    _changed(lambda found: found[1].update(position=[1, 2, 3])),
    _changed(lambda found: found[1].update(position=[True, 2])),
    _changed(lambda found: found[0].update(step="gone")),
    [7],
])
def test_a_note_of_another_shape_is_refused(bad):
    assert len(_note_errors(_flow(bad))) == 1


def test_a_workflow_with_notes_runs_as_without():
    def run(flow):
        return walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=lambda _record: None)

    with_notes, without = run(_flow(GOOD)), run(_flow())
    assert with_notes.status == without.status
    assert with_notes.last_items == without.last_items
