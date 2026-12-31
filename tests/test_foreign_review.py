# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the review of plan 89 found (27. 12. 2026): workflows of n8n that came, were saved, and did something else than there.
So what stands behind a step is run here, not only compared. The files are written for these tests."""
from __future__ import annotations

import json
import time

import pytest

from flowyard import definitions, foreign, workflow_files
from flowyard.engine import walk
from flowyard.engine.expressions import default_engine
from tests._engine import context
from tests._speed import slower
from tests.fakes.http import Handler, serving
from tests.test_foreign_import import _file, _links, _node
from tests.test_foreign_steps import one


def shown(name, text):
    return _node(name, "set", {"assignments": {"assignments": [{"name": "text", "value": text, "type": "string"}]}, "options": {}}, 3.4)


def call(name, host, path="/", options=None, version=4.2, **more):
    return _node(name, "httpRequest", {"url": f"http://{host}{path}", "options": options or {}}, version, **more)


def came(found, connections, **file):
    """(the steps by their names, the notes by the step's name, the definition), which a save would take."""
    _name, definition = workflow_files.read_file({**_file(found, connections), **file})
    assert not definitions.check(definition, full=False)[0], definitions.check(definition, full=False)[0]
    names = {step["id"]: step["name"] for step in definition["nodes"]}
    notes = {}
    for note in definition["notes"]:
        notes[names.get(note.get("step"))] = notes.get(names.get(note.get("step")), "") + note["text"]
    return {step["name"]: step for step in definition["nodes"]}, notes, definition


def ran(definition, items=({},), start="n1"):
    """(how the run ended, what each step that ran gave: output -> the items' data)."""
    records = []
    outcome = walk.run(definition, start_node_id=start, first_items=[{"json": one} for one in items], context=context(allowed_hosts=["127.0.0.1"]),
                       on_step=records.append)
    names = {step["id"]: step["name"] for step in definition["nodes"]}
    gave = {}
    for record in records:
        for output, items_ in record.outputs.items():
            gave.setdefault(names[record.node_id], {}).setdefault(output, []).extend(item["json"] for item in items_)
    return outcome, gave


class Shop(Handler):
    ANSWERS = {"/orders": [{"id": 1, "total": 5}, {"id": 2, "total": 7}], "/one": {"id": 7, "customer": {"name": "Ada"}, "tags": ["a", "b"]},
               "/feed": "<rss><channel><title>News</title></channel></rss>", "/numbers": [3, 1, 2]}

    def do_GET(self):  # noqa: N802
        if self.path == "/broken":
            self.answer(500, b"out of order", "text/plain")
            return
        found = self.ANSWERS[self.path]
        text = isinstance(found, str)
        self.answer(200, found.encode() if text else json.dumps(found).encode(), "text/xml" if text else "application/json")


@pytest.fixture(scope="module")
def shop():
    with serving(Shop) as host:
        yield host


# --- D1: what a call gives is its answer ------------------------------------------------------------------------------

def test_a_list_that_was_called_is_an_item_for_each_and_every_step_reads_it(shop):
    found = [_node("Start", "manualTrigger"), call("Orders", shop, "/orders"), shown("Say", "={{ $json.id }}: {{ $json.total }}"),
             _node("Dear", "sort", {"sortFieldsUi": {"sortField": [{"fieldName": "total", "order": "descending"}]}}),
             _node("All", "aggregate", {"aggregate": "aggregateAllItemData", "options": {}}), shown("End", "={{ $json.data[0].id }} of {{ $json.data.length }}")]
    _steps, _notes, definition = came(found, _links(("Start", "Orders"), ("Orders", "Say"), ("Orders", "Dear"), ("Dear", "All"), ("All", "End")))
    _outcome, gave = ran(definition)
    assert gave["Say"]["main"] == [{"text": "1: 5"}, {"text": "2: 7"}] and gave["End"]["main"] == [{"text": "2 of 2"}]


def test_orders_of_a_shop_against_a_table_are_paired_by_their_ids(shop):
    """The critical one: everything was "only in B", and the delete behind it emptied the table without a word."""
    rows = _node("Table", "code", {"jsCode": "return [{json: {id: 1}}, {json: {id: 2}}, {json: {id: 9}}]"}, 2)
    pair = _node("Pair", "compareDatasets", {"mergeByFields": {"values": [{"field1": "id", "field2": "id"}]}, "options": {}}, 2.3)
    found = [_node("Start", "manualTrigger"), call("Orders", shop, "/orders"), rows, pair, _node("Delete", "noOp")]
    links = {**_links(("Start", "Orders"), ("Start", "Table"), ("Orders", "Pair")), "Table": {"main": [[{"node": "Pair", "type": "main", "index": 1}]]},
             "Pair": {"main": [[], [], [], [{"node": "Delete", "type": "main", "index": 0}]]}}
    steps, _notes, definition = came(found, links)
    steps["Table"]["params"]["code"] = "return [{id: 1}, {id: 2}, {id: 9}]"
    _outcome, gave = ran(definition)
    assert gave["Delete"]["main"] == [{"id": 9}]


def test_two_calls_put_together_an_error_output_and_the_whole_answer(shop):
    found = [_node("Start", "manualTrigger"), call("One", shop, "/one"), call("Broken", shop, "/broken", onError="continueErrorOutput"),
             _node("Both", "merge", {"mode": "combine", "combineBy": "combineByPosition", "options": {}}, 3), call("Orders", shop, "/orders"),
             shown("Say", "={{ $json.customer.name }} {{ $json.total }}"), shown("Say the error", "={{ $json.error.message }}"),
             call("Whole", shop, "/one", {"response": {"response": {"fullResponse": True}}}), shown("Say all", "={{ $json.statusCode }} {{ $json.body.id }}"),
             call("Feed", shop, "/feed", {"response": {"response": {"fullResponse": True, "responseFormat": "text"}}}), shown("Say the feed", "={{ $json.data }}")]
    links = _links(("Start", "One"), ("Start", "Broken"), ("Start", "Orders"), ("One", "Both"), ("Both", "Say"), ("Start", "Whole"), ("Whole", "Say all"),
                   ("Start", "Feed"), ("Feed", "Say the feed"))
    links |= {"Orders": {"main": [[{"node": "Both", "type": "main", "index": 1}]]}, "Broken": {"main": [[], [{"node": "Say the error", "type": "main", "index": 0}]]}}
    _steps, _notes, definition = came(found, links)
    _outcome, gave = ran(definition)
    assert gave["Say"]["main"] == [{"text": "Ada 5"}] and "500" in gave["Say the error"]["main"][0]["text"]
    assert gave["Say all"]["main"] == [{"text": "200 7"}] and gave["Say the feed"]["main"][0]["text"].startswith("<rss>")


def test_an_answer_goes_whole_to_whoever_takes_the_item(shop):
    found = [_node("Hook", "webhook", {"path": "a", "responseMode": "responseNode"}, 2), call("One", shop, "/one"),
             _node("Answer", "respondToWebhook", {"options": {}}, 1.1)]
    steps, notes, _definition = came(found, _links(("Hook", "One"), ("One", "Answer")))
    assert steps["Answer"]["params"]["body"] == "first_item" and not notes.get("Answer") and steps["One"]["params"]["give"] == "body"


# --- D2: a node nobody converted stops the run ------------------------------------------------------------------------

def test_what_has_no_step_here_stops_the_run_and_nothing_behind_it_runs():
    odd = _node("Which are gone", "someoneElsesDatasets", {"options": {}}, retryOnFail=True, onError="continueRegularOutput")
    found = [_node("Start", "manualTrigger"), odd, _node("Delete", "noOp")]
    steps, notes, definition = came(found, _links(("Start", "Which are gone"), ("Which are gone", "Delete")))
    outcome, gave = ran(definition, [{"id": 1}, {"id": 2}])
    assert outcome.status == "error" and "Delete" not in gave and steps["Which are gone"]["settings"] == {}
    assert "someoneElsesDatasets" in notes["Which are gone"] and "someoneElsesDatasets" in json.dumps(outcome.error_values)


# --- D3: what the items hold, way by way ------------------------------------------------------------------------------

def test_a_loop_s_batch_and_its_done_hold_what_came_to_each(shop):
    """The batch gives the orders on, its done what the steps of the batch made of them."""
    found = [_node("Start", "manualTrigger"), _node("Feed", "xml", {"dataPropertyName": "feed", "options": {}}), _node("Each", "splitInBatches", {"options": {}}, 3),
             shown("In it", "={{ $json.rss.channel.title }}"), shown("Behind it", "={{ $json.text }}")]
    links = {**_links(("Start", "Feed"), ("Feed", "Each"), ("In it", "Each")),
             "Each": {"main": [[{"node": "Behind it", "type": "main", "index": 0}], [{"node": "In it", "type": "main", "index": 0}]]}}
    _steps, notes, definition = came(found, links)
    _outcome, gave = ran(definition, [{"feed": Shop.ANSWERS["/feed"]}])
    assert gave["In it"]["main"] == [{"text": "News"}] and gave["Behind it"]["main"] == [{"text": "News"}] and not notes.get("Behind it")


def test_ways_that_hold_their_data_differently_are_said_only_where_it_matters():
    form = _node("Form", "formTrigger", {"formTitle": "A", "formFields": {"values": [{"fieldLabel": "City name"}, {"fieldLabel": "id"}]}}, 2.2)
    made = shown("Made", "x")
    made["parameters"]["assignments"]["assignments"] = [{"name": "City name", "value": "Brno", "type": "string"}, {"name": "id", "value": "1", "type": "string"}]
    found = [form, _node("Start", "manualTrigger"), made, shown("Reads both", '={{ $json["City name"] }}'), shown("Reads the id", "={{ $json.id }}")]
    _steps, notes, _definition = came(found, _links(("Form", "Reads both"), ("Start", "Made"), ("Made", "Reads both"), ("Form", "Reads the id"), ("Made", "Reads the id")))
    assert "City name" in notes["Reads both"] and "Reads the id" not in notes


def test_two_ways_that_differ_are_never_paired_by_a_field():
    """A key that stands elsewhere on one side pairs nothing: the step stops, and what is behind it with it."""
    form = _node("Form", "formTrigger", {"formTitle": "A", "formFields": {"values": [{"fieldLabel": "E-mail"}]}}, 2.2)
    rows = _node("Rows", "postgres", {"operation": "executeQuery", "query": "SELECT 1"}, 2.5)
    keys = {"mergeByFields": {"values": [{"field1": "E-mail", "field2": "E-mail"}]}, "options": {}}
    for pair in (_node("Pair", "compareDatasets", keys, 2.3), _node("Pair", "merge", {"mode": "combine", "combineBy": "combineByFields", **keys}, 3)):
        links = {"Form": {"main": [[{"node": "Pair", "type": "main", "index": 0}, {"node": "Rows", "type": "main", "index": 0}]]},
                 "Rows": {"main": [[{"node": "Pair", "type": "main", "index": 1}]]},
                 "Pair": {"main": [[{"node": "Behind", "type": "main", "index": 0}], [], [], [{"node": "Behind", "type": "main", "index": 0}]]}}
        steps, notes, definition = came([form, rows, pair, _node("Behind", "noOp")], links)
        assert steps["Pair"]["type"] == "code" and "throw" in steps["Pair"]["params"]["code"] and "E-mail" in notes["Pair"]
        ids = {step["name"]: step["id"] for step in definition["nodes"]}
        assert {"from": ids["Pair"], "output": "main", "to": ids["Behind"], "input": "main"} in definition["edges"]


def test_a_feed_stays_readable_behind_a_field_called_data():
    found = [_node("Start", "manualTrigger"), _node("Feed", "xml", {"dataPropertyName": "feed", "options": {}}), _node("Mark", "crypto", {"action": "generate"}),
             shown("Say", "={{ $json.rss.channel.title }} {{ $json.data.length }}")]
    _steps, _notes, definition = came(found, _links(("Start", "Feed"), ("Feed", "Mark"), ("Mark", "Say")))
    _outcome, gave = ran(definition, [{"feed": Shop.ANSWERS["/feed"]}])
    assert gave["Say"]["main"] == [{"text": "News 36"}]


def test_a_page_read_in_two_ways_into_a_field_named_as_the_page():
    rows = [{"key": "data", "cssSelector": "h1"}, {"key": "links", "cssSelector": "a", "returnValue": "attribute", "attribute": "href"}]
    read = _node("Read", "html", {"operation": "extractHtmlContent", "extractionValues": {"values": rows}, "options": {}}, 1.2)
    found = [_node("Start", "manualTrigger"), read, shown("Say", "={{ $json.data }} {{ $json.links }}")]
    _steps, _notes, definition = came(found, _links(("Start", "Read"), ("Read", "Say")))
    outcome, gave = ran(definition, [{"data": '<h1>Books</h1><a href="/a">A</a>'}])
    assert outcome.status == "success" and gave["Say"]["main"] == [{"text": "Books /a"}]


def test_files_of_a_server_pass_the_items_on():
    for operation in ("download", "upload", "rename", "delete"):
        found = [_node("Chat", "telegramTrigger", {"updates": ["message"]}), _node("Files", "ftp", {"operation": operation, "path": "/a"}),
                 shown("Say", "={{ $json.message.text }}")]
        steps, _notes, _definition = came(found, _links(("Chat", "Files"), ("Files", "Say")))
        assert steps["Say"]["params"]["fields"][0]["value"] == "{{ json.telegram.message.text|text(none) }}", operation


def test_whoever_takes_the_whole_item_is_told_where_its_data_are():
    found = [_node("Chat", "telegramTrigger", {"updates": ["message"]}), _node("Table", "convertToFile", {"options": {}}, 1.1)]
    _steps, notes, _definition = came(found, _links(("Chat", "Table")))
    assert "telegram" in notes["Table"]


# --- D4: never a whole file for one node ------------------------------------------------------------------------------

@pytest.mark.parametrize("node", [
    _node("Odd", "html", {"html": "x" * 10_001}, 1.2), _node("Odd", "markdown", {"html": "=a" + "x" * 10_001}),
    _node("Odd", "postgres", {"operation": "executeQuery", "query": "SELECT " + "x" * 10_001}, 2.5),
    _node("Odd", "interval", {"interval": 720, "unit": "hours"}), _node("Odd", "scheduleTrigger", {"rule": {"interval": [{"field": "cronExpression", "expression": "0 0 L * *"}]}}, 1.2),
    _node("Odd", "set", {"assignments": {"assignments": [{"name": f"f{number}", "value": "x"} for number in range(20_000)]}}, 3.4)])
def test_a_node_that_does_not_fit_is_the_only_one_left_to_the_person(node):
    found = [_node("Start", "manualTrigger"), node, _node("Behind", "noOp")]
    steps, notes, _definition = came(found, _links(("Start", "Odd"), ("Odd", "Behind")) if "Trigger" not in node["type"] and "interval" not in node["type"]
                                     else _links(("Odd", "Behind")))
    assert steps["Odd"]["type"] == "code" and "throw" in steps["Odd"]["params"]["code"] and steps["Behind"]["type"] == "noOp" and notes["Odd"]


def test_the_second_start_by_another_workflow_is_left_to_the_person():
    steps, notes, _definition = came([_node("One", "executeWorkflowTrigger"), _node("Two", "executeWorkflowTrigger")], {})
    assert [steps[name]["type"] for name in ("One", "Two")] == ["calledByWorkflow", "code"] and "executeWorkflowTrigger" in notes["Two"]


def test_starts_with_one_path_get_one_each():
    form = {"formTitle": "Order", "formFields": {"values": [{"fieldLabel": "a"}]}}
    found = [_node("J1", "jiraTrigger", {"events": ["*"]}), _node("J2", "jiraTrigger", {"events": ["*"]}), _node("F1", "formTrigger", form, 2.2), _node("F2", "formTrigger", form, 2.2),
             _node("W1", "webhook", {"path": "orders"}, 2), _node("W2", "webhook", {"path": "orders", "httpMethod": "POST"}, 2), _node("F3", "formTrigger", {**form, "formTitle": "Sent"}, 2.2)]
    steps, notes, _definition = came(found, {})
    assert [steps[name]["params"]["path"] for name in ("J1", "J2", "F1", "F2", "W1", "W2")] == ["jira", "jira-2", "order", "order-2", "orders", "orders-2"]
    assert "orders-2" in notes["W2"] and "W1" not in notes and steps["F3"]["params"]["path"] not in ("sent", "")


def test_a_circle_without_a_loop_is_opened_and_said(shop):
    """n8n goes round by any connection; here only a Loop does."""
    found = [_node("Start", "manualTrigger"), call("Page", shop, "/one"), _node("More", "if", {"conditions": {"conditions": [], "combinator": "and"}}, 2), _node("End", "noOp")]
    links = {**_links(("Start", "Page"), ("Page", "More")), "More": {"main": [[{"node": "Page", "type": "main", "index": 0}], [{"node": "End", "type": "main", "index": 0}]]}}
    _steps, notes, definition = came(found, links)
    assert len(definition["edges"]) == 3 and "Page" in notes["More"]


def test_a_batch_takes_no_items_from_elsewhere():
    found = [_node("Start", "manualTrigger"), _node("Each", "splitInBatches", {"options": {}}, 3), _node("In it", "noOp"), _node("Report", "noOp")]
    links = {"Start": {"main": [[{"node": "Each", "type": "main", "index": 0}]]}, "In it": {"main": [[{"node": "Each", "type": "main", "index": 0}, {"node": "Report", "type": "main", "index": 0}]]},
             "Each": {"main": [[{"node": "Report", "type": "main", "index": 0}], [{"node": "In it", "type": "main", "index": 0}]]}}
    _steps, notes, definition = came(found, links)
    assert "Report" in notes["Each"] and len(definition["edges"]) == 4


@pytest.mark.parametrize(("version", "outputs"), [(1, [["In it"]]), (2, [["In it"], ["Behind it"]]), (3, [["Behind it"], ["In it"]])])
def test_every_version_of_the_loop_is_one(version, outputs):
    found = [_node("Start", "manualTrigger"), _node("Each", "splitInBatches", {"batchSize": 1}, version), shown("In it", "={{ $json.id }}"), _node("Behind it", "noOp")]
    links = {**_links(("Start", "Each"), ("In it", "Each")), "Each": {"main": [[{"node": name, "type": "main", "index": 0} for name in names] for names in outputs]}}
    _steps, _notes, definition = came(found, links)
    _outcome, gave = ran(definition, [{"id": 1}, {"id": 2}])
    assert gave["In it"]["main"] == [{"text": "1"}, {"text": "2"}]
    assert version == 1 or gave["Behind it"]["main"] == [{"text": "1"}, {"text": "2"}]


def test_a_file_of_one_page_read_in_thousands_of_ways_is_no_work():
    rows = [{"key": f"k{number}", "cssSelector": "a", "returnValue": "attribute", "attribute": f"a{number}"} for number in range(8000)]
    names = [f"S{number}" for number in range(200)]
    many = {"assignments": {"assignments": [{"name": f"f{number}", "value": "x"} for number in range(20_000)]}, "includeOtherFields": True}
    wide = {"assignments": {"assignments": [{"name": f"f{number}", "value": "x"} for number in range(200)]}, "includeOtherFields": True}
    began = time.monotonic()
    for found in ([_node("Read", "html", {"operation": "extractHtmlContent", "extractionValues": {"values": rows}}, 1.2)],
                  [_node("Chat", "telegramTrigger"), _node("Many", "set", many, 3.4), *(_node(name, "set", wide, 3.4) for name in names)]):
        order = [one["name"] for one in found]
        steps, _notes, _definition = came(found, _links(*zip(order, order[1:])))
        assert len(steps) == len(found)
    assert time.monotonic() - began < 10 * slower()


# --- schedules, dates, numbers ----------------------------------------------------------------------------------------

@pytest.mark.parametrize(("kind", "given", "made"), [
    ("interval", {"interval": 300}, ("minutes", 5)), ("interval", {"interval": 30, "unit": "seconds"}, ("minutes", 1)),
    ("interval", {"interval": 1440, "unit": "minutes"}, ("minutes", 1440)), ("interval", {"interval": 2880, "unit": "minutes"}, ("hours", 48)),
    ("interval", {"interval": 168, "unit": "hours"}, ("hours", 168)), ("cron", {"triggerTimes": {"item": [{"mode": "everyX"}]}}, ("hours", 2)),
    ("scheduleTrigger", {"rule": {"interval": [{"field": "seconds", "secondsInterval": 120}]}}, ("minutes", 2))])
def test_how_often_is_as_often(kind, given, made):
    (step, params), notes, _said = one(kind, given)
    assert (step, params["unit"], params["every"]) == ("scheduleTrigger", *made) and bool(notes) == (given.get("interval") == 30)


def test_a_cron_with_a_question_mark():
    rule = {"rule": {"interval": [{"field": "cronExpression", "expression": "0 5 ? * 1"}]}}
    assert one("scheduleTrigger", rule, 1.2)[0][1]["cron"] == "0 5 * * 1"


def test_dates_are_in_the_zone_of_the_workflow_there():
    found = [_node("Start", "manualTrigger"), _node("Day", "dateTime", {"operation": "formatDate", "date": "={{ $json.at }}", "format": "yyyy-MM-dd", "options": {}}, 2),
             _node("Each day", "scheduleTrigger", {"rule": {"interval": [{"field": "days", "triggerAtHour": 5}]}}, 1.2)]
    steps, notes, definition = came(found, _links(("Start", "Day")), settings={"timezone": "America/New_York"})
    assert steps["Day"]["params"]["zone"] == "America/New_York" and "America/New_York" in notes["Each day"]
    _outcome, gave = ran(definition, [{"at": "2026-12-27T02:00:00Z"}])
    assert gave["Day"]["main"][0]["formattedDate"] == "2026-12-26"
    _name, definition = workflow_files.read_file(_file(found, {}), zone="Europe/Prague")  # the instance's, when the file has none
    assert definition["nodes"][1]["params"]["zone"] == "Europe/Prague" and not definition["notes"]


def test_the_date_of_a_feed():
    found = [_node("Start", "manualTrigger"), _node("Day", "dateTime", {"operation": "formatDate", "date": "={{ $json.pubDate }}", "format": "yyyy-MM-dd", "options": {}}, 2)]
    _steps, _notes, definition = came(found, _links(("Start", "Day")))
    outcome, gave = ran(definition, [{"pubDate": "Sun, 27 Dec 2026 23:30:00 -0500"}])
    assert outcome.status == "success" and gave["Day"]["main"][0]["formattedDate"] == "2026-12-28"


@pytest.mark.parametrize(("kind", "given", "version", "setting", "gives"), [
    ("limit", {"maxItems": "={{ $json.n }}"}, 1, "count", 7),
    ("splitInBatches", {"batchSize": "={{ $json.n }}"}, 3, "count", 7),  # nothing leads back: a Limit
    ("wait", {"amount": "={{ $json.n }}", "unit": "seconds"}, 1.1, "seconds", 7),
    ("wait", {"amount": "={{ $json.n }}", "unit": "minutes"}, 1.1, "seconds", 420),
    ("wait", {"amount": "={{ $json.n - 6 }}"}, 1, "seconds", 3600),  # hours, of the first version
    ("crypto", {"action": "generate", "encodingType": "ascii", "stringLength": "={{ $json.n }}"}, 1, "length", 7),
    ("jira", {"operation": "getAll", "limit": "={{ $json.n }}", "options": {}}, 1, "limit", 7),
    ("respondToWebhook", {"options": {"responseCode": "={{ $json.n > 5 ? 404 : 200 }}"}}, 1.1, "code", 404),
    ("httpRequest", {"url": "https://a.example.com", "options": {"timeout": "={{ $json.n * 1000 }}"}}, 4.2, "timeout_seconds", 7)])
def test_a_number_given_by_an_expression_goes_along(kind, given, version, setting, gives):
    """It became the usual number, and the note said that the setting was lost (plan 96)."""
    (_kind, params), notes, _said = one(kind, given, version)
    for n in (7, "7", " 7 "):  # n8n takes a text that writes a number for one
        assert default_engine.number(params[setting], {"json": {"n": n}}) == gives, params[setting]
    assert "$json" not in notes and next(iter(given)) not in notes


def test_a_number_there_put_together_of_texts_is_one_expression_here():
    """A setting of a number takes one: such a node became a placeholder that ends the run (review of plan 96)."""
    for given, gives in (("=5{{ $json.n }}", 57), ("={{ $json.n }}{{ $json.n }}", 77), ("={{ '1' + $json.n }}", 17), ("={{ `${$json.n}0` }}", 70)):
        for kind, more, version, setting, times in (("limit", {"maxItems": given}, 1, "count", 1), ("splitInBatches", {"batchSize": given}, 3, "count", 1),
                                                    ("wait", {"amount": given, "unit": "minutes"}, 1.1, "seconds", 60)):
            (_kind, params), notes, _said = one(kind, more, version)
            assert default_engine.number(params[setting], {"json": {"n": 7}}) == gives * times, (given, params[setting])
            assert "$json" not in notes


def test_a_number_nobody_can_read_is_the_usual_one_and_one_with_javascript_left_is_said():
    for given, count, is_lost in (("={{ }}", 1, True), ("=five", 1, True), ("=12", 12, False)):
        (_kind, params), notes, _said = one("limit", {"maxItems": given})
        assert (params["count"], "maxItems" in notes) == (count, is_lost), given


def test_a_date_moved_by_a_number_that_an_expression_gives():
    """It became a placeholder, for the step took a number alone until plan 96."""
    for operation, unit, gives in (("addToDate", "days", 7), ("subtractFromDate", "quarters", 21)):
        more = {"operation": operation, "magnitude": "={{ $json.at }}", "duration": "={{ $json.n }}", "timeUnit": unit, "options": {}}
        (kind, params), _notes, _said = one("dateTime", more, 2)
        assert kind == "dateTime" and default_engine.number(params["amount"], {"json": {"n": "7"}}) == gives


def test_a_number_with_javascript_left_is_said():
    (_kind, params), notes, _said = one("limit", {"maxItems": "={{ (() => { return 3; })() }}"})
    assert params["count"].startswith("{{") and "count" in notes


def test_a_note_of_a_loop_that_became_a_limit_names_the_limit_s_setting():
    (kind, params), notes, _said = one("splitInBatches", {"batchSize": "={{ (() => { return 3; })() }}"}, 3)
    assert kind == "limit" and params["count"].startswith("{{") and "count" in notes and "batch_size" not in notes


def test_a_wait_worked_out_is_said_to_have_a_longest():
    assert "300" in one("wait", {"amount": "={{ $json.n }}", "unit": "hours"}, 1.1)[1]
    assert "300" not in one("wait", {"amount": 5, "unit": "seconds"}, 1.1)[1]


def test_a_wait_without_its_settings_is_the_one_of_its_version():
    assert one("wait", {}, 1.1)[0] == ("wait", {"seconds": 5}) and one("wait", {}, 1)[0] == ("wait", {"seconds": 300})


# --- secrets ----------------------------------------------------------------------------------------------------------

def test_no_typed_secret_stays_in_a_note():
    typed = "typed-in-a-test"
    odd = {"password": f"={typed}", "headers": {"values": [{"name": "Authorization", "value": f"=Bearer {typed}"}]}, "token": "={{ '" + typed + "' }}",
           "apiKey": {"__rl": True, "mode": "id", "value": typed}, "secret": "={{ $json.kept }}"}
    _made, notes, _said = one("someoneElses", odd)
    assert typed not in notes and "$json.kept" in notes


def test_no_typed_secret_stays_in_an_older_call_or_in_graphql():
    typed = "typed-in-a-test"
    (_kind, params), notes, _said = one("httpRequest", {"url": f"https://a.example.com/?access_token={typed}&b=1", "options": {}}, 2)
    assert params["url"] == "https://a.example.com/?access_token={{ secret }}&b=1" and typed not in notes
    (_kind, params), notes, _said = one("graphql", {"endpoint": f"https://a.example.com/?access_token={typed}&b=1", "query": "{ a }", "variables": json.dumps({"password": typed, "a": 1})})
    assert typed not in json.dumps(params) + notes and params["url"].endswith("b=1") and params["variables"]["a"] == 1
    assert "access_token" in notes and "password" in notes


# --- queries ----------------------------------------------------------------------------------------------------------

def _query(query, given=None):
    (_kind, params), notes, _said = one("postgres", {"operation": "executeQuery", "query": query, "options": {"queryReplacement": given} if given else {}}, 2.5)
    return params["query"], params.get("parameters_list") or [row["value"] for row in params.get("parameters", [])], notes


def test_parameters_given_as_a_list_are_its_elements():
    assert _query("INSERT INTO a VALUES ($1, $2)", "={{ [$json.a, 'b, c'] }}") == ("INSERT INTO a VALUES (%s, %s)", ["{{ json.a }}", '{{ "b, c" }}'], "")
    assert _query("SELECT $1", "={{ [$json.a] }}")[1] == ["{{ json.a }}"]
    assert _query("SELECT $2, $1", "={{ $json.all }}")[1] == ["{{ (json.all)[1] }}", "{{ (json.all)[0] }}"]
    assert _query("SELECT $1", "={{ [$json.a, 'b, c'][0] }}")[1] == ['{{ [json.a, "b, c"][0] }}']


def test_a_query_as_n8n_has_it():
    assert _query("SELECT '$5 off', 50%") == ("SELECT '$5 off', 50%%", [], "")
    query, parameters, notes = _query("SELECT * FROM a WHERE id IN ($1:csv)", "={{ $json.ids }}")
    assert "$1:csv" in query and not parameters and "json.ids" in notes
    assert _query("={{ $json.query }}")[0] == '{{ (json.query)|replace("%", "%%") }}'
    # with no = before it
    assert _query("SELECT * FROM a WHERE id = {{ $json.id }}")[0] == 'SELECT * FROM a WHERE id = {{ json.id|text|replace("%", "%%") }}'


def test_a_limit_given_by_the_item():
    (_kind, params), notes, _said = one("postgres", {"operation": "select", "table": "a", "limit": "={{ $json.n }}"}, 2.5)
    assert params["query"].endswith(" LIMIT %s") and params["parameters"] == [{"value": "{{ (json.n)|int }}"}] and not notes


@pytest.mark.parametrize("given", [
    {"operation": "update", "columns": {"mappingMode": "defineBelow", "value": {"id": 1, "name": "x"}, "matchingColumns": ["id", "shop"]}},
    {"operation": "update", "dataMode": "defineBelow", "columnToMatchOn": "id", "valuesToSend": {"values": [{"column": "name", "value": "x"}]}},
    {"operation": "deleteTable", "deleteCommand": "delete", "where": {"values": [{"column": "id", "value": 1}, {"condition": "equal", "value": "x"}]}},
    {"operation": "select", "where": {"values": [{"value": "x"}]}}])
def test_a_condition_that_is_not_whole_reaches_no_row(given):
    (kind, _params), _notes, _said = one("postgres", {"table": "a", **given}, 2.5)
    assert kind == "code"


# --- names of the data ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("kind", "given", "version", "reads", "said", "noted"), [
    ("ssh", {"command": "x"}, 1, "={{ $json.stdout }} {{ $json.stderr }} {{ $json.code }}", "{{ json.command.output }} {{ json.command.errors }} {{ json.command.exit_code }}", False),
    ("errorTrigger", {}, 1, "={{ $json.execution.error.message }} {{ $json.execution.lastNodeExecuted }} {{ $json.workflow.name }}",
     "{{ json.execution.error }} {{ json.execution.error_step }} {{ json.workflow.name }}", False),
    ("scheduleTrigger", {"rule": {"interval": [{}]}}, 1.2, "={{ $json.timestamp }}", "{{ json.fired_at }}", False),
    ("scheduleTrigger", {"rule": {"interval": [{}]}}, 1.2, "={{ $json.Hour }}", "{{ json.Hour }}", True),
    ("formTrigger", {"formTitle": "A"}, 2.2, "={{ $json.submittedAt }}", "{{ execution.started_at }}", False),
    ("emailReadImap", {"format": "resolved"}, 2, "={{ $json.from.value[0].address }} {{ $json.to.value[0].address }} {{ $json.from.text }}", "{{ json.from.address }} {{ json.to[0].address }} {{ json.from.address }}", False),
    ("emailReadImap", {}, 2, "={{ $json.from }} {{ $json.to }} {{ $json.metadata.x }}", "{{ json.from.address }} {{ json.to[0].address }} {{ json.metadata.x }}", True),
    ("ftp", {"operation": "list", "path": "/in/"}, 1, "={{ $json.path }}", '{{ ("/in/" ~ json.name) }}', False),
    ("ftp", {"operation": "list", "path": "={{ $json.folder }}"}, 1, "={{ $json.path }}", "{{ json.path }}", True),
    ("webhook", {"path": "a"}, 2, "={{ $json.webhookUrl }} {{ $json.params.id }}", "{{ json.url }} {{ json.params.id }}", True)])
