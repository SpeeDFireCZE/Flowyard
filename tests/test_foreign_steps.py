# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 89 (the owner, 27. 12. 2026): more nodes of n8n that have a step here, and what the step behind reads of them. The
files are written for these tests (clean room: no file of anybody else)."""
from __future__ import annotations

import hashlib
import json

import pytest

from flowyard import definitions, foreign, nodes
from flowyard.engine import walk
from tests._engine import context
from tests.test_foreign_import import _file, _links, _node


def came(kind, parameters=None, version=1, *, reads=None, after_chat=False):
    """(the steps made of one node, the texts of the notes, what a message behind it reads for `reads`); `after_chat`: it
    stands behind a start whose item holds n8n's under "telegram"."""
    found = [_node("Start", "manualTrigger"), _node("Call", "telegramTrigger", {}, 1.2),
             _node("The node", kind, parameters, version),
             _node("Say", "telegram", {"chatId": "1", "text": reads or "x", "additionalFields": {}}, 1.2)]
    links = _links(("Call", "The node"), ("The node", "Say")) if after_chat else _links(("The node", "Say"))
    _name, definition = foreign.convert(_file(found, links))
    assert not definitions.check(definition, full=False)[0], definition
    made = [step for step in definition["nodes"] if step["name"] not in ("Start", "Call", "Say")]
    [said] = [step["params"]["text"] for step in definition["nodes"] if step["name"] == "Say"]
    return made, " ".join(note["text"] for note in definition["notes"]), said


def one(kind, parameters=None, version=1, **more):
    [step], notes, said = came(kind, parameters, version, **more)
    return (step["type"], step["params"]), notes, said


# --- the steps of data ------------------------------------------------------------------------------------------------

def test_sort_and_what_it_gives_on():
    made, notes, said = one("sort", {"sortFieldsUi": {"sortField": [{"fieldName": "total", "order": "descending"}, {"fieldName": "customer.name"}]},
                                     "options": {}}, after_chat=True, reads="={{ $json.total }}")
    assert made == ("sort", {"order": [{"field": "telegram.total", "direction": "desc"}, {"field": "telegram.customer.name", "direction": "asc"}]})
    assert said == "{{ json.telegram.total }}" and not notes
    for kind in ("random", "code"):
        assert one("sort", {"type": kind, "code": "return 1"})[0][0] == "code"


def test_duplicates_of_the_items_that_came():
    assert one("removeDuplicates", {"options": {}})[0] == ("removeDuplicates", {"compare": "all"})
    for chosen in ("id, customer.email", {"fields": [{"fieldName": "id"}, {"fieldName": "customer.email"}]}):
        made, _notes, said = one("removeDuplicates", {"compare": "selectedFields", "fieldsToCompare": chosen, "options": {"removeOtherFields": True}},
                                 after_chat=True, reads="={{ $json.id }}")
        assert made == ("removeDuplicates", {"compare": "fields", "fields": "telegram.id, telegram.customer.email"}) and said == "{{ json.telegram.id }}"
    chosen = {"fields": [{"fieldName": "id"}, {"fieldName": "Price, CZK"}]}  # a name with a comma is one name (plan 95)
    assert one("removeDuplicates", {"compare": "selectedFields", "fieldsToCompare": chosen}, after_chat=True)[0][1]["fields"] == 'telegram.id, "telegram.Price, CZK"'
    made, notes, _said = one("removeDuplicates", {"compare": "allFieldsExcept", "fieldsToExclude": "seen"})
    assert made == ("removeDuplicates", {"compare": "all"}) and "allFieldsExcept" in notes
    assert one("removeDuplicates", {"operation": "removeItemsSeenInPreviousExecutions"}, 2)[0][0] == "code"


def test_renamed_fields_are_read_by_their_new_names():
    made, notes, said = one("renameKeys", {"keys": {"key": [{"currentKey": "user.mail", "newKey": "email"}]}, "additionalOptions": {}},
                            after_chat=True, reads="={{ $json.email }} {{ $json.id }}")
    assert made == ("renameKeys", {"pairs": [{"name": "telegram.user.mail", "value": "email"}]}) and not notes
    assert said == "{{ json.email }} {{ json.telegram.id }}"


