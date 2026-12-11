# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 79 (the owner, 11. 12. 2026): a workflow exported from n8n, or steps copied there, converted to Flowyard's steps
as far as they have a counterpart. The files here are written for these tests (clean room: no file of anybody else)."""
from __future__ import annotations

import json

import pytest

from flowyard import definitions, foreign, workflow_files
from flowyard.projects import Invalid
from tests._world import API, build, sign_in


def _node(name, kind, parameters=None, version=1, position=(0, 0), **more):
    return {"parameters": parameters or {}, "type": f"n8n-nodes-base.{kind}", "typeVersion": version,
            "position": list(position), "id": f"id-of-{name}", "name": name, **more}


def _to(*targets):
    return [[{"node": target, "type": "main", "index": 0} for target in targets]]


def _file(nodes, connections, name="Orders to the chat"):
    return {"name": name, "nodes": nodes, "connections": connections, "pinData": {}, "active": False,
            "settings": {"executionOrder": "v1"}, "versionId": "v-1", "meta": {"instanceId": "instance-of-a-test"},
            "id": "w-1", "tags": []}


def _hook_to_chat():
    hook = _node("Hook", "webhook", {"httpMethod": "POST", "path": "/orders-hook", "options": {}}, 2.1,
                 webhookId="hook-id-of-a-test")
    chat = _node("Tell the team", "telegram", {"chatId": "-100123", "text": "=New order from {{ $json.body.name }}"
                 " of {{ $json.body.total }}{{ $json.body.currency }}", "additionalFields": {}}, 1.2, (208, 0),
                 credentials={"telegramApi": {"id": "cred-of-a-test", "name": "Bot of a test"}})
    return _file([hook, chat], {"Hook": {"main": _to("Tell the team")}, "Tell the team": {"main": [[]]}})


def _steps(definition):
    return {node["name"]: node for node in definition["nodes"]}


def test_a_webhook_to_a_chat_comes_with_its_values_and_expressions_and_no_credential():
    assert foreign.is_foreign(_hook_to_chat()) and not foreign.is_foreign({"kind": workflow_files.KIND})
    name, definition = workflow_files.read_file(_hook_to_chat())
    assert name == "Orders to the chat"
    steps = _steps(definition)
    assert steps["Hook"]["type"] == "webhookTrigger"
    assert steps["Hook"]["params"]["path"] == "orders-hook" and steps["Hook"]["params"]["method"] == "POST"
    chat = steps["Tell the team"]
    assert chat["type"] == "telegramSend" and chat["credentials"] == {}
    assert chat["params"] == {"chat_id": "-100123", "text": "New order from {{ json.body.name }} of "
                              "{{ json.body.total }}{{ json.body.currency }}"}
    assert definition["edges"] == [{"from": steps["Hook"]["id"], "output": "main", "to": chat["id"], "input": "main"}]
    assert not any(problem.message == definitions.NOT_A_DEFINITION
                   for problem in definitions.check(definition, full=False)[0])
    assert "cred-of-a-test" not in json.dumps(definition) and "hook-id-of-a-test" not in json.dumps(definition)


def _status_and_switches():
    def rule(word):
        return {"rules": {"values": [{"conditions": {"options": {"caseSensitive": True, "leftValue": "",
                                                                 "typeValidation": "strict", "version": 3},
                                                     "conditions": [{"leftValue": "={{ $json.stdout }}",
                                                                     "rightValue": word,
                                                                     "operator": {"type": "string",
                                                                                  "operation": "contains"},
                                                                     "id": "c-1"}],
                                                     "combinator": "and"}}]}, "options": {}}
    nodes = [_node("Start", "manualTrigger"), _node("Status", "ssh", {"command": "service-tool status queue"}),
             _node("If up", "switch", rule("UP"), 3.4), _node("If down", "switch", rule("DOWN"), 3.4),
             _node("Stop it", "ssh", {"command": "service-tool stop queue"}),
             _node("Start it", "ssh", {"command": "service-tool start queue"})]
    return _file(nodes, {"Start": {"main": _to("Status")}, "Status": {"main": _to("If up", "If down")},
                         "If up": {"main": _to("Stop it")}, "If down": {"main": _to("Start it")},
                         "Stop it": {"main": [[]]}})


def test_a_switch_of_one_rule_on_one_value_is_flowyard_s_switch_without_other():
    _name, definition = workflow_files.read_file(_status_and_switches())
    steps = _steps(definition)
    assert steps["Status"]["type"] == "ssh" and steps["Status"]["params"]["command"] == "service-tool status queue"
    up = steps["If up"]
    assert up["type"] == "switch" and up["params"]["value"] == "{{ json.stdout }}"
    assert up["params"]["cases"] == [{"id": "1", "operator": "contains", "value": "UP"}]
    assert up["params"]["other"] is False  # n8n's fallback output is off unless asked
    edges = {(edge["from"], edge["output"], edge["to"]) for edge in definition["edges"]}
    assert (up["id"], "1", steps["Stop it"]["id"]) in edges
    assert (steps["Status"]["id"], "main", steps["If down"]["id"]) in edges and len(edges) == 5


def _loop_with_a_stranger():
    nodes = [_node("Every night", "scheduleTrigger", {"rule": {"interval": [{"triggerAtHour": 3}]}}, 1.2),
             _node("List them", "anotherService", {"filters": {}, "region": "eu"}),
             _node("One by one", "splitInBatches", {"options": {}}, 3),
             _node("As a file", "convertToFile", {"operation": "toJson", "options": {
                 "format": True, "fileName": "={{ $json.name + \".json\" }}"}}, 1.1),
             _node("Keep it", "readWriteFile", {"operation": "write",
                                                "fileName": "=/data/{{ $binary.data.fileName }}"}, 1.1),
             {"parameters": {"content": "## Every night\nOne file per record", "height": 200, "width": 300},
              "type": "n8n-nodes-base.stickyNote", "typeVersion": 1, "position": [-40, -200], "id": "s-1",
              "name": "Sticky Note"}]
    return _file(nodes, {"Every night": {"main": _to("List them")}, "List them": {"main": _to("One by one")},
                         "One by one": {"main": [[], [{"node": "As a file", "type": "main", "index": 0}]]},
                         "As a file": {"main": _to("Keep it")}, "Keep it": {"main": _to("One by one")}})


def test_a_loop_s_way_back_a_schedule_a_file_and_a_step_without_counterpart():  # Review Focus 2
    _name, definition = workflow_files.read_file(_loop_with_a_stranger())
    steps = _steps(definition)
    assert steps["Every night"]["type"] == "scheduleTrigger"
    assert {key: steps["Every night"]["params"][key] for key in ("mode", "at", "days")} == {
        "mode": "at", "at": "03:00", "days": "every_day"}
    loop, stranger, keep = steps["One by one"], steps["List them"], steps["Keep it"]
    assert loop["type"] == "loop" and stranger["type"] == "noOp" and keep["type"] == "noOp"
    assert steps["As a file"]["type"] == "toFile" and steps["As a file"]["params"]["format"] == "json"
    assert steps["As a file"]["params"]["file_name"] == "{{ json.name + \".json\" }}"
    edges = {(edge["from"], edge["output"], edge["to"], edge["input"]) for edge in definition["edges"]}
    assert (loop["id"], "batch", steps["As a file"]["id"], "main") in edges
    assert (keep["id"], "main", loop["id"], "back") in edges  # the way back of its batch
    assert (stranger["id"], "main", loop["id"], "main") in edges
    said = {note.get("step"): note["text"] for note in definition["notes"]}
    assert "anotherService" in said[stranger["id"]] and "region" in said[stranger["id"]]
    assert "readWriteFile" in said[keep["id"]]
    free = [note for note in definition["notes"] if "position" in note]
    assert free and free[0]["text"].startswith("## Every night")


def test_an_expression_only_half_converted_is_said():  # Review Focus 3
    code = _node("Shape", "set", {"assignments": {"assignments": [
        {"id": "a", "name": "who", "value": "={{ $json.name.toUpperCase() }}", "type": "string"},
        {"id": "b", "name": "tags", "value": "={{ $json.tags.map(tag => tag.name).join(', ') }}", "type": "string"},
        {"id": "c", "name": "count", "value": 3, "type": "number"}]}, "includeOtherFields": True, "options": {}}, 3.4)
    _name, definition = workflow_files.read_file(_file([_node("Start", "manualTrigger"), code],
                                                       {"Start": {"main": _to("Shape")}}))
    shape = _steps(definition)["Shape"]
    assert shape["type"] == "set" and shape["params"]["keep_others"] is True
    assert shape["params"]["fields"][0] == {"name": "who", "value": "{{ json.name.upper() }}"}
    assert shape["params"]["fields"][2] == {"name": "count", "value": "{{ 3 }}"}
    said = [note["text"] for note in definition["notes"] if note.get("step") == shape["id"]]
    assert said and "tags" in said[0] and "who" not in said[0]


def test_step_settings_come_along_and_an_error_output_is_flowyard_s():
    call = _node("Call", "httpRequest", {"method": "POST", "url": "={{ $json.address }}", "sendHeaders": True,
                                         "headerParameters": {"parameters": [{"name": "X-Kind", "value": "test"}]},
                                         "sendBody": True, "specifyBody": "json", "jsonBody": "={{ $json.body }}",
                                         "options": {"timeout": 20000}}, 4.2,
                 retryOnFail=True, maxTries=9, waitBetweenTries=3000, onError="continueErrorOutput",
                 notes="Calls the shop", disabled=True)
    _name, definition = workflow_files.read_file(_file(
        [_node("Start", "manualTrigger"), call, _node("Told", "noOp"), _node("Failed", "noOp")],
        {"Start": {"main": _to("Call")}, "Call": {"main": [[{"node": "Told", "type": "main", "index": 0}],
                                                           [{"node": "Failed", "type": "main", "index": 0}]]}}))
    steps = _steps(definition)
    made = steps["Call"]
    assert made["type"] == "httpRequest" and made["params"]["method"] == "POST"
    assert made["params"]["url"] == "{{ json.address }}" and made["params"]["body"] == "{{ json.body }}"
    assert made["params"]["headers"] == [{"name": "X-Kind", "value": "test"}]
    assert made["params"]["timeout_seconds"] == 20
    assert made["settings"] == {"retry": {"max": 5, "wait_seconds": 3}, "on_error": "error_output", "disabled": True}
    edges = {(edge["output"], edge["to"]) for edge in definition["edges"] if edge["from"] == made["id"]}
    assert edges == {("main", steps["Told"]["id"]), ("error", steps["Failed"]["id"])}
    assert any(note.get("step") == made["id"] and note["text"] == "Calls the shop" for note in definition["notes"])


def test_an_if_with_a_condition_of_no_counterpart_says_it():
    check = _node("Big", "if", {"conditions": {"conditions": [
        {"leftValue": "={{ $json.total }}", "rightValue": 100, "operator": {"type": "number", "operation": "gte"}},
        {"leftValue": "={{ $json.note }}", "rightValue": "", "operator": {"type": "string", "operation": "notEmpty",
                                                                          "singleValue": True}}],
        "combinator": "or"}}, 2.2)
    _name, definition = workflow_files.read_file(_file([_node("Start", "manualTrigger"), check],
                                                       {"Start": {"main": _to("Big")}}))
    big = _steps(definition)["Big"]
    assert big["type"] == "if" and big["params"]["combine"] == "any"
    assert big["params"]["conditions"] == [{"left": "{{ json.total }}", "operator": "greater", "right": "100"},
                                           {"left": "{{ json.note }}", "operator": "is_not_empty", "right": ""}]
    assert any(note.get("step") == big["id"] and "gte" in note["text"] for note in definition["notes"])


def test_odd_files_are_converted_or_refused_in_words():  # Review Focus 4
    lonely = _file([_node("Start", "manualTrigger")], {"Start": {"main": [[{"node": "Gone", "type": "main",
                                                                              "index": 0}]]}})
    _name, definition = workflow_files.read_file(lonely)
    assert definition["edges"] == []
    past = _file([_node("Start", "manualTrigger"), _node("Next", "noOp")],
                 {"Start": {"main": [[], [], [{"node": "Next", "type": "main", "index": 4}]]}})
    assert workflow_files.read_file(past)[1]["edges"] == []
    copied = {"nodes": [_node("Start", "manualTrigger")], "connections": {}}  # steps copied in n8n's editor
    assert workflow_files.read_file(copied)[0]
    many = _file([_node(f"Step {number}", "noOp", position=(number, 0)) for number in range(600)], {})
    with pytest.raises(Invalid):
        workflow_files.read_file(many)
    for odd in ({"nodes": [{"name": 1, "type": "x.y"}], "connections": {}}, {"nodes": "no", "connections": {}},
                {"nodes": [_node("A", "noOp")], "connections": {"A": {"main": "no"}}},
                {"nodes": [_node("A", "noOp"), _node("A", "noOp")], "connections": {}}):
        try:
            workflow_files.read_file(odd)
        except Invalid:
            pass


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def test_the_editor_and_the_overview_take_a_foreign_file(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    read = client.post("/api/v1/steps-file/read", headers=API, json={"file": _hook_to_chat()})
    assert read.status_code == 200 and len(read.json()["definition"]["nodes"]) == 2
    made = client.post("/api/v1/workflows/import", headers=API, json={"file": _status_and_switches()})
    assert made.status_code == 201, made.text


def test_nothing_of_a_node_goes_unsaid():
    chat = _node("Tell", "telegram", {"chatId": "-100123", "text": "hi",
                                      "additionalFields": {"some_option": True}}, 1.2,
                 alwaysOutputData=True, executeOnce=True)
    _name, definition = workflow_files.read_file(_file([_node("Start", "manualTrigger"), chat],
                                                       {"Start": {"main": _to("Tell")}}))
    tell = _steps(definition)["Tell"]
    [said] = [note["text"] for note in definition["notes"] if note.get("step") == tell["id"]]
    assert "alwaysOutputData" in said and "executeOnce" in said and "additionalFields.some_option" in said


def _call(name, url, position=(0, 0), **parameters):
    return _node(name, "httpRequest", {"url": url, "options": {}, **parameters}, 4.4, position)


def test_after_a_call_the_answer_s_data_is_its_body_and_its_file_is_file():
    token = _call("Token", "https://login.example.com/token", authentication="genericCredentialType",
                  genericAuthType="httpBasicAuth", sendBody=True, contentType="form-urlencoded",
                  bodyParameters={"parameters": [{"name": "grant_type", "value": "client_credentials"}]})
    token["credentials"] = {"httpBasicAuth": {"id": "cred-of-a-test", "name": "Login of a test"}}
    use = _call("Use", "=https://api.example.com/items/{{ $('Token').item.json.id }}", method="PUT",
                sendHeaders=True, headerParameters={"parameters": [{"name": "Authorization",
                                                                    "value": "=Bearer {{ $json.access_token }}"}]},
                sendBody=True, specifyBody="json",
                jsonBody="={\n  \"name\": \"{{ $json.name }}\",\n  \"count\": {{ $json.count }},\n  \"on\": true\n}")
    fetch = _call("Fetch", "https://files.example.com/a.zip",
                  options={"response": {"response": {"responseFormat": "file"}}, "timeout": 10000})
    send = _call("Send", "=https://store.example.com/{{$binary.data.fileName}}", method="PUT", sendBody=True,
                 contentType="binaryData", inputDataFieldName="data")
    unpack = _node("Unpack", "compression", {"binaryPropertyName": "data", "outputPrefix": "part"}, 1.1)
    raw = _call("Raw", "https://api.example.com/raw", method="POST", sendBody=True, contentType="raw",
                rawContentType="application/json", body="={ \"who\": \"{{ $json.status }}\" }")
    _name, definition = workflow_files.read_file(_file(
        [_node("Start", "manualTrigger"), token, use, fetch, send, unpack, raw],
        {"Start": {"main": _to("Token", "Fetch")}, "Token": {"main": _to("Use")}, "Use": {"main": _to("Raw")},
         "Fetch": {"main": _to("Send", "Unpack")}}))
    steps = _steps(definition)
    made = steps["Use"]["params"]
    assert made["url"] == 'https://api.example.com/items/{{ steps["Token"][0].body.id }}'
    assert made["headers"] == [{"name": "Authorization", "value": "Bearer {{ json.body.access_token }}"}]
    assert made["body"] == {"name": "{{ json.body.name }}", "count": "{{ json.body.count }}", "on": True}
    assert steps["Raw"]["params"]["body"] == {"who": "{{ json.body.status }}"}
    assert steps["Fetch"]["params"]["response"] == "file" and steps["Fetch"]["params"]["timeout_seconds"] == 10
    assert steps["Send"]["params"]["send_file"] == "file"
    assert steps["Send"]["params"]["url"] == "https://store.example.com/{{binary.file.name}}"
    assert steps["Unpack"]["type"] == "compression" and steps["Unpack"]["params"] == {"operation": "unzip",
                                                                                      "files": "file"}
    said = {note["step"]: note["text"] for note in definition["notes"] if "step" in note}
    assert "httpBasicAuth “Login of a test”" in said[steps["Token"]["id"]]
    assert steps["Token"]["params"]["send_as"] == "form"
    assert steps["Token"]["params"]["body"] == {"grant_type": "client_credentials"}
    assert "outputPrefix" in said[steps["Unpack"]["id"]]
    assert "cred-of-a-test" not in json.dumps(definition)



def test_a_typed_password_goes_out_of_the_workflow_and_files_as_base64():  # plan 80
    fetch = _call("Fetch", "https://files.example.com/cert",
                  options={"response": {"response": {"responseFormat": "file", "outputPropertyName": "=x_cert"}}})
    as_text = _node("As text", "extractFromFile", {"operation": "binaryToPropery", "binaryPropertyName":
                                                   "={{ $json.domain }}_cert", "destinationKey": "=certbinary",
                                                   "options": {}}, 1.1)
    upload = _call("Upload", "https://vault.example.com/import", method="POST", sendBody=True, specifyBody="json",
                   jsonBody="={\n  \"value\": \"{{ $('As text').item.json.certbinary }}\",\n  \"pwd\": \"typed-pass\","
                            "\n  \"nested\": { \"password\": \"typed-pass\" }\n}",
                   sendHeaders=True, headerParameters={"parameters": [{"name": "X-Api-Key", "value": "other-key"}]},
                   options={"allowUnauthorizedCerts": True})
    multi = _call("Multi", "https://store.example.com/up", method="POST", sendBody=True,
                  contentType="multipart-form-data",
                  bodyParameters={"parameters": [{"parameterType": "formBinaryData", "name": "doc",
                                                  "inputDataFieldName": "data"}, {"name": "kind", "value": "pfx"}]})
    to_file = _node("Back", "convertToFile", {"operation": "toBinary", "sourceProperty": "certbinary",
                                              "binaryPropertyName": "data", "options": {"fileName": "cert.pfx"}}, 1.1)
    _name, definition = workflow_files.read_file(_file(
        [_node("Start", "manualTrigger"), fetch, as_text, upload, multi, to_file],
        {"Start": {"main": _to("Fetch")}, "Fetch": {"main": _to("As text")}, "As text": {"main": _to("Upload")},
         "Upload": {"main": _to("Multi")}, "Multi": {"main": _to("Back")}}))
    steps = _steps(definition)
    assert steps["As text"]["type"] == "fromFile"
    assert steps["As text"]["params"] == {"format": "base64", "file": "file", "into": "certbinary"}
    made = steps["Upload"]["params"]
    assert made["body"] == {"value": '{{ steps["As text"][0].certbinary }}', "pwd": "{{ secret }}",
                            "nested": {"password": "{{ secret }}"}}
    assert made["headers"] == [{"name": "X-Api-Key", "value": "other-key"}]  # another secret: left, said
    assert made["ignore_certificate"] is True
    assert "typed-pass" not in json.dumps(definition)
    said = {note["step"]: note["text"] for note in definition["notes"] if "step" in note}
    assert "pwd, password" in said[steps["Upload"]["id"]] and "X-Api-Key" in said[steps["Upload"]["id"]]
    assert {key: steps["Multi"]["params"][key] for key in ("send_as", "send_file", "body")} == {
        "send_as": "form", "send_file": "data", "body": {"kind": "pfx"}}
    assert steps["Back"]["params"] == {"format": "base64", "field": "certbinary", "into": "data",
                                      "file_name": "cert.pfx"}


def test_a_placeholder_s_note_never_holds_a_typed_password():  # code review of 1.2.0, important 3
    unknown = _node("Query", "mySql", {"query": "select 1", "password": "hunter2-of-a-test",
                                       "more": {"apiKey": "key-of-a-test", "token": "=" + "{{ $json.t }}"}}, 2)
    _name, definition = workflow_files.read_file(_file([_node("Start", "manualTrigger"), unknown],
                                                       {"Start": {"main": _to("Query")}}))
    said = json.dumps(definition)
    assert "hunter2-of-a-test" not in said and "key-of-a-test" not in said
    assert "password" in said and "select 1" in said and "$json.t" in said  # an expression is no secret


def test_odd_names_and_quoted_text_after_a_call_never_break_the_import():  # code review of 1.2.0, important 5 and 6
    shape = _node("Shape", "set", {"assignments": {"assignments": [
        {"name": "odd", "value": "={{ $('a\\\\q').item.json.x }}", "type": "string"},
        {"name": "kind", "value": "={{ $json.type === 'application/json' }}", "type": "string"}]}}, 3.4)
    _name, definition = workflow_files.read_file(_file(
        [_node("Start", "manualTrigger"), _call("Call", "https://api.example.com/x"), shape],
        {"Start": {"main": _to("Call")}, "Call": {"main": _to("Shape")}}))
    fields = {row["name"]: row["value"] for row in _steps(definition)["Shape"]["params"]["fields"]}
    assert fields["kind"] == "{{ json.body.type == 'application/json' }}"


def test_names_equal_but_for_case_or_spaces_are_made_apart():  # code review of 1.2.0, small 4
    _name, definition = workflow_files.read_file(_file(
        [_node("Start", "manualTrigger"), _node("Set", "noOp"), _node("set ", "noOp")],
        {"Start": {"main": _to("Set", "set ")}}))
    names = [node["name"] for node in definition["nodes"]]
    assert names == ["Start", "Set", "set 2"] and len(definition["edges"]) == 2


def test_a_switch_of_more_rules_than_flowyard_s_cases_is_a_placeholder():  # code review of 1.2.0, extra 1
    rule = {"conditions": {"options": {"caseSensitive": True}, "conditions": [
        {"leftValue": "={{ $json.a }}", "rightValue": "x", "operator": {"type": "string", "operation": "equals"}}],
        "combinator": "and"}}
    many = _node("Many", "switch", {"rules": {"values": [rule] * 26}, "options": {}}, 3.4)
    _name, definition = workflow_files.read_file(_file([_node("Start", "manualTrigger"), many],
                                                       {"Start": {"main": _to("Many")}}))
    assert _steps(definition)["Many"]["type"] == "noOp"