def test_the_next_step_reads_it_by_its_name_here(kind, given, version, reads, said, noted):
    found = [_node("The node", kind, given, version), _node("Say", "telegram", {"chatId": "1", "text": reads}, 1.2)]
    steps, notes, _definition = came(found, _links(("The node", "Say")))
    assert steps["Say"]["params"]["text"] == said and ("Say" in notes) == noted


def test_a_text_by_name_from_another_step_has_the_same_names():
    found = [_node("Files", "ftp", {"operation": "list", "path": "/in"}), _node("Pass", "noOp"), shown("Say", "={{ $('Files').first().json.path }}")]
    steps, _notes, _definition = came(found, _links(("Files", "Pass"), ("Pass", "Say")))
    assert steps["Say"]["params"]["fields"][0]["value"] == '{{ ("/in/" ~ steps["Files"][0].name)|text(none) }}'


def test_an_error_that_goes_on_is_not_in_the_item_here(shop):
    found = [call("Broken", shop, "/broken", onError="continueRegularOutput"), shown("Say", "={{ $json.error }}"), shown("Say nothing of it", "={{ $json.id }}")]
    _steps, notes, _definition = came(found, _links(("Broken", "Say"), ("Broken", "Say nothing of it")))
    assert "error" in notes["Say"] and "Say nothing of it" not in notes