def test_items_put_into_one():
    made, notes, said = one("aggregate", {"aggregate": "aggregateAllItemData", "options": {}}, reads="={{ $json.data.length }}")
    assert made == ("aggregate", {"mode": "items", "name": "data"}) and said == "{{ json.data|length }}" and not notes
    fields = {"fieldToAggregate": [{"fieldToAggregate": "customer.id", "renameField": True, "outputFieldName": "ids"}, {"fieldToAggregate": "total"},
                                   {"fieldToAggregate": "customer.name"}]}
    made, notes, said = one("aggregate", {"fieldsToAggregate": fields, "options": {"mergeLists": True}},
                            reads="={{ $json.ids }} {{ $json.total }} {{ $json.name }}")
    assert made == ("aggregate", {"mode": "fields", "fields": "customer.id, total, customer.name"}) and "options.mergeLists" in notes
    assert said == '{{ json["customer.id"] }} {{ json.total }} {{ json["customer.name"] }}'
    _made, _notes, said = one("aggregate", {"fieldsToAggregate": fields}, after_chat=True, reads="={{ $json.ids }} {{ $json.total }}")
    assert said == '{{ json["telegram.customer.id"] }} {{ json["telegram.total"] }}'


def test_sums_by_groups():
    values = {"fieldsToSummarize": {"values": [{"aggregation": "sum", "field": "total"}, {"field": "id"}, {"aggregation": "concatenate", "field": "name"},
                                               {"aggregation": "countUnique", "field": "id"}]}, "fieldsToSplitBy": "country, city", "options": {}}
    reads = "={{ $json.sum_total }} {{ $json.count_id }} {{ $json.concatenated_name }} {{ $json.country }}"
    made, notes, said = one("summarize", values, reads=reads)
    assert made == ("summarize", {"group_by": "country, city", "sums": [
        {"operation": "sum", "field": "total"}, {"operation": "count", "field": "id"}, {"operation": "join", "field": "name"}]})
    assert said == "{{ json.sum_total }} {{ json.count_id }} {{ json.join_name }} {{ json.country }}" and "countUnique: id" in notes
    made, _notes, said = one("summarize", values, after_chat=True, reads=reads)
    assert made[1]["group_by"] == "telegram.country, telegram.city" and made[1]["sums"][0] == {"operation": "sum", "field": "telegram.total"}
    assert said == '{{ json["sum_telegram.total"] }} {{ json["count_telegram.id"] }} {{ json["join_telegram.name"] }} {{ json["telegram.country"] }}'
    assert one("summarize", {"fieldsToSummarize": {"values": [{"aggregation": "append", "field": "a"}]}})[0][0] == "code"


@pytest.mark.parametrize(("version", "parameters", "made", "reads", "said"), [
    (2, {"options": {}}, {"operation": "now", "pattern": "", "into": "currentDate"}, "currentDate", "currentDate"),
    (2, {"includeTime": False, "outputFieldName": "today"}, {"operation": "now", "pattern": "YYYY-MM-DD", "into": "today"}, "today", "today"),
    (2, {"operation": "addToDate", "magnitude": "={{ $json.day }}", "timeUnit": "weeks", "duration": 2},
     {"operation": "add", "value": "{{ json.day }}", "amount": 2, "unit": "weeks", "pattern": "", "into": "newDate"}, "newDate", "newDate"),
    (2, {"operation": "subtractFromDate", "magnitude": "2026-01-31", "timeUnit": "quarter", "duration": 1, "outputFieldName": "then"},
     {"operation": "subtract", "value": "2026-01-31", "amount": 3, "unit": "months", "pattern": "", "into": "then"}, "then", "then"),
    (2, {"operation": "formatDate", "date": "={{ $json.day }}", "format": "custom", "customFormat": "dd.MM.yyyy HH:mm"},
     {"operation": "format", "value": "{{ json.day }}", "pattern": "DD.MM.YYYY HH:mm", "into": "formattedDate"}, "formattedDate", "formattedDate"),
    (2, {"operation": "getTimeBetweenDates", "startDate": "={{ $json.a }}", "endDate": "={{ $json.b }}", "units": ["hour"]},
     {"operation": "difference", "value": "{{ json.a }}", "second": "{{ json.b }}", "unit": "hours", "into": "timeDifference"},
     "timeDifference.hours", "timeDifference"),
    (1, {"value": "={{ $json.day }}", "toFormat": "MM/DD/YYYY", "options": {}},
     {"operation": "format", "value": "{{ json.day }}", "pattern": "MM/DD/YYYY", "into": "data"}, "data", "data"),
    (1, {"action": "calculate", "value": "={{ $json.day }}", "operation": "subtract", "duration": 7, "dataPropertyName": "before"},
     {"operation": "subtract", "value": "{{ json.day }}", "amount": 7, "unit": "days", "pattern": "", "into": "before"}, "before", "before")])
