# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 79 (the owner, 11. 12. 2026): a workflow exported from n8n, or steps copied there, converted to Flowyard's steps
as far as they have a counterpart. The files here are written for these tests (clean room: no file of anybody else)."""
from __future__ import annotations

import json
import time

import pytest

from flowyard import definitions, foreign, workflow_files
from flowyard.engine.expressions import default_engine
from flowyard.foreign import steps as foreign_steps
from flowyard.projects import Invalid
from tests._world import API, sign_in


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


@pytest.mark.parametrize(("name", "written"), [
    ("Joe's list", r"$('Joe\'s list')"), ('The "big" one', "$('The \"big\" one')"), ('The "big" one', r'$("The \"big\" one")'),
    ("Orders ", "$('Orders ')"), ("orders", "$('orders')"), ("Faktury č. 5 🚀", "$node['Faktury č. 5 🚀']"), ("a\\b", r"$('a\\b')"),
    # a name of theirs that is none here: an emoji of two, blanks of a web page, a tab, two hundred letters
    ("👩\u200d💻 Deploy", "$('👩\u200d💻 Deploy')"), ("a\u00a0b\tc", "$('a\u00a0b\tc')"), ("n" * 200, f"$('{'n' * 200}')"), ("\u200b", "$('\u200b')")])
def test_a_step_is_named_in_an_expression_as_it_is_called_here(name, written):
    """The backslash of JavaScript's text was a part of the name, and a step that got another name kept its old one there:
    both gave nothing, and nobody said so (review of the audit's changes)."""
    rows = {"assignments": {"assignments": [{"name": "id", "value": 8}]}}
    read = written + (".json.id" if written.startswith("$node") else ".item.json.id")
    _name, definition = workflow_files.read_file(_file(
        [_node("Start", "manualTrigger"), _node("Orders", "set", {"assignments": {"assignments": [{"name": "id", "value": 7}]}}, 3.4),
         _node(name, "set", rows, 3.4), _node("Use", "set", {"assignments": {"assignments": [
             {"name": "x", "value": "={{ " + read + " }}"}]}}, 3.4)], {}))
    assert definitions.check(definition, full=False)[0] == []
    names = [step["name"] for step in definition["nodes"]]
    value = definition["nodes"][-1]["params"]["fields"][0]["value"]
    given = {one: [{"id": 8 if one == names[2] else 7}] for one in names}
    assert default_engine.evaluate(value, {"steps": given, "json": {}}) == 8, value


def test_only_what_names_a_secret_is_one():
    """?passengers=2 became {{ secret }}, and the 2 was gone (review of the audit's changes)."""
    secret = ["password", "userPass", "dbpass", "PASS", "pass", "smtp_pass", "accessToken", "token", "clientSecret", "X-Api-Key", "passphrase"]
    plain = ["passengers", "bypass", "compass", "tokenize", "page_token", "nextPageToken", "max_tokens", "passport", "page", "key"]
    assert [name for name in [*secret, *plain] if foreign_steps.names_a_secret(name)] == secret
    call = _call("Search", "https://flights.example.com/search?passengers=2&api_key=typed-one&token=typed-two")
    _name, definition = workflow_files.read_file(_file([_node("Start", "manualTrigger"), call], {"Start": {"main": _to("Search")}}))
    [step] = [one for one in definition["nodes"] if one["name"] == "Search"]
    assert step["params"]["url"] == "https://flights.example.com/search?passengers=2&api_key={{ secret }}&token=typed-two"
    [said] = [note["text"] for note in definition["notes"] if note.get("step") == step["id"]]
    assert "typed into api_key;" in said and "token may be another password" in said and "typed-two" not in said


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


# --- audit of 24. 12. 2026 (area A3): anybody's file, and what nobody would write ------------------------------------

def _one(kind, parameters=None, version=4, **more):
    """The definition made of one node, and the texts of its notes."""
    made = foreign.convert(_file([_node("A", kind, parameters, version, **more)], {}))[1]
    return made["nodes"][0], " ".join(note["text"] for note in made["notes"])


HARD = {"braces": "{{" * 40_000, "spaces": "{{" + " " * 80_000 + "x}}", "backslashes in a name": '{{ $("' + "\\" * 60 + " }}",
        "quotes that end nowhere": "{{" + "'" + "\\'" * 40_000 + "}}", "brackets": "{{" + "$binary[" * 20_000 + "}}",
        "names that end nowhere": "{{" + "$('" * 20_000 + "}}", "steps": "{{" + 'steps["' * 20_000 + "}}"}


@pytest.mark.parametrize("name", list(HARD))
def test_no_text_of_a_file_keeps_everybody_waiting(name):
    """Python's `re` holds the whole server while it matches: eighty thousand braces were half a minute, sixty backslashes
    in a quoted name for ever. Anybody who is signed in may import a file."""
    started = time.monotonic()
    _one("httpRequest", {"url": "=" + HARD[name], "sendBody": True, "specifyBody": "json", "jsonBody": "=" + HARD[name]})
    _one("set", {"assignments": {"assignments": [{"name": "x", "value": "=" + HARD[name]}]}})
    assert time.monotonic() - started < 3


def test_a_file_of_many_loops_and_connections_is_refused_at_once():
    names = [f"L{number}" for number in range(400)]
    nodes = [_node(name, "splitInBatches", {}, 3) for name in names]
    started = time.monotonic()
    with pytest.raises(Invalid) as refused:
        foreign.convert(_file(nodes, {name: {"main": [*_to(*names), *_to(*names)]} for name in names}))
    assert refused.value.problems[0].message == definitions.TOO_MANY and time.monotonic() - started < 3
    ring = {name: {"main": [[], *_to(names[(at + 1) % 400])]} for at, name in enumerate(names)}
    foreign.convert(_file(nodes, ring))
    assert time.monotonic() - started < 6


@pytest.mark.parametrize(("kind", "parameters"), [
    ("wait", {"amount": "Infinity"}), ("wait", {"amount": 1, "unit": ["hours"]}), ("webhook", {"responseMode": ["x"]}),
    ("if", {"conditions": {"string": [{"value1": "a", "operation": {"a": 1}, "value2": "b"}]}}),
    ("limit", {"maxItems": 10**400}), ("merge", {"mode": {}}), ("httpRequest", {"options": {"response": {"response": {
        "responseFormat": ["file"]}}}}), ("scheduleTrigger", {"rule": {"interval": [{"field": ["days"]}]}}),
    ("respondToWebhook", {"respondWith": {}}), ("convertToFile", {"operation": []}), ("extractFromFile", {"operation": {}})])
@pytest.mark.parametrize("version", [1, 4])
def test_a_node_whose_settings_are_not_as_it_writes_them_is_still_a_step(kind, parameters, version):
    """The page said "server error" of the whole file."""
    step, said = _one(kind, parameters, version)
    assert step["type"] == "noOp" and kind in said or step["type"] != "noOp"


def test_odd_marks_of_a_node_and_of_a_connection_break_nothing():
    step, _said = _one("noOp", retryOnFail=True, maxTries="inf", waitBetweenTries="nan", onError=["x"])
    assert step["settings"] == {"retry": {"max": 2, "wait_seconds": 1}}
    connections = {"A": {"main": [[{"node": ["A"]}, {"node": None}, "A", {"node": "A", "index": True}]]}, "B": 5, "C": {"main": 1}}
    made = foreign.convert(_file([_node("A", "noOp")], connections))[1]
    assert [edge["to"] for edge in made["edges"]] == ["n1"]


def test_a_file_nested_too_deep_is_none():
    deep = "x"
    for _level in range(300):
        deep = [deep]
    with pytest.raises(Invalid) as refused:
        foreign.convert(_file([_node("A", "nothingHere", {"a": deep})], {}))
    assert refused.value.problems[0].message == foreign.NOT_ONE
    body = "[" * 5000 + "]" * 5000  # a body in JSON written as a text stays a text
    assert _one("httpRequest", {"url": "x", "sendBody": True, "specifyBody": "json", "jsonBody": body})[0]["params"]["body"] == body
    assert _one("respondToWebhook", {"respondWith": "json", "responseBody": "[" * 200_000})[0]["params"]["json"][:2] == "[["


def test_a_text_that_looks_like_our_own_mark_stays():
    step, _said = _one("httpRequest", {"url": "x", "sendBody": True, "specifyBody": "json",
                                       "jsonBody": '={"a": "@@5@@ @@0@@", "b": {{ $json.n }}, "c": "{{ $json.t }}!"}'})
    assert step["params"]["body"] == {"a": "@@5@@ @@0@@", "b": "{{ json.n }}", "c": "{{ json.t }}!"}


def test_a_text_in_quotes_is_no_expression():
    """`'fish && chips'` became 'fish and chips', and a "$" in a text was JavaScript left over."""
    step, said = _one("set", {"assignments": {"assignments": [
        {"name": "a", "value": "={{ $json.a === 'fish && chips || $json.b' && $json[\"x === y\"] }}"}]}})
    assert step["params"]["fields"][0]["value"] == "{{ json.a == 'fish && chips || $json.b' and json[\"x === y\"] }}" and not said
    _step, said = _one("set", {"assignments": {"assignments": [{"name": "a", "value": "={{ $json.a + 'no end }}"}]}})
    assert "a" in said  # an expression nobody can read is said


@pytest.mark.parametrize(("kind", "parameters", "method", "said"), [
    ("httpRequest", {"method": "OPTIONS", "url": "x"}, "GET", "method: OPTIONS"),
    ("httpRequest", {"method": "HEAD", "url": "x"}, "HEAD", None), ("webhook", {"httpMethod": "HEAD"}, "GET", "method: HEAD"),
    ("webhook", {"httpMethod": ["POST", "PUT"]}, "POST", "method: PUT")])
def test_a_method_no_step_here_has_is_said(kind, parameters, method, said):
    """A call with OPTIONS became one with GET, and a webhook of two methods one of the first, without a word."""
    step, note = _one(kind, parameters)
    assert step["params"]["method"] == method and (said is None and not note or said in note)


def test_tries_are_counted_as_here():
    """Three tries there are the first and two more; here the retries after the first are counted."""
    assert [_one("noOp", retryOnFail=True, maxTries=tries)[0]["settings"].get("retry", {}).get("max") for tries in (1, 2, 3, 9)] == \
        [None, 1, 2, 5]


def test_no_secret_stands_in_a_note_or_an_address():
    """A header typed as a row of a name and a value is as much a secret as a field called password."""
    rows = {"headerParameters": {"parameters": [{"name": "Authorization", "value": "Bearer made-up-1"},
                                                {"name": "Accept", "value": "text/plain"}]},
            "more": [{"key": "api_key", "value": "made-up-2"}], "password": "made-up-3"}
    _step, said = _one("someService", rows)
    assert "made-up" not in said and "Authorization" in said and "text/plain" in said
    step, said = _one("httpRequest", {"url": "https://api.example.com/x?page=1&api_key=made-up-4&q={{ $json.a }}"})
    assert step["params"]["url"] == "https://api.example.com/x?page=1&api_key={{ secret }}&q={{ $json.a }}"
    assert "made-up" not in said and "api_key" in said