# --- what was not said ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("kind", "given", "version", "said"), [
    ("postgres", {"operation": "executeQuery", "query": "x", "options": {"queryBatching": "transaction"}}, 2.5, "queryBatching"),
    ("aggregate", {"fieldsToAggregate": {"fieldToAggregate": [{"fieldToAggregate": "a"}]}, "options": {"keepMissing": True}}, 1, "keepMissing"),
    ("summarize", {"fieldsToSummarize": {"values": [{"field": "a"}]}, "options": {"skipEmptySplitFields": True}}, 1, "skipEmptySplitFields"),
    ("summarize", {"fieldsToSummarize": {"values": [{"field": "a", "aggregation": "concatenate"}]}, "options": {}}, 1, "separateBy"),
    ("summarize", {"fieldsToSummarize": {"values": [{"field": "a", "aggregation": "concatenate", "includeEmpty": True}]}, "options": {}}, 1, "includeEmpty"),
    ("html", {"operation": "extractHtmlContent", "extractionValues": {"values": [{"key": "a", "cssSelector": "b", "skipSelectors": "i"}]}}, 1.2, "skipSelectors"),
    ("removeDuplicates", {"compare": "selectedFields", "fieldsToCompare": "a", "options": {"removeOtherFields": True}}, 1, "removeOtherFields"),
    ("formTrigger", {"formTitle": "A", "formFields": {"values": [{"fieldLabel": "a", "fieldType": "dropdown", "fieldOptions": {"values": [{"option": f"o{n}"} for n in range(130)]}}]}}, 2.2, "fieldOptions"),
    ("emailSend", {"toEmail": "a@example.com", "options": {"replyTo": "b@example.com"}}, 2.1, "replyTo"),
    ("webhook", {"path": "user/:id"}, 2, "user/:id"), ("compareDatasets", {"mergeByFields": {"values": [{"field1": "a", "field2": "a"}]}}, 2, "Different"),
    ("xml", {}, 1, "#text")])