def test_dates(version, parameters, made, reads, said):
    found, notes, read = one("dateTime", parameters, version, reads="={{ $json." + reads + " }}")
    assert found == ("dateTime", made) and not notes and read == "{{ json." + said + " }}"


def test_a_date_s_pattern_no_step_here_writes_is_said():
    for version, given in ((2, {"operation": "formatDate", "date": "x", "format": "custom", "customFormat": "d. LLLL yyyy"}),
                           (1, {"value": "x", "custom": True, "toFormat": "dddd, MMM D"})):
        (kind, params), notes, _said = one("dateTime", given, version)
        assert kind == "dateTime" and params["pattern"] == "" and (given.get("customFormat") or given["toFormat"]) in notes
    for operation in ("roundDate", "extractDate"):
        assert one("dateTime", {"operation": operation}, 2)[0][0] == "code"
    assert one("dateTime", {"operation": "getTimeBetweenDates", "units": ["day", "hour"]}, 2)[0][0] == "code"


def test_how_much_a_date_moves():
    def amount(given):
        kind, params = one("dateTime", {"operation": "addToDate", "magnitude": "x", "timeUnit": "days", "duration": given}, 2)[0]
        return params["amount"] if kind == "dateTime" else None

    assert [amount(given) for given in (7, "7", 1.5)] == [7, 7, 1.5]
    assert [amount(given) for given in ("a week", {"a": 1}, float("inf"), "={{ }}")] == [None] * 4
    assert amount("={{ $json.days }}") == "{{ json.days }}"  # the step took a number alone until plan 96


def test_the_older_calls_and_their_answers():
    say = _shown("Say", "={{ $json.data }} {{ $binary.doc.fileName }}")
    for given, read in (({}, "{{ json.data }} {{ binary.doc.name }}"), ({"responseFormat": "string"}, "{{ json.data }} {{ binary.doc.name }}"),
                        ({"responseFormat": "file", "dataPropertyName": "doc"}, "{{ json.data }} {{ binary.file.name }}")):
        call = _node("Call", "httpRequest", {"url": "https://a.example.com/", **given}, 1)
        steps = foreign.convert(_file([call, say], _links(("Call", "Say"))))[1]["nodes"]
        assert steps[1]["params"]["fields"][0]["value"] == read


def test_two_inputs_compared():
    found = [_node("A", "manualTrigger"), _node("B", "manualTrigger"),
             _node("Compare", "compareDatasets", {"mergeByFields": {"values": [{"field1": "id", "field2": "id"}]}, "options": {"skipFields": "seen"}}, 2.3),
             *(_node(name, "noOp") for name in ("Only A", "Same", "Different", "Only B"))]
    links = {"A": {"main": [[{"node": "Compare", "type": "main", "index": 0}]]}, "B": {"main": [[{"node": "Compare", "type": "main", "index": 1}]]},
             "Compare": {"main": [[{"node": name, "type": "main", "index": 0}] for name in ("Only A", "Same", "Different", "Only B")]}}
    _name, definition = foreign.convert(_file(found, links))
    ids = {step["name"]: step["id"] for step in definition["nodes"]}
    step = next(step for step in definition["nodes"] if step["name"] == "Compare")
    assert (step["type"], step["params"]) == ("compare", {"keys": "id"}) and "options.skipFields" in definition["notes"][0]["text"]
    assert {(edge["from"], edge["output"], edge["to"], edge["input"]) for edge in definition["edges"]} == {
        (ids["A"], "main", ids["Compare"], "a"), (ids["B"], "main", ids["Compare"], "b"), (ids["Compare"], "only_a", ids["Only A"], "main"),
        (ids["Compare"], "same", ids["Same"], "main"), (ids["Compare"], "different", ids["Different"], "main"),
        (ids["Compare"], "only_b", ids["Only B"], "main")}
    assert one("compareDatasets", {"mergeByFields": {"values": [{"field1": "id", "field2": "number"}]}}, 2.3)[0][0] == "code"


