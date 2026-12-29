# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the second review of plans 89 and 90 found (28. 12. 2026): workflows from n8n that ran and did something else than there, and
nobody was told. The rule: right, or the run stops, or it is said. The files are written for these tests."""
from __future__ import annotations

import json
import time

import pytest

from flowyard.foreign import patterns
from flowyard.foreign.made import Said
from tests._speed import slower
from tests.test_foreign_import import _links, _node
from tests.test_foreign_review import call, came, ran, shop, shown  # noqa: F401 - shop is a fixture
from tests.test_foreign_steps import one


def to(*names, index=0):
    return [{"node": name, "type": "main", "index": index} for name in names]


def rows(name, *items):
    """A step that gives these items."""
    return _node(name, "code", {"jsCode": f"return {json.dumps(list(items))}"}, 2)


START = _node("Start", "manualTrigger")
YES = {"conditions": {"conditions": [{"leftValue": "={{ $json.id }}", "rightValue": 1, "operator": {"type": "number", "operation": "equals"}}], "combinator": "and"}}

# --- C2: another step's item -------------------------------------------------------------------------------------------


def test_each_item_reads_its_own_of_another_step(shop):  # noqa: F811
    """The critical one: every mail had the name of the first customer."""
    people = [{"id": 1, "name": "Ada"}, {"id": 2, "name": "Bob"}, {"id": 1, "name": "Cyd"}]
    found = [START, rows("People", *people), _node("Is one", "if", YES, 2), call("Call", shop, "/one"), shown("Mail", "={{ $('People').item.json.name }} {{ $node[\"People\"].json.id }}"),
             shown("First", "={{ $('People').first().json.name }}")]
    _steps, notes, definition = came(found, _links(("Start", "People"), ("People", "Is one"), ("Is one", "Call"), ("Call", "Mail"), ("Mail", "First")))
    outcome, gave = ran(definition)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert gave["Mail"]["main"] == [{"text": "Ada 1"}, {"text": "Cyd 1"}] and gave["First"]["main"] == [{"text": "Ada"}] * 2 and "Mail" not in notes


# --- C3: what is turned off -------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("node", "outputs"), [
    (_node("Off", "if", YES, 2, disabled=True), 2), (_node("Off", "switch", {"rules": {"values": [YES, YES]}, "options": {"fallbackOutput": "extra"}}, 3, disabled=True), 3),
    (_node("Off", "compareDatasets", {"mergeByFields": {"values": [{"field1": "id", "field2": "id"}]}}, 2.3, disabled=True), 4)])
def test_a_step_that_is_turned_off_gives_on_by_its_first_output_only(node, outputs):
    """A Delete behind "false" of an IF that was off ran for every row."""
    names = ["Kept", *(f"Delete {number}" for number in range(1, outputs))]
    found = [START, rows("Rows", {"id": 1}, {"id": 2}), rows("Others", {"id": 9}), node, *(_node(name, "noOp") for name in names)]
    links = {**_links(("Start", "Rows"), ("Start", "Others"), ("Rows", "Off")), "Off": {"main": [to(name) for name in names]}}
    if outputs == 4:
        links["Others"] = {"main": [to("Off", index=1)]}
    _steps, notes, definition = came(found, links)
    outcome, gave = ran(definition)
    assert outcome.status == "success" and gave["Kept"]["main"] == [{"id": 1}, {"id": 2}] and not set(gave) & set(names[1:])
    assert all(name in notes["Off"] for name in names[1:]) and "turned off" in notes["Off"] and (outputs < 4 or "Others" in notes["Off"])


def test_a_placeholder_that_is_turned_off_gives_on_by_its_first_output_only():
    odd = _node("Off", "switch", {"dataType": "string", "rules": {"rules": [{"value2": "a"}]}}, 1, disabled=True)
    links = {**_links(("Start", "Off")), "Off": {"main": [to("Kept"), to("Delete")]}}
    _steps, notes, definition = came([START, odd, _node("Kept", "noOp"), _node("Delete", "noOp")], links)
    _outcome, gave = ran(definition)
    assert "Kept" in gave and "Delete" not in gave and "Delete" in notes["Off"]


# --- C4: a question is no mail --------------------------------------------------------------------------------------------

def test_a_mail_that_waits_for_an_answer_is_left_to_the_person():
    for kind, given in (("emailSend", {"operation": "sendAndWait", "toEmail": "a@example.com", "subject": "Delete them?", "message": "x"}),
                        ("telegram", {"operation": "sendAndWait", "chatId": "1", "message": "x"}), ("discord", {"operation": "sendAndWait", "message": "x"})):
        made, notes, _said = one(kind, given, 2.1)
        assert made[0] == "code" and "sendAndWait" in notes, kind
    assert one("emailSend", {"operation": "send", "toEmail": "a@example.com"}, 2.1)[0][0] == "sendEmail"


# --- I2: loops ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("count", [2, 3])
def test_loops_that_share_a_step_keep_one_connection_to_it(count):
    names = "ABC"[:count]
    found, links = [START, _node("Log", "noOp")], {"Start": {"main": [to(*(f"Loop {name}" for name in names))]}}
    for name in names:
        found += [_node(f"Loop {name}", "splitInBatches", {}, 3), _node(f"Do {name}", "noOp")]
        links |= {f"Loop {name}": {"main": [[], to(f"Do {name}")]}, f"Do {name}": {"main": [to(f"Loop {name}", "Log")]}}
    steps, notes, definition = came(found, links)
    into = [edge for edge in definition["edges"] if edge["to"] == steps["Log"]["id"]]
    assert len(into) == 1 and sum("“Log”" in note for note in notes.values()) == count - 1


def test_a_loop_nothing_leads_back_to_runs_its_first_batch_alone():
    """There it stops after it; here a Delete ran for every row."""
    found = [START, rows("Rows", *({"id": number} for number in range(5))), _node("Each", "splitInBatches", {"batchSize": 2}, 3), _node("Delete", "noOp"), _node("Done", "noOp")]
    links = {**_links(("Start", "Rows"), ("Rows", "Each")), "Each": {"main": [to("Done"), to("Delete")]}}
    steps, notes, definition = came(found, links)
    _outcome, gave = ran(definition)
    assert gave["Delete"]["main"] == [{"id": 0}, {"id": 1}] and "Done" not in gave and steps["Each"]["type"] == "limit" and "“Done”" in notes["Each"]


def test_a_loop_that_may_be_left_says_that_its_other_batches_go_on():
    found = [START, rows("Rows", {"id": 1}, {"id": 2}), _node("Each", "splitInBatches", {}, 3), _node("Is one", "if", YES, 2), _node("Out", "noOp"), _node("Next", "noOp")]
    links = {**_links(("Start", "Rows"), ("Rows", "Each"), ("Next", "Each")), "Each": {"main": [[], to("Is one")]}, "Is one": {"main": [to("Next"), to("Out")]}}
    assert "next batch" in came(found, links)[1]["Each"] and "“Is one”" in came(found, links)[1]["Each"]
    links["Out"] = {"main": [to("Each")]}
    assert "Each" not in came(found, links)[1]


# --- I3, I9: two inputs put together ---------------------------------------------------------------------------------------

ORDER, PAID = "<order><id>7</id></order>", "<paid><by>Ada</by></paid>"


def two_sides(left, right, merge, say, *more):
    found = [START, *left, *right, merge, say, *more]
    a, b = left[-1]["name"], right[-1]["name"]
    links = {"Start": {"main": [to(left[0]["name"], right[0]["name"])]}, a: {"main": [to(merge["name"])]}, b: {"main": [to(merge["name"], index=1)]}, merge["name"]: {"main": [to(say["name"])]}}
    return came(found, {**links, **{one["name"]: {"main": [to(other["name"])]} for side in (left, right) for one, other in zip(side, side[1:])}})


BY_POSITION = {"mode": "combine", "combineBy": "combineByPosition", "options": {}}


def test_two_documents_put_together_keep_both():
    left, right = ([rows(f"Text {name}", {"data": text}), _node(f"Read {name}", "xml", {"options": {}})] for name, text in (("a", ORDER), ("b", PAID)))
    _steps, _notes, definition = two_sides(left, right, _node("Both", "merge", BY_POSITION, 3), shown("Say", "={{ $json.order.id }} {{ $('Read a').item.json.order.id }} {{ $('Read b').item.json.paid.by }}"))
    outcome, gave = ran(definition)
    assert outcome.status == "success" and gave["Say"]["main"] == [{"text": "7 7 Ada"}], (outcome.error_message, outcome.error_values)


def test_objects_of_two_items_are_put_together():
    left, right = [rows("A", {"customer": {"name": "Ada", "tags": {"a": 1}}, "n": 1})], [rows("B", {"customer": {"mail": "a@example.com", "tags": {"b": 2}}, "n": 2})]
    _steps, _notes, definition = two_sides(left, right, _node("Both", "merge", BY_POSITION, 3), _node("Say", "noOp"))
    assert ran(definition)[1]["Say"]["main"] == [{"customer": {"name": "Ada", "mail": "a@example.com", "tags": {"a": 1, "b": 2}}, "n": 2}]


BY_ID = {"mode": "combine", "combineBy": "combineByFields", "mergeByFields": {"values": [{"field1": "id", "field2": "id"}]}}
A, B = [{"id": 1, "a": "x"}, {"id": 2, "a": "y"}], [{"id": 1, "b": 1}, {"id": 1, "b": 2}, {"id": 3, "b": 3}]


@pytest.mark.parametrize(("given", "version", "gives"), [
    ({**BY_ID, "options": {}}, 3, [(1, "x", 1), (1, "x", 2)]), ({**BY_ID, "options": {"multipleMatches": "first"}}, 3, [(1, "x", 1)]),
    ({**BY_ID, "joinMode": "enrichInput1", "options": {}}, 3, [(1, "x", 1), (1, "x", 2), (2, "y", None)]), ({**BY_ID, "joinMode": "keepEverything", "options": {}}, 3, [(1, "x", 1), (1, "x", 2), (2, "y", None), (3, None, 3)]),
    ({**BY_ID, "joinMode": "enrichInput2", "options": {}}, 3, [(1, "x", 1), (1, "x", 2), (3, None, 3)]), ({"mode": "mergeByKey", "propertyName1": "id", "propertyName2": "id"}, 1, [(1, "x", 1), (2, "y", None)]),
    ({"mode": "combine", "combineBy": "combineByPosition", "options": {"includeUnpaired": True}}, 3, [(1, "x", 1), (1, "y", 2), (3, None, 3)]), ({"mode": "mergeByIndex"}, 1, [(1, "x", 1), (1, "y", 2)]),
    ({"mode": "mergeByIndex", "join": "outer"}, 1, [(1, "x", 1), (1, "y", 2), (3, None, 3)])])
def test_every_way_to_put_two_inputs_together(given, version, gives):
    _steps, _notes, definition = two_sides([rows("A", *A)], [rows("B", *B)], _node("Both", "merge", given, version), _node("Say", "noOp"))
    outcome, gave = ran(definition)
    assert outcome.status == "success" and [(row.get("id"), row.get("a"), row.get("b")) for row in gave["Say"]["main"]] == gives


@pytest.mark.parametrize(("given", "version"), [
    ({**BY_ID, "joinMode": "keepNonMatches"}, 3), ({**BY_ID, "outputDataFrom": "input1"}, 3), ({"mode": "combine", "combineBy": "combineAll"}, 3), ({"mode": "chooseBranch"}, 3), ({"mode": "multiplex"}, 1),
    ({"mode": "removeKeyMatches", "propertyName1": "id", "propertyName2": "id"}, 1), ({**BY_ID, "advanced": True, "mergeByFields": {"values": [{"field1": "id", "field2": "other"}]}}, 3)])
def test_ways_no_step_here_has_are_left_to_the_person(given, version):
    steps, _notes, _definition = two_sides([rows("A", *A)], [rows("B", *B)], _node("Both", "merge", given, version), _node("Say", "noOp"))
    assert steps["Both"]["type"] == "code"


def test_settings_of_a_merge_nothing_here_has_are_said():
    given = {**BY_ID, "options": {"clashHandling": {"values": {"resolveClash": "preferInput1"}}}}
    assert "clashHandling" in two_sides([rows("A", *A)], [rows("B", *B)], _node("Both", "merge", given, 3), _node("Say", "noOp"))[1]["Both"]


# --- I4: a note says what matters ------------------------------------------------------------------------------------------

def test_a_long_placeholder_still_says_what_was_said_of_it():
    long = _node("Odd", "someoneElses", {"text": "x" * 5000}, alwaysOutputData=True, credentials={"someApi": {"id": "1", "name": "Mine of a test"}})
    links = {**_links(("Start", "Each"), ("Odd", "Each")), "Each": {"main": [to("Odd"), to("Odd")]}}
    _steps, notes, _definition = came([START, _node("Each", "splitInBatches", {}, 3), long], links)
    assert all(word in notes["Odd"] for word in ("Mine of a test", "alwaysOutputData", "someoneElses", "xxx")) and len(notes["Odd"]) <= 1000


def test_warnings_go_before_the_notes_people_wrote():
    found = [START, *(_node(f"N{number}", "noOp", notes=f"mine {number}") for number in range(230)), *(_node(f"Odd {number}", "someoneElses", {"a": 1}) for number in range(150))]
    _steps, _notes, definition = came(found, {})
    texts = [note["text"] for note in definition["notes"]]
    assert len(texts) == 200 and sum("someoneElses" in text for text in texts) == 150 and sum(text.startswith("mine") for text in texts) == 49
    assert "181" in texts[-1] and "step" not in definition["notes"][-1]  # how many are not here
    found = [START, *(_node(f"Odd {number}", "someoneElses", {"a": 1}) for number in range(250))]
    _steps, _notes, definition = came(found, {})
    assert "51" in definition["notes"][-1]["text"] and "Odd 249" in definition["notes"][-1]["text"]


# --- I5, I6: conditions ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("given", "yes", "no"), [
    ({"number": [{"value1": "={{ $json.n }}", "value2": 5}]}, {"n": 4}, {"n": 6}), ({"number": [{"value1": "={{ $json.n }}", "operation": "equal"}]}, {"n": 0}, {"n": 1}),
    ({"number": [{"value1": "={{ $json.n }}", "operation": "larger"}]}, {"n": 1}, {"n": 0}), ({"boolean": [{"value1": "={{ $json.b }}"}]}, {"b": False}, {"b": True}),
    ({"boolean": [{"value1": "={{ $json.b }}", "value2": True}]}, {"b": True}, {"b": False}), ({"string": [{"value1": "={{ $json.s }}", "value2": "a"}]}, {"s": "a"}, {"s": "b"}),
    ({"string": [{"value1": "={{ $json.s }}", "operation": "regex", "value2": "/^FOO/i"}]}, {"s": "foo bar"}, {"s": "a foo"}), ({"string": [{"value1": "={{ $json.s }}", "operation": "notRegex", "value2": "/a.b/s"}]}, {"s": "ab"}, {"s": "a\nb"}),
    ({"string": [{"value1": "={{ $json.s }}", "operation": "regex", "value2": "a/b"}]}, {"s": "a/b"}, {"s": "ab"})])
def test_a_condition_of_the_first_version_holds_as_there(given, yes, no):
    for kind in ("if", "filter"):
        _steps, _notes, definition = came([START, _node("If", kind, {"conditions": given}), _node("Then", "noOp")], _links(("Start", "If"), ("If", "Then")))
        assert ran(definition, [yes])[1].get("Then", {}).get("main") == [yes], kind
        assert not ran(definition, [no])[1].get("Then", {}).get("main"), kind


def test_a_date_without_an_operation_is_after():
    made, notes, _said = one("if", {"conditions": {"dateTime": [{"value1": "={{ $json.d }}", "value2": "2026-01-01"}]}})
    assert made[1]["conditions"][0]["operator"] == "greater" and "after" in notes


@pytest.mark.parametrize(("operation", "value", "yes", "no"), [("equals", "", {"s": ""}, {"s": "a"}), ("notEquals", "", {"s": "a"}, {"s": ""}), ("regex", "/^a/i", {"s": "Ab"}, {"s": "b"})])
def test_a_rule_of_a_switch_with_an_empty_text_or_a_pattern(operation, value, yes, no):
    rule = {"conditions": {"conditions": [{"leftValue": "={{ $json.s }}", "rightValue": value, "operator": {"type": "string", "operation": operation}}]}}
    for kind, given, version in (("switch", {"rules": {"values": [rule]}, "options": {}}, 3), ("if", rule, 2)):
        _steps, _notes, definition = came([START, _node("If", kind, given, version), _node("Then", "noOp")], _links(("Start", "If"), ("If", "Then")))
        assert ran(definition, [yes])[1].get("Then", {}).get("main") == [yes], kind
        assert not ran(definition, [no])[1].get("Then", {}).get("main"), kind


def test_a_filter_of_the_first_version_with_any():
    """M13."""
    given = {"conditions": {"number": [{"value1": "={{ $json.n }}", "operation": "equal", "value2": 1}, {"value1": "={{ $json.n }}", "operation": "equal", "value2": 2}]}, "combineConditions": "OR"}
    made, notes, _said = one("filter", given)
    assert made[1]["combine"] == "any" and "combineConditions" not in notes


def test_every_way_back_into_a_loop_is_looked_at():
    """Two ways beside each other: one that may lose a batch is no way out of the loop while the other always comes back."""
    found = [START, _node("Each", "splitInBatches", {}, 3), _node("Is one", "if", YES, 2), _node("Always", "noOp"), _node("Only", "filter", YES, 2), _node("Join", "merge", {}, 3)]
    links = {**_links(("Start", "Each")), "Each": {"main": [[], to("Is one", "Always")]}, "Is one": {"main": [to("Each")]}, "Always": {"main": [to("Each")]}}
    assert "Each" not in came(found, links)[1]
    links["Always"] = {"main": [to("Only")]}
    links["Only"] = {"main": [to("Each")]}
    assert "Each" not in came(found, links)[1]  # neither is on every way
    links["Each"] = {"main": [[], to("Always")]}
    assert "“Only”" in came(found, links)[1]["Each"]


def test_five_hundred_steps_in_loops_one_in_another_take_no_time():
    count = 160
    found, links = [START], {"Start": {"main": [to("L0")]}}
    for number in range(count):
        found += [_node(f"L{number}", "splitInBatches", {}, 3), _node(f"I{number}", "if", YES, 2), _node(f"B{number}", "noOp")]
        inner = to(f"L{number + 1}") if number + 1 < count else to(f"B{number}")
        links |= {f"L{number}": {"main": [to(f"B{number - 1}") if number else [], to(f"I{number}")]}, f"I{number}": {"main": [inner, to(f"B{number}")]}, f"B{number}": {"main": [to(f"L{number}")]}}
    began = time.monotonic()
    came(found, links)
    assert time.monotonic() - began < 4 * slower()


# --- I11: a call goes out whole or not at all ------------------------------------------------------------------------------

@pytest.mark.parametrize(("given", "version", "made"), [
    ({"requestMethod": "DELETE", "queryParametersUi": {"parameter": [{"name": "status", "value": "old"}]}}, 2, {"method": "DELETE", "query": [{"name": "status", "value": "old"}]}),
    ({"jsonParameters": True, "queryParametersJson": '={"status": "{{ $json.s }}", "n": 5, "on": true}', "headerParametersJson": '{"X-A": "b"}'}, 1,
     {"query": [{"name": "status", "value": "{{ json.s|text }}"}, {"name": "n", "value": "5"}, {"name": "on", "value": "true"}], "headers": [{"name": "X-A", "value": "b"}]}),
    ({"requestMethod": "POST", "jsonParameters": True, "bodyParametersJson": '={"a": {{ $json.a }}}', "options": {"ignoreResponseCode": True}, "allowUnauthorizedCerts": True}, 1,
     {"method": "POST", "body": {"a": "{{ json.a|fromjson }}"}, "fail_on_status": False, "ignore_certificate": True}),
    ({"requestMethod": "POST", "bodyParametersUi": {"parameter": [{"name": "a", "value": "1"}]}, "options": {"bodyContentType": "form-urlencoded", "timeout": 5000}}, 2,
     {"method": "POST", "send_as": "form", "body": {"a": "1"}, "timeout_seconds": 5}),
    ({"requestMethod": "POST", "sendBinaryData": True, "binaryPropertyName": "scan"}, 2, {"method": "POST", "send_file": "scan"}),
    ({"sendQuery": True, "specifyQuery": "json", "jsonQuery": '={"status": "{{ $json.s }}"}', "sendHeaders": True, "specifyHeaders": "json", "jsonHeaders": '{"X-A": "b"}'}, 4.2,
     {"query": [{"name": "status", "value": "{{ json.s|text }}"}], "headers": [{"name": "X-A", "value": "b"}]}),
    ({"method": "POST", "sendBody": True, "contentType": "form-urlencoded", "specifyBody": "string", "body": "=a=x%20y&b={{ $json.a + '&' }}&c"}, 4.2, {"method": "POST", "send_as": "form", "body": {"a": "x y", "b": "{{ json.a }}&", "c": ""}}),
    ({"method": "POST", "sendBody": True, "contentType": "multipart-form-data", "bodyParameters": {"parameters": [{"parameterType": "formBinaryData", "name": "document", "inputDataFieldName": "data"}]}}, 4.2,
     {"method": "POST", "send_as": "form", "send_file": "data", "file_part": "document", "body": {}})])
def test_a_call_takes_its_query_its_headers_and_its_body_along(given, version, made):
    (kind, params), notes, _said = one("httpRequest", {"url": "https://a.example.com/", "options": {}, **given}, version)
    assert kind == "httpRequest" and {name: value for name, value in params.items() if name not in ("url", "give") and (name, value) != ("method", "GET")} == made and "counterpart" not in notes


@pytest.mark.parametrize(("given", "version", "what"), [
    ({"sendQuery": True, "specifyQuery": "json", "jsonQuery": "={{ $json.query }}"}, 4.2, "query"), ({"sendHeaders": True, "specifyHeaders": "json", "jsonHeaders": "={{ $json.all }}"}, 4.2, "headers"),
    ({"jsonParameters": True, "queryParametersJson": '{"a": [1, 2]}'}, 1, "query"), ({"method": "POST", "sendBody": True, "contentType": "raw", "rawContentType": "application/xml", "body": "<a/>"}, 4.2, "body"),
    ({"requestMethod": "POST", "jsonParameters": True, "bodyParametersJson": "<a/>", "options": {"bodyContentType": "raw", "bodyContentCustomMimeType": "text/xml"}}, 1, "body"),
    ({"method": "POST", "sendBody": True, "contentType": "form-urlencoded", "specifyBody": "string", "body": "={{ $json.form }}"}, 4.2, "body"),
    ({"method": "POST", "sendBody": True, "bodyParameters": {"parameters": [{"name": "={{ $json.key }}", "value": "1"}]}}, 4.2, "body"),
    ({"method": "POST", "sendBody": True, "contentType": "multipart-form-data", "bodyParameters": {"parameters": [{"parameterType": "formBinaryData", "name": "a"}, {"parameterType": "formBinaryData", "name": "b"}]}}, 4.2, "body")])
def test_a_call_that_would_go_without_a_part_stops_the_run(given, version, what):
    """DELETE /orders?status=old went out as DELETE /orders."""
    made, notes, _said = one("httpRequest", {"url": "https://a.example.com/", "options": {}, **given}, version)
    assert made[0] == "code" and f"without its {what}" in notes and "httpRequest" in notes


# --- I12: Set -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("given", "version", "gives"), [
    ({"fields": {"values": [{"name": "a", "stringValue": "={{ $json.s }}"}, {"name": "n", "type": "numberValue", "numberValue": "5"}, {"name": "b", "type": "booleanValue", "booleanValue": "true"},
                            {"name": "l", "type": "arrayValue", "arrayValue": "[1, 2]"}, {"name": "o", "type": "objectValue", "objectValue": '={"a": {{ $json.n }}, "t": "x {{ $json.s }}"}'}]}, "include": "none", "options": {}}, 3.2,
     {"a": "S", "n": 5, "b": True, "l": [1, 2], "o": {"a": 7, "t": "x S"}}),
    ({"fields": {"values": [{"name": "a", "stringValue": "x"}]}, "options": {}}, 3, {"s": "S", "n": 7, "k": 1, "a": "x"}),
    ({"assignments": {"assignments": [{"name": "o", "type": "object", "value": '{"a": [1, null, true, "}}"]}'}, {"name": "l", "type": "array", "value": "={{ [$json.n] }}"}, {"name": "n", "type": "number", "value": "12.5"},
                                      {"name": "b", "type": "boolean", "value": "false"}, {"name": "s", "type": "string", "value": "5"}]}}, 3.4, {"o": {"a": [1, None, True, "}}"]}, "l": [7], "n": 12.5, "b": False, "s": "5"}),
    ({"assignments": {"assignments": [{"name": "a", "type": "string", "value": "x"}]}, "includeOtherFields": True, "include": "selected", "includeFields": "s, k"}, 3.4, {"s": "S", "k": 1, "a": "x"}),
    ({"values": {"string": [{"name": "s"}], "number": [{"name": "n"}], "boolean": [{"name": "b"}, {"name": "c", "value": True}]}, "keepOnlySet": True}, 2, {"s": "", "n": 0, "b": False, "c": True})])
def test_every_version_of_set(given, version, gives):
    _steps, _notes, definition = came([START, _node("Set", "set", given, version), _node("Say", "noOp")], _links(("Start", "Set"), ("Set", "Say")))
    outcome, gave = ran(definition, [{"s": "S", "n": 7, "k": 1}])
    assert outcome.status == "success" and gave["Say"]["main"] == [gives], (outcome.error_message, outcome.error_values)


def test_a_set_that_leaves_fields_out_or_is_written_as_json():
    given = {"assignments": {"assignments": [{"name": "a", "type": "string", "value": "x"}]}, "includeOtherFields": True, "include": "except", "excludeFields": "s"}
    assert one("set", given, 3.4)[0][0] == "code"
    _steps, _notes, definition = came([START, _node("Set", "set", {"mode": "raw", "jsonOutput": '={"a": "{{ $json.s }}", "b": [1, {"c": {{ $json.n }}}]}', "options": {}}, 3.4), _node("Say", "noOp")],
                                      _links(("Start", "Set"), ("Set", "Say")))
    assert ran(definition, [{"s": "S", "n": 7}])[1]["Say"]["main"] == [{"a": "S", "b": [1, {"c": 7}]}]
    assert one("set", {"mode": "raw", "jsonOutput": "={{ $json.all }}", "options": {}}, 3.4)[0][0] == "code"


# --- I13, M10, M12: data that stand elsewhere ---------------------------------------------------------------------------------

ATOM = ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:c="http://example.com/content"><title>News</title><entry c:kind="x"><c:encoded>Hi</c:encoded></entry></feed>')
SOAP = '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><a:id xmlns:a="http://example.com/a">7</a:id></soap:Body></soap:Envelope>'


@pytest.mark.parametrize(("text", "read", "says"), [
    (ATOM, "={{ $json.feed.title }} {{ $json.feed.entry['c:encoded'] }}", "News Hi"), (SOAP, "={{ $json['soap:Envelope']['soap:Body']['a:id']['#text'] }}", "7")])
def test_xml_with_namespaces_is_read_by_the_names_written(text, read, says):
    found = [START, _node("Read", "xml", {"options": {}}), shown("Say", read)]
    _steps, _notes, definition = came(found, _links(("Start", "Read"), ("Read", "Say")))
    assert ran(definition, [{"data": text}])[1]["Say"]["main"] == [{"text": says}]


def test_json_of_a_file_stands_in_its_field():
    for text, read, says in (('{"a": {"b": 1}}', "={{ $json.data.a.b }}", "1"), ("[1, 2, 3]", "={{ $json.data.length }}", "3")):
        write = _node("Write as", "convertToFile", {"operation": "toText", "sourceProperty": "t", "options": {}}, 1.1)
        found = [START, write, _node("Read", "extractFromFile", {"operation": "fromJson", "options": {}}, 1), shown("Say", read)]
        _steps, _notes, definition = came(found, _links(("Start", "Write as"), ("Write as", "Read"), ("Read", "Say")))
        outcome, gave = ran(definition, [{"t": text}])
        assert outcome.status == "success" and gave["Say"]["main"] == [{"text": says}], (outcome.error_message, outcome.error_values)


def test_a_list_split_from_deeper_in_the_item():
    for read in ('={{ $json["body.ids"] }}', "={{ $json.ids }}"):
        found = [START, _node("Out", "splitOut", {"fieldToSplitOut": "body.ids", "options": {}}), shown("Say", read)]
        _steps, _notes, definition = came(found, _links(("Start", "Out"), ("Out", "Say")))
        assert ran(definition, [{"body": {"ids": [1, 2]}}])[1]["Say"]["main"] == [{"text": "1"}, {"text": "2"}], read
    found[1] = _node("Out", "splitOut", {"fieldToSplitOut": "body.ids", "options": {"destinationFieldName": "id"}})
    found[2] = shown("Say", "={{ $json.id }}")
    _steps, notes, definition = came(found, _links(("Start", "Out"), ("Out", "Say")))
    assert ran(definition, [{"body": {"ids": [1, 2]}}])[1]["Say"]["main"] == [{"text": "1"}, {"text": "2"}] and "Out" not in notes


@pytest.mark.parametrize(("node", "read", "named"), [
    (_node("It", "mySql", {"operation": "executeQuery", "query": "INSERT INTO a VALUES (1)"}, 2.4), "={{ $json.insertId }}", "insertId"), (_node("It", "telegram", {"chatId": "1", "text": "x"}, 1.2), "={{ $json.result.date }}", "result"),
    (_node("It", "telegram", {"chatId": "1", "text": "x"}, 1.2), "={{ $json.ok }}", "ok"), (_node("It", "emailSend", {"toEmail": "a@example.com"}, 2.1), "={{ $json.response }}", "response"),
    (_node("It", "formTrigger", {"formTitle": "A", "formFields": {"values": [{"fieldLabel": "a"}, {"fieldType": "hiddenField", "fieldName": "source", "fieldValue": "web"}]}}, 2.2), "={{ $json.source }}", "source")])
def test_what_nothing_here_gives_is_said(node, read, named):
    _steps, notes, _definition = came([node, shown("Say", read)], _links(("It", "Say")))
    assert named in notes["Say"] and "nothing here gives" in notes["Say"]


def test_what_a_file_does_not_say_here_is_left_and_said():
    _steps, notes, _definition = came([START, shown("Say", "={{ $binary.data.fileExtension }}"), shown("Fine", "={{ $binary.data.fileName }}")], _links(("Start", "Say"), ("Start", "Fine")))
    assert "JavaScript" in notes["Say"] and "Fine" not in notes


def test_an_object_put_together_from_two_places_is_said():
    add = _node("Add", "set", {"assignments": {"assignments": [{"name": "message.note", "value": "x", "type": "string"}]}, "includeOtherFields": True}, 3.4)
    chat = _node("Chat", "telegramTrigger", {"updates": ["message"]}, 1.2)
    steps, notes, _definition = came([chat, add, shown("Whole", "={{ $json.message }}"), shown("Part", "={{ $json.message.text }} {{ $json.message.note }}"), shown("All", "={{ $json }}")],
                                     _links(("Chat", "Add"), ("Add", "Whole"), ("Add", "Part"), ("Add", "All")))
    assert "message" in notes["Whole"] and "$json" in notes["All"] and "Part" not in notes
    assert steps["Part"]["params"]["fields"][0]["value"] == "{{ json.telegram.message.text }} {{ json.message.note }}"


# --- I14: the whole item ------------------------------------------------------------------------------------------------------

def test_whoever_takes_the_whole_item_is_told_what_is_not_the_same():
    form = _node("Form", "formTrigger", {"formTitle": "A", "formFields": {"values": [{"fieldLabel": "City name"}]}}, 2.2)
    table = _node("Table", "convertToFile", {"options": {}}, 1.1)
    assert "city_name" in came([form, table], _links(("Form", "Table")))[1]["Table"]
    for node in (_node("It", "dateTime", {"operation": "getCurrentDate", "options": {}}, 2), _node("It", "ssh", {"command": "ls"}), _node("It", "telegram", {"chatId": "1", "text": "x"}, 1.2),
                 _node("It", "emailSend", {"toEmail": "a@example.com"}, 2.1), _node("It", "html", {"operation": "extractHtmlContent", "extractionValues": {"values": [{"key": "a", "cssSelector": "a"}]}}, 1.2)):
        links = _links(("Hook", "It"), ("It", "Answer"))
        found = [_node("Hook", "webhook", {"path": "a", "responseMode": "responseNode"}, 2), node, _node("Answer", "respondToWebhook", {"options": {}}, 1.1)]
        assert "also what came" in came(found, links)[1]["Answer"], node["type"]
    kept = _node("It", "dateTime", {"operation": "getCurrentDate", "options": {"includeInputFields": True}}, 2)
    assert "also what came" not in came([found[0], kept, found[2]], links)[1]["Answer"]


# --- I15–I18: settings --------------------------------------------------------------------------------------------------------

def test_a_command_that_fails_goes_on_and_a_chat_s_older_markdown():
    assert one("ssh", {"command": "systemctl status x"})[0][1]["fail_on_error"] is False
    for mode, made in (("Markdown", "markdown_old"), ("MarkdownV2", "markdown"), ("HTML", "html")):
        assert one("telegram", {"chatId": "1", "text": "x", "additionalFields": {"parse_mode": mode}}, 1.2)[0][1]["format"] == made


def test_what_was_limited_to_addresses_comes_closed():
    made, notes, _said = one("webhook", {"path": "a", "options": {"ipWhitelist": "10.0.0.1"}}, 2)
    assert made[1]["auth"] == "token" and "ipWhitelist" in notes
    made, notes, _said = one("formTrigger", {"formTitle": "A", "options": {"ipWhitelist": "10.0.0.1"}}, 2.2)
    assert made[1]["auth"] == "users" and "ipWhitelist" in notes


def test_the_settings_of_the_whole_workflow_are_said():
    _steps, _notes, definition = came([START], {}, settings={"errorWorkflow": "abc123", "executionTimeout": 60, "executionOrder": "v1", "timezone": "Europe/Prague"})
    [free] = [note for note in definition["notes"] if "step" not in note]
    assert "errorWorkflow" in free["text"] and "executionTimeout: 60" in free["text"] and "abc123" not in free["text"] and "executionOrder" not in free["text"]
    assert not came([START], {}, settings={"executionOrder": "v1"})[2]["notes"]


@pytest.mark.parametrize(("kind", "given", "version", "said"), [
    ("convertToFile", {"options": {"headerRow": False}}, 1.1, "headerRow: false"), ("set", {"assignments": {"assignments": [{"name": "a.b", "value": "x", "type": "string"}]}, "options": {"dotNotation": False}}, 3.4, "dotNotation: false"),
    ("respondToWebhook", {"options": {"responseKey": "data"}}, 1.1, "responseKey"), ("graphql", {"endpoint": "https://a.example.com/", "query": "{ a }", "requestMethod": "GET"}, 1, "requestMethod: GET"),
    ("formTrigger", {"formTitle": "A", "formFields": {"values": [{"fieldLabel": "a", "fieldType": "file", "multipleFiles": True}]}}, 2.2, "multipleFiles"),
    ("scheduleTrigger", {"rule": {"interval": [{"field": "cronExpression", "expression": "*/10 * * * * *"}]}}, 1.2, "*/10 * * * * *")])
def test_settings_that_were_never_said(kind, given, version, said):
    _made, notes, _said = one(kind, given, version)
    assert said in notes


def test_the_first_row_of_a_table_without_a_header():
    made, notes, _said = one("extractFromFile", {"operation": "csv", "options": {"headerRow": False}}, 1)
    assert made[1]["header"] is False and "headerRow" not in notes
    assert one("extractFromFile", {"operation": "csv", "options": {"headerRow": False}}, 1, reads="={{ $json['0'] }} {{ $json[1] }}")[2] == "{{ json.column1 }} {{ json.column2 }}"
    made, notes, _said = one("scheduleTrigger", {"rule": {"interval": [{"field": "cronExpression", "expression": "0 30 9 * * *"}]}}, 1.2)
    assert made[1]["cron"] == "30 9 * * *" and "30 9" not in notes


# --- M8, M9 ---------------------------------------------------------------------------------------------------------------------

def test_a_workflow_s_name_on_more_lines():
    from flowyard import workflow_files
    from tests.test_foreign_import import _file

    for name, made in (("Two\nlines\tand\x00 more", "Two lines and more"), ("\n\t", "Imported workflow")):
        assert workflow_files.read_file({**_file([START], {}), "name": name})[0] == made


def test_a_placeholder_says_which_output_led_where():
    odd = _node("Which", "someoneElsesSwitch", {"a": 1})
    links = {"Start": {"main": [to("Which")]}, "Other": {"main": [to("Which", index=1)]}, "Which": {"main": [to("A"), [], to("B", "C")]}}
    _steps, notes, _definition = came([START, _node("Other", "noOp"), odd, *(_node(name, "noOp") for name in "ABC")], links)
    assert "1 → “A”; 3 → “B”, “C”" in notes["Which"] and "“Other” → 2" in notes["Which"]
    assert "→" not in came([START, _node("One way", "someoneElses", {}), _node("A", "noOp")], _links(("Start", "One way"), ("One way", "A")))[1]["One way"]


def test_a_loop_whose_only_way_back_is_behind_a_loop_that_never_ends_there():
    """Inner gives its first batch alone, so nothing behind its Done ever runs, and nothing comes back to Outer either."""
    found = [START, rows("Rows", {"id": 1}, {"id": 2}), _node("Outer", "splitInBatches", {}, 3), _node("Inner", "splitInBatches", {}, 3), _node("In it", "noOp"), _node("Behind", "noOp")]
    links = {**_links(("Start", "Rows"), ("Rows", "Outer"), ("Behind", "Outer")), "Outer": {"main": [[], to("Inner")]}, "Inner": {"main": [to("Behind"), to("In it")]}}
    steps, _notes, definition = came(found, links)
    assert [steps[name]["type"] for name in ("Outer", "Inner")] == ["limit", "limit"]
    _outcome, gave = ran(definition)
    assert gave["In it"]["main"] == [{"id": 1}] and "Behind" not in gave


# --- more ways into one input ---------------------------------------------------------------------------------------------------

def test_a_step_that_ran_for_each_of_its_connections_there_says_so():
    """There a node runs once for each connection that brings items to one input; here once for all of them."""
    whole = _node("All", "aggregate", {"aggregate": "aggregateAllItemData", "options": {}})
    found = [START, _node("Is one", "if", YES, 2), _node("A", "noOp"), _node("B", "noOp"), whole, shown("Each by itself", "={{ $json.id }}")]
    links = {**_links(("Start", "Is one")), "Is one": {"main": [to("A"), to("B")]}, "A": {"main": [to("All", "Each by itself")]}, "B": {"main": [to("All", "Each by itself")]}}
    notes = came(found, links)[1]
    assert "“A”, “B”" in notes["All"] and "Each by itself" not in notes
    links["B"] = {"main": [to("Each by itself")]}
    assert "All" not in came(found, links)[1]
    loop = [START, _node("Each", "splitInBatches", {}, 3), _node("A", "noOp")]
    assert "Each" not in came(loop, {**_links(("Start", "Each"), ("A", "Each")), "Each": {"main": [[], to("A")]}})[1]  # its way back is no other one


def test_a_node_that_ran_once_for_its_first_item_does_so_here():
    """"Execute once": one mail for all the rows, not one for each."""
    found = [START, rows("Rows", {"id": 1}, {"id": 2}), {**shown("Once", "={{ $json.id }}"), "executeOnce": True, "onError": "continueErrorOutput"}, shown("Say", "={{ $('Once').item.json.text }}"), _node("Failed", "noOp")]
    links = {**_links(("Start", "Rows"), ("Rows", "Once")), "Once": {"main": [to("Say"), to("Failed")]}}
    _steps, notes, definition = came(found, links)
    outcome, gave = ran(definition)
    assert outcome.status == "success" and gave["Say"]["main"] == [{"text": "1"}] and "executeOnce" not in str(notes)
    both = [START, rows("A", {"id": 1}), _node("Both", "merge", {}, 3, executeOnce=True)]
    assert "executeOnce" in came(both, {"Start": {"main": [to("A")]}, "A": {"main": [to("Both")]}})[1]["Both"]
    plain = _node("Plain", "noOp", alwaysOutputData=False, executeOnce=False)
    assert "Plain" not in came([START, plain], _links(("Start", "Plain")))[1]


def test_what_a_step_must_have_comes_as_it_is_there_by_itself():
    """An imported answer without a code asked for one, though 200 stood in the field; nothing could go to production."""
    from flowyard import definitions

    found = [_node("Hook", "webhook", {"path": "a", "responseMode": "responseNode"}, 2), _node("Answer", "respondToWebhook", {"respondWith": "noData", "options": {}}, 1.1)]
    steps, _notes, definition = came(found, _links(("Hook", "Answer")))
    assert steps["Answer"]["params"]["code"] == 200 and definitions.check(definition, full=True) == ([], [])


# --- what the simplifier saw (28. 12.) ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("node", [
    _node("It", "splitOut", {"fieldToSplitOut": "a.²", "options": {}}), _node("It", "summarize", {"fieldsToSummarize": {"values": [{"aggregation": "sum", "field": "²"}]}}, 1.1),
    shown("It", "={{ $json.a[" + "1" * 5000 + "] }}"), shown("It", "={{ $json.a[" + "1" * 200 + "] }}"), shown("It", "={{ " + " + ".join(["$json.a"] * 1000) + " }}"), shown("It", "={{ $json['²'] }}"),
    _node("It", "sort", {"sortFieldsUi": {"sortField": [{"fieldName": "a.٣"}]}})])
def test_no_odd_name_or_number_costs_the_whole_file(node):
    steps, _notes, _definition = came([START, node, shown("Say", "={{ $json.a }}")], _links(("Start", "It"), ("It", "Say")))
    assert steps["Say"]["type"] == "set"


def test_a_text_that_grows_too_long_leaves_its_node_to_the_person():
    """Behind a chat each json.message is json.telegram.message: a text just under the longest was too long, and the file refused."""
    chat = _node("Chat", "telegramTrigger", {"updates": ["message"]}, 1.2)
    long = shown("Long", "=" + "{{ $json.message }}" * 520)
    steps, notes, _definition = came([chat, long, shown("Say", "={{ $json.text }}")], _links(("Chat", "Long"), ("Long", "Say")))
    assert steps["Long"]["type"] == "code" and "does not fit" in notes["Long"] and steps["Say"]["type"] == "set"


@pytest.mark.parametrize(("pattern", "yes", "no"), [
    ("/api/users", "/api/users", "/api/orders"), ("/admin/login", "/admin/login", "ADMIN"), ("/^a/gu", "ab", "ba"), ("/a\\/b/i", "A/B", "ab"), (r"^\w+$", "Zofie", "Žofie"), (r"^\d+$", "12", "٣٤"), (r"\bfie", "žfie", "zfie"),
    (r"^[\w-]+$", "a-b", "ž-b"), (r"^\W$", "ž", "z"), (r"^[^\d]$", "٣", "3"), (r"a\sb", "a\u00a0b", "ab"), (r"\\w", "\\w", "a"), (r"^[^\W\d]+$", "ab", "Ž"), (r"^[\W_]+$", "ž_", "a"), ("^a$", "a", "a\n"),
    ("/^Total: \\d+$/m", "Hi\r\nTotal: 5\r\nBye", "Total: 5 EUR"), ("/^a.$/m", "ab\r\n", "a\r\n"), ("/a.b/s", "a\nb", "ab"), ("a.b", "a b", "a\nb"), ("{id}", "x{id}", "id"), ("a{e}", "a{e}", "ab"), ("^a{2,}$", "aaa", "a"), ("a{,2}b", "a{,2}b", "aab"),
    ("/^[^\\W\\d_]+$/i", "aB", "ž"), (r"/^[\D1]{2}$/i", "a٣", "a2"), (r"^[a\W-z]$", "-", "b"), (r"^[\W^]+$", "^!", "a"), (r"^[\w\W]$", "\n", "ab"), ("[]", None, "a"), ("a[^]b", "a\nb", "ab"), ("^[[a]$", "[", "b"), (r"(?<y>\d)-\k<y>", "1-1", "1-2"), (r"\e", "e", "a"), ("/a/y", "ab", "ba"), (r"/\p{Lu}/u", "Ž", "ž"), (r"/^\u{1F600}$/u", "😀", "u"), (r"\u0041", "A", "u")])
def test_a_pattern_is_the_one_there(pattern, yes, no):
    given = {"conditions": {"conditions": [{"leftValue": "={{ $json.s }}", "rightValue": pattern, "operator": {"type": "string", "operation": "regex"}}]}}
    _steps, _notes, definition = came([START, _node("If", "if", given, 2), _node("Then", "noOp")], _links(("Start", "If"), ("If", "Then")))
    if yes is not None:
        assert ran(definition, [{"s": yes}])[1].get("Then", {}).get("main") == [{"s": yes}]
    outcome, gave = ran(definition, [{"s": no}])
    assert outcome.status == "success" and not gave.get("Then", {}).get("main")


@pytest.mark.parametrize("pattern", ["[" * 999, "a[b", "[" * 500 + "\\", "(" * 900, "[^" * 400])
def test_a_pattern_that_is_none_stops_the_run_as_there(pattern):
    given = {"conditions": {"conditions": [{"leftValue": "={{ $json.s }}", "rightValue": pattern, "operator": {"type": "string", "operation": "regex"}}]}}
    _steps, _notes, definition = came([START, _node("If", "if", given, 2)], _links(("Start", "If")))
    assert ran(definition, [{"s": "a"}])[0].status == "error"
    began = time.monotonic()
    for _condition in range(300):  # a file may hold two thousand
        patterns.as_here(pattern, Said())
    assert time.monotonic() - began < 2 * slower()


def test_a_pattern_an_expression_gives_is_said():
    given = {"conditions": {"conditions": [{"leftValue": "={{ $json.s }}", "rightValue": right, "operator": {"type": "string", "operation": "regex"}} for right in ("={{ $json.pattern }}", "a+")]}}
    assert "as Python has it" in one("if", given, 2)[1]
    given["conditions"]["conditions"].pop(0)
    assert not one("if", given, 2)[1]


def test_all_the_items_of_a_step_with_another_name_here():
    found = [START, rows("Orders", {"id": 1}, {"id": 2}, {"id": 3}), {**_node("orders", "noOp"), "executeOnce": True}, shown("Say", "={{ $('orders').all().length }} {{ $('Orders').all().length }} {{ $('orders').all()[0].json.id }}")]
    steps, _notes, definition = came(found, _links(("Start", "Orders"), ("Orders", "orders"), ("orders", "Say")))
    outcome, gave = ran(definition)
    assert "orders 3" in steps and outcome.status == "success" and gave["Say"]["main"] == [{"text": "1 3 1"}]


def test_a_compare_that_told_a_number_from_a_text_says_so():
    given = {"mergeByFields": {"values": [{"field1": "id", "field2": "id"}]}, "options": {}}
    for more, said in (({}, True), ({"fuzzyCompare": False}, True), ({"fuzzyCompare": True}, False)):
        for kind, given_, version in (("compareDatasets", {**given, **more}, 2.3), ("merge", {**BY_ID, "options": more}, 3)):
            assert ("“5”" in one(kind, given_, version)[1]) is said, (kind, more)


def test_small_settings_of_a_call_and_a_message():
    assert one("httpRequest", {"url": "https://a.example.com/", "options": {"timeout": 1500}}, 4.2)[0][1]["timeout_seconds"] == 2
    made, _notes, _said = one("telegram", {"chatId": "1", "text": "*bold*", "additionalFields": {}}, 1.2)
    assert made[1]["format"] == "markdown_old"  # there a message is one where nothing says otherwise


def test_a_body_with_a_value_and_a_sentence(shop):  # noqa: F811
    """The most usual body went out as one text in quotes: a value alone stood beside a sentence with one in it."""
    body = '={\n  "id": {{ $json.id }},\n  "text": "Hello {{ $json.name }}, \\"you\\"!",\n  "quoted": "{{ $json.id }}",\n  "all": {{ JSON.stringify($json.tags) }},\n  "size": {{ $json.tags.length }}\n}'
    made, notes, _said = one("httpRequest", {"url": f"http://{shop}/one", "method": "POST", "sendBody": True, "specifyBody": "json", "jsonBody": body}, 4.2)
    from flowyard.engine.expressions import default_engine

    found = default_engine.evaluate(made[1]["body"], {"json": {"id": 5, "name": "Ada", "tags": ["a", "b"]}})
    assert found == {"id": 5, "text": 'Hello Ada, "you"!', "quoted": "5", "all": ["a", "b"], "size": 2} and "JavaScript" not in notes


@pytest.mark.parametrize(("body", "item", "sent"), [
    ("={{ $json.all }}", {"all": {"a": 1}}, {"a": 1}), ("={{ $json.all }}", {"all": '{"a": 1}'}, {"a": 1}), ("={{ JSON.stringify({ a: $json.n, b: [$json.n * 2] }) }}", {"n": 2}, {"a": 2, "b": [4]}),
    ('={{ \'{"a": "\' + $json.s + \'"}\' }}', {"s": "x"}, {"a": "x"}), ('=[{{ $json.list.join(",") }}]', {"list": [1, 2]}, [1, 2]), ('={"n": {{ $json.n }}}', {"n": "5"}, {"n": 5}), ('={"n": {{ ($json.n || 1) * 2 }}}', {"n": "4"}, {"n": 8}),
    ('={"a": {{ $json.gone }}}', {}, {"a": None}), ('={"paid": "{{ $json.paid }}", "s": "Paid: {{ $json.paid }}"}', {"paid": True}, {"paid": "true", "s": "Paid: true"}), ('={"{{ $json.k }}": 1}', {"k": "x"}, None)])
def test_a_body_is_read_as_the_json_it_is_there(body, item, sent):
    from flowyard.engine.expressions import default_engine

    made, _notes, _said = one("httpRequest", {"url": "https://a.example.com/", "method": "POST", "sendBody": True, "specifyBody": "json", "jsonBody": body}, 4.2)
    if sent is None:
        assert made[0] == "code"
    else:
        assert default_engine.evaluate(made[1]["body"], {"json": item}) == sent


@pytest.mark.parametrize(("kind", "value", "item", "gives"), [
    ("string", "={{ $json.a }}", {"a": 1}, "1"), ("string", "={{ $json.a }}", {"a": None}, None), ("string", "=no {{ $json.a }}", {"a": 1}, "no 1"), ("number", "={{ $json.a }}", {"a": "5"}, 5), ("number", "={{ $json.a }}", {"a": "2.50"}, 2.5),
    ("number", "={{ $json.a }}", {"a": None}, None), ("boolean", "={{ $json.a }}", {"a": "true"}, True), ("boolean", "={{ $json.a }}", {"a": "false"}, False), ("boolean", "={{ $json.a }}", {"a": True}, True), ("boolean", "={{ $json.a > 1 }}", {"a": 2}, True),
    ("array", "={{ $json.a }}", {"a": "[1, 2]"}, [1, 2]), ("array", "={{ $json.a }}", {"a": [1]}, [1]), ("object", "={{ $json.a }}", {"a": '{"b": 1}'}, {"b": 1}), ("object", '={"b": {{ $json.a }}}', {"a": 1}, {"b": 1})])
def test_a_field_is_of_the_kind_it_is_there(kind, value, item, gives):
    for given, version in (({"assignments": {"assignments": [{"name": "x", "value": value, "type": kind}]}}, 3.4), ({"fields": {"values": [{"name": "x", "type": f"{kind}Value", f"{kind}Value": value}]}, "include": "none"}, 3.1)):
        _steps, _notes, definition = came([START, _node("Set", "set", given, version)], _links(("Start", "Set")))
        outcome, gave = ran(definition, [item])
        assert outcome.status == "success" and gave["Set"]["main"] == [{"x": gives}]


@pytest.mark.parametrize(("kind", "given"), [("number", {"a": "ten"}), ("boolean", {"a": "maybe"}), ("array", {"a": "no list"})])
def test_a_value_of_no_such_kind_stops_the_run_as_there(kind, given):
    _steps, _notes, definition = came([START, _node("Set", "set", {"assignments": {"assignments": [{"name": "x", "value": "={{ $json.a }}", "type": kind}]}}, 3.4)], _links(("Start", "Set")))
    assert ran(definition, [given])[0].status == "error"


@pytest.mark.parametrize(("kind", "operation", "left", "right", "holds", "fails"), [
    ("number", "gte", "={{ $json.n }}", 100, {"n": 100}, {"n": 99}), ("number", "lte", "={{ $json.n }}", "100", {"n": 100}, {"n": "100.5"}), ("number", "gt", "={{ $json.n }}", 100, {"n": 101}, {"n": 100}),
    ("string", "exists", "={{ $json.n }}", "", {"n": ""}, {}), ("string", "exists", "={{ $json.a.b }}", "", {"a": {"b": 0}}, {"a": {"b": None}}), ("string", "notExists", "={{ $json.n }}", "", {"n": None}, {"n": ""}),
    ("string", "notStartsWith", "={{ $json.n }}", "Re:", {"n": "Hi"}, {"n": "Re: Hi"}), ("string", "notEndsWith", "={{ $json.n }}", "={{ $json.e }}", {"n": "a.txt", "e": ".pdf"}, {"n": "a.pdf", "e": ".pdf"}),
    ("array", "lengthGt", "={{ $json.n }}", 1, {"n": [1, 2]}, {"n": [1]}), ("array", "lengthEquals", "={{ $json.n }}", "={{ $json.e }}", {"n": [1, 2], "e": 2}, {"n": [], "e": 2}), ("array", "lengthLte", "={{ $json.n }}", 2, {"n": [1, 2]}, {"n": [1, 2, 3]}),
    ("array", "lengthNotEquals", "={{ $json.n }}", 0, {"n": [1]}, {"n": []})])
def test_a_condition_is_the_one_there(kind, operation, left, right, holds, fails):
    """`gte` became "is greater than" with a note, and no condition here could have been chosen in its place."""
    given = {"conditions": {"conditions": [{"leftValue": left, "rightValue": right, "operator": {"type": kind, "operation": operation}}]}}
    _steps, notes, definition = came([START, _node("If", "if", given, 2.2), _node("Then", "noOp")], _links(("Start", "If"), ("If", "Then")))
    assert not notes.get("If")
    for item, found in ((holds, [holds]), (fails, [])):
        outcome, gave = ran(definition, [item])
        assert outcome.status == "success" and gave.get("Then", {}).get("main", []) == found


def test_conditions_of_the_first_version_and_of_switch():
    given = {"conditions": {"number": [{"value1": "={{ $json.n }}", "operation": "largerEqual", "value2": 5}, {"value1": "={{ $json.n }}", "operation": "smallerEqual", "value2": 7}]}}
    _steps, notes, definition = came([START, _node("If", "if", given, 1), _node("Then", "noOp")], _links(("Start", "If"), ("If", "Then")))
    assert not notes.get("If") and [bool(ran(definition, [{"n": n}])[1].get("Then", {}).get("main")) for n in (4, 5, 7, 8)] == [False, True, True, False]
    rule = lambda operation, right: {"conditions": {"conditions": [{"leftValue": "={{ $json.n }}", "rightValue": right, "operator": {"type": "number", "operation": operation}}]}}
    step, notes, _said = one("switch", {"rules": {"values": [rule("gte", 10), rule("notExists", ""), rule("lt", 10)]}}, 3.2)
    assert [case["operator"] for case in step[1]["cases"]] == ["at_least", "is_empty", "less"] and "notExists" in notes and "gte" not in notes  # it asks one value


@pytest.mark.parametrize(("operation", "right", "holds", "fails"), [("equals", "Ada", "ADA", "Bob"), ("contains", "DA", "ada b", "bob"), ("startsWith", "={{ 'A' + 'D' }}", "ada", "bada"), ("notEndsWith", "B", "a", "ab"), ("regex", "^ad", "ADA", "BAD"), ("regex", "/d.$/", "ADA", "AD")])
def test_a_condition_in_any_case(operation, right, holds, fails):
    """The option Ignore Case was lost without a word."""
    given = {"conditions": {"options": {"caseSensitive": False, "leftValue": "", "typeValidation": "loose"}, "conditions": [{"leftValue": "={{ $json.s }}", "rightValue": right, "operator": {"type": "string", "operation": operation}}]}, "options": {"ignoreCase": True}}
    _steps, notes, definition = came([START, _node("If", "if", given, 2.2), _node("Then", "noOp")], _links(("Start", "If"), ("If", "Then")))
    assert not notes.get("If") and [bool(ran(definition, [{"s": s}])[1].get("Then", {}).get("main")) for s in (holds, fails)] == [True, False]
    rules = [{"conditions": {"options": {"caseSensitive": False}, "conditions": [{"leftValue": "={{ $json.s }}", "rightValue": word, "operator": {"type": "string", "operation": "equals"}}]}} for word in ("One", "TWO")]
    _steps, notes, definition = came([START, _node("Way", "switch", {"rules": {"values": rules}, "options": {}}, 3.2), _node("Second", "noOp")], {"Start": {"main": [[{"node": "Way", "type": "main", "index": 0}]]}, "Way": {"main": [[], [{"node": "Second", "type": "main", "index": 0}]]}})
    assert not notes.get("Way") and ran(definition, [{"s": "two"}])[1]["Second"]["main"] == [{"s": "two"}]