def test_nothing_that_differs_goes_unsaid(kind, given, version, said):
    _made, notes, _said = one(kind, given, version)
    assert said in notes


def test_a_mail_as_it_came_and_one_taken_apart():
    assert one("emailReadImap", {"format": "raw"}, 2)[0][0] == "code"
    assert one("emailReadImap", {"format": "resolved"}, 2)[0][1]["attachments"] is True and one("emailReadImap", {}, 2)[0][1]["attachments"] is False


def test_a_chat_of_chosen_people_is_open_to_no_others():
    found = [_node("Chat", "telegramTrigger", {"updates": ["message"], "additionalFields": {"userIds": "7, 8"}}), shown("Say", "={{ $json.message.text }}")]
    _steps, _notes, definition = came(found, _links(("Chat", "Say")))
    writes = [{"message": {"text": "Hello", "from": {"id": 8}}}, {"message": {"text": "no", "from": {"id": 9}}}, {"channel_post": {"text": "no"}}]
    _outcome, gave = ran(definition, [{"telegram": update} for update in writes])
    assert gave["Say"]["main"] == [{"text": "Hello"}]


def test_a_place_far_away_is_a_place():
    _name, definition = foreign.convert(_file([_node("Start", "manualTrigger", position=(1.7e308, -1.7e308))], {}))
    assert all(abs(at) < 10**7 for at in definition["nodes"][0]["position"])