def test_xml_is_read_under_its_field():
    made, notes, said = one("xml", {"options": {}}, after_chat=True, reads="={{ $json.rss.channel.title }}")
    assert made == ("xml", {"mode": "to_json", "field": "telegram.data", "into": "xml", "names": "written"})
    assert said == "{{ json.xml.rss.channel.title }}" and "@" in notes  # an attribute has another name
    assert one("xml", {"mode": "jsonToxml"})[0][0] == "code"


def test_values_out_of_html():
    rows = [{"key": "title", "cssSelector": "h1"}, {"key": "price", "cssSelector": ".price"}]
    made, notes, said = one("html", {"operation": "extractHtmlContent", "dataPropertyName": "page", "extractionValues": {"values": rows},
                                     "options": {"trimValues": True}}, 1.2, after_chat=True, reads="={{ $json.title }}")
    assert made == ("html", {"field": "telegram.page", "pairs": [{"name": "title", "value": "h1"}, {"name": "price", "value": ".price"}],
                             "return": "text", "all": False}) and said == "{{ json.title }}" and not notes
    # a text and an attribute are two steps here, one behind the other
    rows = [{"key": "title", "cssSelector": "h1"}, {"key": "links", "cssSelector": "a", "returnValue": "attribute", "attribute": "href", "returnArray": True}]
    steps, notes, said = came("htmlExtract", {"extractionValues": {"values": rows}, "options": {}}, reads="={{ $json.links[0] }} {{ $('The node').item.json.title }}")
    assert [(step["name"], step["params"]) for step in steps] == [
        ("The node", {"field": "data", "pairs": [{"name": "title", "value": "h1"}], "return": "text", "all": False}),
        ("The node 2", {"field": "data", "pairs": [{"name": "links", "value": "a"}], "return": "attribute", "attribute": "href", "all": True})]
    assert said == '{{ json.links[0] }} {{ origin["The node 2"].title }}' and not notes
    assert one("html", {"operation": "extractHtmlContent", "sourceData": "binary", "extractionValues": {"values": rows}}, 1.2)[0][0] == "code"
    assert one("html", {"operation": "convertToHtmlTable"}, 1.2)[0][0] == "code"


def test_a_page_written_as_a_template():
    made, _notes, said = one("html", {"html": "=<h1>{{ $json.title }}</h1>"}, 1.2, after_chat=True, reads="={{ $json.html }}")
    assert made == ("set", {"fields": [{"name": "html", "value": "<h1>{{ json.telegram.title }}</h1>"}], "keep_others": False}) and said == "{{ json.html }}"


def test_markdown_of_a_field_and_of_a_text():
    made, notes, said = one("markdown", {"mode": "markdownToHtml", "markdown": "={{ $json.notes.text }}", "destinationKey": "page", "options": {}},
                            after_chat=True, reads="={{ $json.page }}")
    assert made == ("markdown", {"mode": "to_html", "field": "telegram.notes.text", "into": "page"}) and said == "{{ json.page }}" and not notes
    steps, _notes, said = came("markdown", {"html": "=<p>{{ $json.a }}</p>"}, reads="={{ $json.data }}")
    assert [(step["type"], step["params"]) for step in steps] == [
        ("set", {"fields": [{"name": "data", "value": "<p>{{ json.a }}</p>"}], "keep_others": True}),
        ("markdown", {"mode": "to_markdown", "field": "data", "into": "data"})]
    assert said == "{{ json.data }}"


def test_cryptography_and_no_secret_of_it():
    made, _notes, said = one("crypto", {"type": "SHA256", "value": "={{ $json.a }}", "dataPropertyName": "sum", "encoding": "base64"}, reads="={{ $json.sum }}")
    assert made == ("crypto", {"operation": "hash", "algorithm": "sha256", "value": "{{ json.a }}", "encoding": "base64", "into": "sum"})
    assert said == "{{ json.sum }}"
    assert one("crypto", {"value": "x"})[0][1]["algorithm"] == "md5"
    made, notes, _said = one("crypto", {"action": "hmac", "type": "SHA1", "value": "x", "secret": "typed-secret-of-a-test"})
    assert made[1] == {"operation": "hmac", "algorithm": "sha1", "value": "x", "encoding": "hex", "into": "data"}
    assert "typed-secret-of-a-test" not in notes and "Secret" in notes
    assert one("crypto", {"action": "generate"})[0] == ("crypto", {"operation": "uuid", "into": "data"})
    made, notes, _said = one("crypto", {"action": "generate", "encodingType": "hex", "stringLength": 12, "dataPropertyName": "id"})
    assert made == ("crypto", {"operation": "random", "length": 12, "into": "id"}) and "hex" in notes
    for given in ({"action": "hash", "type": "SHA3-256"}, {"action": "sign"}, {"binaryData": True}):
        placeholder, notes, _said = one("crypto", {**given, "secret": "typed-secret-of-a-test"})
        assert placeholder[0] == "code" and "typed-secret-of-a-test" not in notes


