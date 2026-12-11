# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step Email received (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23, Task 3): its window,
its sample for a run by hand, and what a definition must say for it to look."""
from __future__ import annotations

from flowyard import definitions, nodes
from tests._engine import definition, edge, node


def trigger(params=None, credential=4):
    made = node("t", "emailTrigger", "Mail", {"folder": "INBOX", **(params or {})})  # as the editor puts a step
    if credential is not None:
        made["credentials"] = {"mailbox": credential}
    return definition([made, node("n", "noOp", "Next", {}, 200)], [edge("t", "n")])


def test_the_step_is_a_trigger_with_a_mailbox():
    step = nodes.REGISTRY["emailTrigger"]
    assert step.is_trigger() and step.group == "trigger" and step.inputs == ()
    assert step.credential_slots == [{"name": "mailbox", "label": "Mailbox", "types": ["imap"]}]
    assert {param["name"]: param.get("default") for param in step.params} == {
        "folder": "INBOX", "every": 5, "after": "read", "move_to": "", "attachments": True, "uat_too": False,
        "only_when": [], "only_combine": "all"}  # plan 76: Only when
    sample = step.sample_items(trigger()["nodes"][0])
    assert sample == [{"json": {"from": {"name": "", "address": ""}, "to": [], "cc": [], "reply_to": [], "subject": "",
                                "date": "", "message_id": "", "text": "", "html": "", "attachments": []}}]


def test_a_definition_says_how_often_where_and_with_what():
    errors, warnings = definitions.check(trigger({"every": 0}), full=False)
    assert [(one.field, one.message) for one in errors] == [("every", "Every 1 to 1440 minutes.")]
    errors, _ = definitions.check(trigger({"every": 1441, "folder": "In\nbox", "move_to": "a\rb"}), full=False)
    assert {(one.field, one.message) for one in errors} == {
        ("every", "Every 1 to 1440 minutes."), ("folder", "A folder's name is one line."),
        ("move_to", "A folder's name is one line.")}
    errors, warnings = definitions.check(trigger({"after": "move"}, credential=None), full=False)
    assert errors == [] and {(one.field, one.message) for one in warnings} == {
        ("mailbox", "Choose the mailbox's credential."), ("move_to", "Fill this in.")}
    errors, _ = definitions.check(trigger({"after": "move", "move_to": "Done"}), full=True)
    assert errors == []


def test_move_to_the_folder_it_looks_at_is_refused():
    """Review of plan 23, M1: each look would run the moved mail again."""
    errors, _ = definitions.check(trigger({"after": "move", "move_to": "inbox"}), full=False)
    assert [(one.field, one.message) for one in errors] == [("move_to", "Move to another folder than the one it looks at.")]
    errors, _ = definitions.check(trigger({"folder": "Orders", "after": "move", "move_to": "Orders"}), full=False)
    assert [one.field for one in errors] == ["move_to"]
    errors, _ = definitions.check(trigger({"folder": "Orders", "after": "move", "move_to": "orders"}), full=False)
    assert errors == []  # names of folders other than INBOX tell case apart