# --- what the simplifier found (28. 12.) ------------------------------------------------------------------------------

CHAT = {"message": {"text": "Hello", "from": {"id": 8}}}


def reads(definition, name="Say"):
    [step] = [one for one in definition["nodes"] if one["name"] == name]
    return step["params"]["fields"][0]["value"]


@pytest.mark.parametrize("node", [
    _node("Off", "xml", {"dataPropertyName": "feed"}, disabled=True), _node("Off", "someoneElses", disabled=True), _node("Off", "splitInBatches", {}, 3, disabled=True),
    _node("Off", "compareDatasets", {"mergeByFields": {"values": [{"field1": "id", "field2": "id"}]}}, 2.3, disabled=True)])
def test_a_step_that_is_turned_off_gives_on_what_came(node):
    found = [_node("Chat", "telegramTrigger", {}, 1.2), node, shown("Say", "={{ $json.message.text }}")]
    _steps, _notes, definition = came(found, _links(("Chat", "Off"), ("Off", "Say")))
    _outcome, gave = ran(definition, [{"telegram": CHAT}])
    assert reads(definition) == "{{ json.telegram.message.text|text(none) }}" and gave["Say"]["main"] == [{"text": "Hello"}]


@pytest.mark.parametrize("merge", [{"mode": "combine", "combineBy": "combineByPosition"}, {"mode": "combine", "mergeByFields": {"values": [{"field1": "id", "field2": "id"}]}}])
def test_two_items_made_one_keep_both_their_places(merge):
    """Fields of the Chat's item stay where they were; what the other side has too is said to be checked."""
    form = {"formTitle": "A", "formFields": {"values": [{"fieldLabel": "City name"}, {"fieldLabel": "id"}]}}
    found = [_node("Form", "formTrigger", form, 2.2), _node("Row", "set", {"assignments": {"assignments": [{"name": "id", "value": "1"}, {"name": "total", "value": 5}]}}, 3.4),
             _node("Both", "merge", merge, 3), shown("Say", '={{ $json["City name"] }} {{ $json.total }}')]
    links = {"Form": {"main": [[{"node": "Row", "type": "main", "index": 0}, {"node": "Both", "type": "main", "index": 0}]]},
             "Row": {"main": [[{"node": "Both", "type": "main", "index": 1}]]}, **_links(("Both", "Say"))}
    _steps, notes, definition = came(found, links)
    _outcome, gave = ran(definition, [{"city_name": "Brno", "id": "1"}])
    assert gave["Say"]["main"] == [{"text": "Brno 5"}] and "City name" in notes["Say"] and "total" not in notes["Say"]