@pytest.mark.parametrize(("parameters", "made"), [
    ({"fieldToSplitOut": "lines", "options": {}}, ("splitOut", {"field": "lines", "keep_other": False})),
    ({"operation": "limit", "maxItems": 3}, ("limit", {"count": 3, "keep": "first"})),
    ({"operation": "sort", "sortFieldsUi": {"sortField": [{"fieldName": "a"}]}}, ("sort", {"order": [{"field": "a", "direction": "asc"}]})),
    ({"operation": "removeDuplicates"}, ("removeDuplicates", {"compare": "all"})),
    ({"operation": "concatenateItems", "aggregate": "aggregateAllItemData"}, ("aggregate", {"mode": "items", "name": "data"})),
    ({"operation": "summarize", "fieldsToSummarize": {"values": [{"field": "a"}]}}, ("summarize", {"group_by": "", "sums": [{"operation": "count", "field": "a"}]}))])
def test_the_old_node_of_lists_is_the_step_of_its_operation(parameters, made):
    assert one("itemLists", parameters, 3)[0] == made


def test_each_of_these_nodes_has_a_mapper_and_its_step_is_there():
    """That what a mapper writes fits the parameters of the step, came() checks of every node here."""
    assert set(foreign.MAPPERS) >= {
        "sort", "removeDuplicates", "renameKeys", "aggregate", "summarize", "dateTime", "compareDatasets", "xml", "html", "htmlExtract", "markdown",
        "crypto", "itemLists"}
    assert set(nodes.REGISTRY) >= {"sort", "summarize", "compare"}


# --- a converted workflow run, not only looked at ---------------------------------------------------------------------

def ran(found, links, items):
    """What each step of the converted workflow gave, by its name."""
    _name, definition = foreign.convert(_file(found, links))
    records = []
    outcome = walk.run(definition, start_node_id="n1", first_items=[{"json": one} for one in items], context=context(), on_step=records.append)
    assert outcome.status == "success", [(record.node_name, record.error) for record in records if record.error]
    names = {step["id"]: step["name"] for step in definition["nodes"]}
    return {names[record.node_id]: [item["json"] for item in record.outputs["main"]] for record in records if "main" in record.outputs}


def _shown(name, text):
    return _node(name, "set", {"assignments": {"assignments": [{"name": "text", "value": text, "type": "string"}]}, "options": {}}, 3.4)


def test_orders_sorted_dated_and_summed_are_read_by_n8n_s_names():
    found = [
        _node("Start", "manualTrigger"), _node("Lines", "splitOut", {"fieldToSplitOut": "lines", "options": {}}),
        _node("Names", "renameKeys", {"keys": {"key": [{"currentKey": "price", "newKey": "cost"}]}, "additionalOptions": {}}),
        _node("Dear first", "sort", {"sortFieldsUi": {"sortField": [{"fieldName": "cost", "order": "descending"}]}, "options": {}}),
        _node("Once", "removeDuplicates", {"compare": "selectedFields", "fieldsToCompare": "name", "options": {}}),
        _node("Day", "dateTime", {"operation": "formatDate", "date": "={{ $json.day }}", "format": "custom", "customFormat": "dd.MM.yyyy", "options": {"includeInputFields": True}}, 2),
        _node("Later", "dateTime", {"operation": "addToDate", "magnitude": "={{ $json.day }}", "timeUnit": "months", "duration": 1, "options": {"includeInputFields": True}}, 2),
        _node("Mark", "crypto", {"type": "SHA256", "value": "={{ $json.name }}", "dataPropertyName": "mark"}),
        _node("Sums", "summarize", {"fieldsToSummarize": {"values": [{"aggregation": "sum", "field": "cost"}, {"aggregation": "concatenate", "field": "name"}]},
                                    "fieldsToSplitBy": "formattedDate", "options": {}}),
        _shown("Say", "={{ $json.formattedDate }}: {{ $json.sum_cost }} {{ $json.concatenated_name }}; first {{ $('Mark').first().json.newDate }}"),
        _node("All", "aggregate", {"fieldsToAggregate": {"fieldToAggregate": [{"fieldToAggregate": "text", "renameField": True, "outputFieldName": "said"}]}, "options": {}}),
        _shown("End", "={{ $json.said.length }}")]
    names = [one["name"] for one in found]
    lines = [{"name": "pen", "price": 2, "day": "2026-01-31"}, {"name": "book", "price": 10, "day": "2026-01-31"}, {"name": "pen", "price": 1, "day": "2026-01-31"},
             {"name": "ink", "price": 5, "day": "2026-02-01"}]
    gave = ran(found, _links(*zip(names, names[1:])), [{"lines": lines}])
    assert [row["name"] for row in gave["Once"]] == ["book", "ink", "pen"] and gave["Mark"][0]["mark"] == hashlib.sha256(b"book").hexdigest()
    assert [row["text"] for row in gave["Say"]] == [f"{one}; first 2026-02-28T00:00:00+00:00" for one in ("31.01.2026: 12 book, pen", "01.02.2026: 5 ink")]
    assert gave["End"] == [{"text": "2"}]


