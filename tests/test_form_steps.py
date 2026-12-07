# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 29, Task 1 (spec 2026-11-30-flowyard-web-forms-design.md): the steps Form start and Form ending, a form's
fields as a parameter of their own kind, and a form's path held per kind beside a webhook's."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from flowyard import definitions, nodes, workflow_versions, workflows
from flowyard.engine import walk
from flowyard.models import WebhookPath
from flowyard.workflow_versions import DefinitionRefused
from tests._engine import context, definition, edge, node
from tests._world import add_user

FIELDS = [{"kind": "text", "label": "Name", "name": "name", "required": True, "hint": "", "options": []},
          {"kind": "choice", "label": "Model", "name": "model", "required": False, "hint": "",
           "options": ["ThinkPad", "Mac"]}]


def form(path="orders", fields=None, **params):
    return node("f", "formTrigger", "Form", {"path": path, "title": "Order", "fields": FIELDS if fields is None
                                            else fields, **params})


def test_the_steps_and_their_params():
    start, ending = nodes.REGISTRY["formTrigger"], nodes.REGISTRY["formEnding"]
    assert (start.group, start.inputs, ending.group) == ("trigger", (), "action")
    assert [param["name"] for param in start.params] == ["path", "title", "description", "fields", "send_label", "auth",
                                                         "captcha", "turnstile_site_key"]  # plan 44
    assert next(p for p in start.params if p["name"] == "fields")["kind"] == "form_fields"
    assert [param["name"] for param in ending.params] == ["mode", "title", "text", "start_again", "start_again_label",
                                                          "url"]
    shown = {param["name"]: param.get("shown_when") for param in ending.params}
    assert shown["url"] == {"mode": ["redirect"]} and shown["text"] == {"mode": ["page"]}
    assert start.sample_items({}) == [{"json": {}}]
    assert "form_fields" in nodes.KINDS


@pytest.mark.parametrize(("fields", "field"), [
    ([{"kind": "colour", "label": "A", "name": "a", "required": False, "hint": "", "options": []}], "fields"),
    ([{**FIELDS[0], "name": "Not a name"}], "fields"),
    ([{**FIELDS[0], "label": "x" * 201}], "fields"),
    ([{**FIELDS[1], "options": [str(n) for n in range(101)]}], "fields"),
    ([dict(FIELDS[0], name=f"f{n}") for n in range(51)], "fields"),
])
def test_fields_are_checked_and_limited(fields, field):
    errors, _warnings = definitions.check(definition([form(fields=fields)], []), full=False)
    assert [(problem.node_id, problem.field) for problem in errors] == [("f", field)]


@pytest.mark.parametrize(("fields", "message"), [
    ([], "A form needs a field."),
    ([{**FIELDS[1], "options": []}], "A choice needs its options."),
    ([FIELDS[0], dict(FIELDS[0], label="Name again")], "Two fields are named {name}."),
])
def test_an_unfinished_form_warns_in_uat_and_is_refused_in_production(fields, message):
    errors, warnings = definitions.check(definition([form(fields=fields)], []), full=False)
    assert errors == [] and [problem.message for problem in warnings] == [message]
    errors, _warnings = definitions.check(definition([form(fields=fields)], []), full=True)
    assert message in [problem.message for problem in errors]


def test_a_form_path_is_held_per_kind(database):
    """A webhook and a form may share "orders" (other addresses); two forms may not."""
    with database.session() as db:
        user = add_user(db, "Sam", "member")
        hooked = workflows.create(db, user, name="Hook").id
        formed = workflows.create(db, user, name="Form").id
        other = workflows.create(db, user, name="Another form").id
        hook = definition([node("w", "webhookTrigger", "Hook", {"path": "orders"})], [])
        workflow_versions.save(db, user, hooked, target="uat", base_version=1, definition=hook)
        workflow_versions.save(db, user, formed, target="uat", base_version=1, definition=definition([form()], []))
        assert sorted(db.execute(select(WebhookPath.kind, WebhookPath.path)).all()) == [("form", "orders"),
                                                                                         ("webhook", "orders")]
        with pytest.raises(DefinitionRefused):
            workflow_versions.save(db, user, other, target="uat", base_version=1, definition=definition([form()], []))


def _ending(params, items, *, form_run=True):
    answers = []
    flow = definition([node("m", "manualTrigger", "Start"), node("e", "formEnding", "End", params, 200),
                       node("e2", "formEnding", "End again", {"mode": "page", "title": "second"}, 400)],
                      [edge("m", "e"), edge("e", "e2")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=items,
                       context=context(respond=answers.append, form_run=form_run), on_step=records.append)
    return outcome, answers, records


def test_form_ending_answers_once_and_passes_items_on():
    items = [{"json": {"name": "Ada <b>"}}, {"json": {"name": "Bob"}}]
    outcome, answers, records = _ending({"mode": "page", "title": "Thank you, {{ json.name }}", "text": "Order {{ 1040 + 2 }}",
                                         "start_again": True, "start_again_label": "Another"}, items)
    assert outcome.status == "success"
    # the first ending's answer; the worker keeps the first a run gives (Task 3 tests the run's answer)
    assert answers[0] == {"form": {"mode": "page", "title": "Thank you, Ada <b>", "text": "Order 1042",
                                   "start_again": True, "label": "Another"}}
    assert records[1].outputs["main"] == items
    _outcome, answers, _records = _ending({"mode": "redirect", "url": "https://example.com/done?n={{ json.name }}"},
                                          items[1:])
    assert answers[0] == {"form": {"mode": "redirect", "url": "https://example.com/done?n=Bob"}}


def test_form_ending_in_another_run_only_passes_on():
    items = [{"json": {"x": 1}}]
    outcome, answers, records = _ending({"mode": "page", "title": "t"}, items, form_run=False)
    assert outcome.status == "success" and answers == [] and records[1].outputs["main"] == items


def test_respond_to_webhook_answers_no_form():
    """A form's run waits for Form ending: Respond to webhook in it answers nothing."""
    answers = []
    flow = definition([node("m", "manualTrigger", "Start"), node("r", "respondToWebhook", "Answer", {}, 200)],
                      [edge("m", "r")])
    walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(respond=answers.append, form_run=True),
             on_step=lambda record: None)
    assert answers == []