def test_a_loop_read_by_its_name_gives_its_batch_inside_it_and_its_done_behind_it():
    found = [_node("Start", "manualTrigger"), _node("Feed", "xml", {"dataPropertyName": "feed"}), _node("Each", "splitInBatches", {}, 3),
             shown("In it", "={{ $('Each').item.json.rss.channel.title }}"), shown("Behind it", "={{ $('Each').first().json.text }}")]
    links = {**_links(("Start", "Feed"), ("Feed", "Each"), ("In it", "Each")),
             "Each": {"main": [[{"node": "Behind it", "type": "main", "index": 0}], [{"node": "In it", "type": "main", "index": 0}]]}}
    _steps, _notes, definition = came(found, links)
    _outcome, gave = ran(definition, [{"feed": Shop.ANSWERS["/feed"]}])
    assert gave["In it"]["main"] == [{"text": "News"}] and gave["Behind it"]["main"] == [{"text": "News"}]


def test_of_loops_in_loops_only_the_connection_that_cannot_be_is_left_out():
    """The step of the inner loop also leads to the outer one: that alone goes, whatever order the file has them in."""
    names = ["Start", "Outer", "Inner", "Step", "After"]
    nodes = {"Start": _node("Start", "manualTrigger"), "Outer": _node("Outer", "splitInBatches", {}, 3), "Inner": _node("Inner", "splitInBatches", {}, 3),
             "Step": _node("Step", "noOp"), "After": _node("After", "noOp")}

    def to(*targets):
        return [{"node": target, "type": "main", "index": 0} for target in targets]

    links = {"Start": {"main": [to("Outer")]}, "Outer": {"main": [[], to("Inner")]}, "Inner": {"main": [to("After"), to("Step")]}, "Step": {"main": [to("Inner", "Outer")]},
             "After": {"main": [to("Outer")]}}
    for order in (names, names[::-1], ["Start", "Inner", "Outer", "After", "Step"]):
        _steps, notes, definition = came([nodes[name] for name in order], links)
        ids = {step["id"]: step["name"] for step in definition["nodes"]}
        assert {(ids[edge["from"]], edge["output"], ids[edge["to"]], edge["input"]) for edge in definition["edges"]} == {
            ("Start", "main", "Outer", "main"), ("Outer", "batch", "Inner", "main"), ("Inner", "batch", "Step", "main"), ("Step", "main", "Inner", "back"),
            ("Inner", "done", "After", "main"), ("After", "main", "Outer", "back")}, order
        assert list(notes) == ["Step"]