def test_a_page_a_feed_and_a_text_are_read_by_n8n_s_names():
    page = '<h1>Books</h1><a href="/a">A</a><a href="/b">B</a>'
    found = [
        _node("Start", "manualTrigger"),
        _node("Read", "html", {"operation": "extractHtmlContent", "dataPropertyName": "page", "extractionValues": {"values": [
            {"key": "title", "cssSelector": "h1"}, {"key": "links", "cssSelector": "a", "returnValue": "attribute", "attribute": "href", "returnArray": True}]}, "options": {}}, 1.2),
        _shown("Say", "={{ $json.title }} {{ $json.links.length }} {{ $json.links[1] }}"),
        _node("Feed", "xml", {"dataPropertyName": "feed", "options": {}}), _shown("Say the feed", "={{ $json.rss.channel.title }}"),
        _node("Text", "markdown", {"mode": "markdownToHtml", "markdown": "=# {{ $json.name }}", "options": {}}), _shown("Say the text", "={{ $json.data }}")]
    links = _links(("Start", "Read"), ("Read", "Say"), ("Start", "Feed"), ("Feed", "Say the feed"), ("Start", "Text"), ("Text", "Say the text"))
    gave = ran(found, links, [{"page": page, "feed": "<rss><channel><title>News</title></channel></rss>", "name": "Hello"}])
    assert gave["Say"] == [{"text": "Books 2 /b"}] and gave["Say the feed"] == [{"text": "News"}]
    assert gave["Say the text"][0]["text"].strip() == "<h1>Hello</h1>"


# --- found by the simplifier and in the review ------------------------------------------------------------------------

def _behind_a_call(options, *found, links=()):
    """What the steps behind an HTTP Request with these options became, by their names."""
    call = _node("Call", "httpRequest", {"url": "https://a.example.com/", "options": options}, 4.2)
    names = ["Call", *(one["name"] for one in found)]
    _name, definition = foreign.convert(_file([call, *found], _links(*(links or zip(names, names[1:])))))
    return {step["name"]: step["params"] for step in definition["nodes"]}, " ".join(note["text"] for note in definition["notes"])


def _answer(**values):
    return {"response": {"response": values}}


def test_a_page_that_was_called_is_the_answer_itself():
    """n8n has a text under a field, "data" unless it is named; so is it here, but always as "data"."""
    say = _shown("Say", "={{ $json.data }}")
    made, _notes = _behind_a_call(_answer(responseFormat="text"), say)
    assert made["Say"]["fields"][0]["value"] == "{{ json.data|text(none) }}"
    made, _notes = _behind_a_call(_answer(responseFormat="text", outputPropertyName="page"), _shown("Say", "={{ $json.page }}"))
    assert made["Say"]["fields"][0]["value"] == "{{ json.data|text(none) }}"
    rows = {"extractionValues": {"values": [{"key": "title", "cssSelector": "h1"}]}, "options": {}}
    for options, field in (({}, "data"), (_answer(responseFormat="text"), "data"), (_answer(responseFormat="json"), "data"),
                           (_answer(fullResponse=True), "body"), (_answer(responseFormat="text", fullResponse=True), "body")):
        made, _notes = _behind_a_call(options, _node("Read", "html", {"operation": "extractHtmlContent", **rows}, 1.2))
        assert made["Read"]["field"] == field
        assert _behind_a_call(options, _node("Read", "xml", {"options": {}}))[0]["Read"]["field"] == field
        assert _behind_a_call(options, _node("Read", "markdown", {"html": "={{ $json.data }}"}))[0]["Read"]["field"] == field
    assert _behind_a_call({}, _node("Read", "html", {"operation": "extractHtmlContent", "dataPropertyName": "page", **rows}, 1.2))[0]["Read"]["field"] == "page"