@pytest.mark.parametrize("people", [",", " , ", "={{ $vars.people }}"])
def test_a_chat_of_people_nobody_knows_is_no_start(people):
    steps, notes, _definition = came([_node("Chat", "telegramTrigger", {"additionalFields": {"userIds": people}}, 1.2)], {})
    assert steps["Chat"]["type"] == "code" and "userIds" in notes["Chat"]


@pytest.mark.parametrize(("kind", "given", "version"), [
    ("scheduleTrigger", {"rule": {"interval": [{}]}}, 1.2), ("webhook", {"path": "a"}, 2), ("formTrigger", {"formTitle": "A"}, 2.2), ("telegramTrigger", {}, 1.2)])
def test_a_start_that_was_turned_off_does_not_come_on(kind, given, version):
    steps, notes, definition = came([_node("Off", kind, given, version, disabled=True), _node("On", kind, given, version)], {})
    assert steps["Off"]["type"] == "code" and steps["Off"]["settings"] == {"disabled": True} and kind in notes["Off"] and steps["On"]["type"] != "code"


def test_a_name_given_by_an_expression_is_worked_out(shop):
    name = {"name": "={{ $json.key }}", "value": "x", "type": "string"}
    found = [_node("Start", "manualTrigger"), _node("Say", "set", {"assignments": {"assignments": [name]}, "options": {}}, 3.4),
             _node("Call", "httpRequest", {"url": f"http://{shop}/one", "sendHeaders": True, "headerParameters": {"parameters": [name]}, "sendQuery": True,
                                           "queryParameters": {"parameters": [name]}, "sendBody": True, "bodyParameters": {"parameters": [name]}, "method": "POST"}, 4.2),
             _node("Form", "httpRequest", {"url": f"http://{shop}/one", "sendBody": True, "contentType": "form-urlencoded", "bodyParameters": {"parameters": [name]}, "method": "POST"}, 4.2)]
    steps, notes, definition = came(found, _links(("Start", "Say")))
    _outcome, gave = ran(definition, [{"key": "colour"}])
    assert gave["Say"]["main"] == [{"colour": "x"}]
    assert all(steps[name]["type"] == "code" and "without its body" in notes[name] for name in ("Call", "Form"))  # no name in a body is worked out here
    del found[2]["parameters"]["sendBody"]
    made = came(found, _links(("Start", "Say")))[0]["Call"]["params"]
    assert made["headers"] == made["query"] == [{"name": "{{ json.key }}", "value": "x"}]
    call = _node("Call", "httpRequest", {"url": "https://a.example.com/", "sendBody": True, "specifyBody": "json", "jsonBody": "={ \"a\": [{ \"{{ $json.key }}\": 1 }] }", "method": "POST"}, 4.2)
    assert "without its body" in came([call], {})[1]["Call"]