def test_the_file_of_an_answer_whatever_its_name_is():
    say = _shown("Say", '={{ $binary["x-cert"].fileName }}')
    made, _notes = _behind_a_call(_answer(responseFormat="file", outputPropertyName="x-cert"), say)
    assert made["Say"]["fields"][0]["value"] == "{{ binary.file.name|text(none) }}"
    for odd in (5, ["a"], None):
        assert _behind_a_call(_answer(responseFormat="file", outputPropertyName=odd), say)[0]["Call"]["response"] == "file"


def test_a_field_put_beside_others_hides_none_of_them():
    adds = {"assignments": {"assignments": [{"name": "customer.vip", "value": True, "type": "boolean"}]}, "includeOtherFields": True, "options": {}}
    found = [_node("Chat", "telegramTrigger", {}, 1.2), _node("Add", "set", adds, 3.4), _shown("Say", "={{ $json.customer.vip }} {{ $json.customer.name }}")]
    _name, definition = foreign.convert(_file(found, _links(("Chat", "Add"), ("Add", "Say"))))
    assert definition["nodes"][2]["params"]["fields"][0]["value"] == "{{ json.customer.vip }} {{ json.telegram.customer.name }}"


def test_elements_with_the_other_fields_kept_are_to_be_checked():
    _made, notes, _said = one("splitOut", {"fieldToSplitOut": "lines", "include": "allOtherFields", "options": {}})
    assert "check" in notes
    assert not one("splitOut", {"fieldToSplitOut": "lines", "options": {}})[1]


def test_names_given_by_an_expression_are_flowyard_s():
    name = "={{ $json.x }}"
    for kind, parameters, version in (
            ("sort", {"sortFieldsUi": {"sortField": [{"fieldName": name}]}}, 1), ("removeDuplicates", {"compare": "selectedFields", "fieldsToCompare": name}, 1),
            ("dateTime", {"operation": "formatDate", "date": "x", "outputFieldName": name, "options": {"timezone": name}}, 2),
            ("aggregate", {"aggregate": "aggregateAllItemData", "destinationFieldName": name}, 1), ("xml", {"dataPropertyName": name}, 1),
            ("summarize", {"fieldsToSummarize": {"values": [{"aggregation": "sum", "field": name}]}, "fieldsToSplitBy": name}, 1),
            ("aggregate", {"fieldsToAggregate": {"fieldToAggregate": [{"fieldToAggregate": name}]}}, 1), ("crypto", {"value": "x", "dataPropertyName": name}, 1),
            ("compareDatasets", {"mergeByFields": {"values": [{"field1": name, "field2": name}]}}, 2), ("markdown", {"markdown": "x", "mode": "markdownToHtml", "destinationKey": name}, 1),
            ("html", {"operation": "extractHtmlContent", "dataPropertyName": name, "extractionValues": {"values": [{"key": name, "cssSelector": "a", "returnValue": "attribute", "attribute": name}]}}, 1.2),
            ("renameKeys", {"keys": {"key": [{"currentKey": name, "newKey": name}]}}, 1), ("jira", {"resource": "issueAttachment", "operation": "add", "issueKey": "A-1", "binaryPropertyName": name}, 1),
            ("jira", {"resource": "issueAttachment", "operation": "get", "attachmentId": "1", "download": True, "binaryProperty": name}, 1)):
        steps, _notes, _said = came(kind, parameters, version, after_chat=True, reads="={{ $json.a }}")
        written = json.dumps([step["params"] for step in steps])
        assert "$json" not in written and '"={{' not in written and "{{ json.telegram.x }}" in written, (kind, written)