@pytest.mark.parametrize("given", [
    {"url": "https://a.example.com/x?api_key=TYPED&b=1"}, {"jsonBody": "{\"password\": \"TYPED\", \"kept\": 1}"}, {"jsonBody": "={ 'token': 'TYPED', kept: {{ $json.kept }} }"},
    {"url": "https://bob:TYPED@a.example.com/kept"}, {"text": "Authorization: Bearer TYPED\nkept"}, {"query": "password=TYPED kept"}])
def test_a_secret_typed_inside_a_text_never_stands_in_a_note(given):
    _made, notes, _said = one("someoneElses", given)
    assert "TYPED" not in notes and list(given)[0] in notes and ("kept" in notes or "b=1" in notes)


@pytest.mark.parametrize(("given", "left"), [
    ({"url": "https://a.example.com/", "sendBody": True, "specifyBody": "json", "jsonBody": "{\"password\": \"TYPED\", \"n\": 5}", "method": "POST"}, '"n": 5'),
    ({"url": "https://bob:TYPED@a.example.com/x"}, "https://a.example.com/x"), ({"url": "=https://{{ $json.user }}:TYPED@a.example.com/x"}, "https://a.example.com/x")])
def test_a_secret_typed_inside_a_text_goes_out_of_the_call(given, left):
    (kind, params), notes, _said = one("httpRequest", given, 4.2)
    assert kind == "httpRequest" and "TYPED" not in json.dumps(params) + notes and left in json.dumps(params).replace('\\"', '"') and "password was typed" in notes


def test_a_body_that_is_no_json_is_refused_as_there():
    """n8n says so when it runs; here the call went out with a text in place of an object."""
    made, notes, _said = one("httpRequest", {"url": "https://a.example.com/", "sendBody": True, "specifyBody": "json", "jsonBody": '{"password": "TYPED", "n": 5,}', "method": "POST"}, 4.2)
    assert made[0] == "code" and "without its body" in notes and "TYPED" not in notes


@pytest.mark.parametrize("field", ["E-mail", "Price, CZK"])  # a name with a comma is one name (plan 95)
def test_a_step_that_cannot_pair_still_says_what_was_said_of_it(field):
    form = _node("Form", "formTrigger", {"formTitle": "A", "formFields": {"values": [{"fieldLabel": field}]}}, 2.2)
    rows = _node("Rows", "postgres", {"operation": "executeQuery", "query": "SELECT 1"}, 2.5)
    pair = _node("Pair", "compareDatasets", {"mergeByFields": {"values": [{"field1": field, "field2": field}]}}, 2.3, alwaysOutputData=True)
    links = {"Form": {"main": [[{"node": "Rows", "type": "main", "index": 0}, {"node": "Pair", "type": "main", "index": 0}]]},
             "Rows": {"main": [[{"node": "Pair", "type": "main", "index": 1}]]}, "Pair": {"main": [[{"node": "Rows", "type": "main", "index": 0}]]}}
    steps, notes, _definition = came([form, rows, pair], links)
    assert steps["Pair"]["type"] == "code" and "“Rows”" in notes["Pair"] and "alwaysOutputData" in notes["Pair"]


def test_blanks_of_a_web_page_and_joined_pictures_stay_in_a_note():
    text = "10 000 Kč 👩‍💻  ok\x07"
    found = [_node("Form", "formTrigger", {"formTitle": "A", "formFields": {"values": [{"fieldLabel": "First name"}]}}, 2.2, notes=text)]
    steps, _notes, definition = came(found, {})
    assert definition["notes"][-1]["text"] == "10 000 Kč 👩‍💻  ok"
    assert steps["Form"]["params"]["fields"][0]["label"] == "First name" and steps["Form"]["params"]["fields"][0]["name"] == "first_name"


@pytest.mark.parametrize("count", [19, 20, 60])
def test_many_loops_with_their_done_in_their_batch_come_through(count):
    found, links = [_node("Start", "manualTrigger")], {"Start": {"main": [[]]}}
    for number in range(count):
        found += [_node(f"L{number}", "splitInBatches", {}, 3), _node(f"S{number}", "noOp")]
        step = [{"node": f"S{number}", "type": "main", "index": 0}]
        links["Start"]["main"][0].append({"node": f"L{number}", "type": "main", "index": 0})
        links |= {f"L{number}": {"main": [step, step]}, **_links((f"S{number}", f"L{number}"))}
    _steps, notes, _definition = came(found, links)
    assert len([name for name in notes if name.startswith("L")]) == count


def test_an_answer_s_code_no_step_here_takes_is_said():
    made, notes, _said = one("respondToWebhook", {"options": {"responseCode": 102}}, 1.1)
    assert made[1]["code"] == 200 and "responseCode: 102" in notes