def test_the_error_output_of_one_node_made_as_two_steps():
    rows = [{"key": "title", "cssSelector": "h1"}, {"key": "link", "cssSelector": "a", "returnValue": "attribute", "attribute": "href"}]
    read = _node("Read", "html", {"operation": "extractHtmlContent", "extractionValues": {"values": rows}}, 1.2, onError="continueErrorOutput")
    _name, definition = foreign.convert(_file([read, _node("Good", "noOp"), _node("Bad", "noOp")], {"Read": {"main": [
        [{"node": "Good", "type": "main", "index": 0}], [{"node": "Bad", "type": "main", "index": 0}]]}}))
    ids = {step["name"]: step["id"] for step in definition["nodes"]}
    assert {(edge["from"], edge["output"], edge["to"]) for edge in definition["edges"]} == {
        (ids["Read"], "main", ids["Read 2"]), (ids["Read"], "error", ids["Bad"]), (ids["Read 2"], "main", ids["Good"]), (ids["Read 2"], "error", ids["Bad"])}


@pytest.mark.parametrize(("kind", "parameters", "version", "left"), [
    ("jira", {"project": "ACME", "summary": "x", "additionalFields": {"componentIds": ["1"]}}, 1, "additionalFields.componentIds"),
    ("jira", {"operation": "update", "issueKey": "A-1", "updateFields": {"componentIds": ["1"]}}, 1, "updateFields.componentIds"),
    ("jira", {"resource": "issueComment", "operation": "add", "issueKey": "A-1", "comment": "x", "options": {"visibility": "x"}}, 1, "options.visibility"),
    ("jira", {"resource": "issueComment", "operation": "add", "issueKey": "A-1", "jsonParameters": True, "commentJson": "{}"}, 1, "commentJson"),
    ("jira", {"resource": "issueAttachment", "operation": "getAll", "issueKey": "A-1", "limit": 5}, 1, "limit"),
    ("executeWorkflow", {"workflowId": "1", "workflowInputs": {"value": {"a": 1}}}, 1.2, "workflowInputs"),
    ("aggregate", {"aggregate": "aggregateAllItemData", "new setting": 1}, 1, "new setting"), ("sort", {"sortFieldsUi": {"sortField": [{"fieldName": "a"}]}, "new setting": 1}, 1, "new setting"),
    ("summarize", {"fieldsToSummarize": {"values": [{"field": "a"}]}, "new setting": 1}, 1, "new setting"), ("removeDuplicates", {"new setting": 1}, 1, "new setting"),
    ("renameKeys", {"new setting": 1}, 1, "new setting"), ("dateTime", {"new setting": 1}, 2, "new setting"), ("dateTime", {"value": "x", "new setting": 1}, 1, "new setting"),
    ("compareDatasets", {"mergeByFields": {"values": [{"field1": "a", "field2": "a"}]}, "new setting": 1}, 2, "new setting"), ("xml", {"new setting": 1}, 1, "new setting"),
    ("html", {"html": "x", "new setting": 1}, 1, "new setting"), ("htmlExtract", {"extractionValues": {"values": [{"key": "a", "cssSelector": "b"}]}, "new setting": 1}, 1, "new setting"),
    ("markdown", {"html": "={{ $json.a }}", "new setting": 1}, 1, "new setting"), ("crypto", {"value": "x", "new setting": 1}, 1, "new setting"), ("crypto", {"action": "generate", "new setting": 1}, 1, "new setting"),
    ("postgres", {"operation": "executeQuery", "query": "x", "new setting": 1}, 2, "new setting"), ("mySql", {"operation": "select", "table": "a", "new setting": 1}, 2, "new setting"),
    ("graphql", {"endpoint": "x", "query": "x", "new setting": 1}, 1, "new setting"), ("discord", {"text": "x", "new setting": 1}, 1, "new setting"),
    ("ftp", {"path": "x", "new setting": 1}, 1, "new setting"), ("emailReadImap", {"new setting": 1}, 2, "new setting"), ("telegramTrigger", {"new setting": 1}, 1, "new setting"),
    ("jiraTrigger", {"new setting": 1}, 1, "new setting"), ("cron", {"triggerTimes": {"item": [{}]}, "new setting": 1}, 1, "new setting"), ("interval", {"new setting": 1}, 1, "new setting"),
    ("jira", {"project": "ACME", "summary": "x", "new setting": 1}, 1, "new setting"), ("form", {"operation": "completion", "new setting": 1}, 1, "new setting")])
def test_no_setting_goes_unsaid(kind, parameters, version, left):
    [step], notes, _said = came(kind, parameters, version)
    assert step["type"] != "code" and left in notes
