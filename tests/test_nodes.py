# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of the editor's first version (design of the editor, E3): what each is, its group,
its inputs and outputs and the parameters its settings window asks for. The engine adds how each
runs later (design 0.1)."""
from __future__ import annotations

from flowyard import nodes
from tests._world import API, build, sign_in
from tests.test_overview_pages import use_language

KINDS = {"text", "number", "switch", "choice", "pairs", "json", "conditions", "workflow", "choices", "form_fields", "rows",
         "data_fields", "people", "variables", "variable", "package"}  # plans 32, 35, 36, 38


def test_the_steps_are_described():
    found = {node.type: node for node in nodes.REGISTRY.values()}
    assert {kind: found[kind].group for kind in found} == {
        "manualTrigger": "trigger", "webhookTrigger": "trigger", "scheduleTrigger": "trigger", "errorTrigger": "trigger",
        "httpRequest": "action", "if": "logic", "set": "data",
        # the other steps of design 0.1 (plan 18)
        "noOp": "logic", "stopAndError": "logic", "filter": "data", "switch": "logic", "wait": "logic", "merge": "data", "respondToWebhook": "action",
        # the steps of data (plan 19)
        "sort": "data", "limit": "data", "removeDuplicates": "data", "renameKeys": "data", "splitOut": "data",
        "aggregate": "data", "summarize": "data", "dateTime": "data", "crypto": "data",
        "toFile": "data", "fromFile": "data", "xml": "data", "html": "data", "markdown": "data",
        "compression": "data", "loop": "logic", "calledByWorkflow": "trigger", "runWorkflow": "logic",
        "sendEmail": "action", "ftp": "action", "ssh": "action", "smb": "action", "graphql": "action",
        "postgres": "action", "mysql": "action", "emailTrigger": "trigger",
        "telegramSend": "action", "discordSend": "action", "formTrigger": "trigger", "formEnding": "action",
        "notify": "action", "ai": "action", "compare": "data", "approval": "logic", "telegramTrigger": "trigger",
        "discordTrigger": "trigger", "readVariables": "data", "writeVariable": "data",
        "akamai": "action", "jira": "action", "jiraTrigger": "trigger",  # plan 70
        "code": "data", "packageInput": "logic", "packageOutput": "logic",
        "runPackage": "logic", "formWait": "logic"}  # plans 30, 32, 35, 36, 37, 38, 49
    assert found["if"].outputs == ("true", "false") and found["httpRequest"].outputs == ("main",)
    assert found["manualTrigger"].inputs == () and found["httpRequest"].inputs == ("main",)
    params = {kind: {param["name"]: param for param in node.params} for kind, node in found.items()}
    assert params["manualTrigger"] == {}
    assert set(params["webhookTrigger"]) == {"path", "method", "respond", "auth", "signature_header", "signature_algorithm",
                                             "signature_encoding", "signature_prefix"}  # plans 28, 40
    assert params["webhookTrigger"]["path"]["required"] and params["webhookTrigger"]["method"]["default"] == "POST"
    assert params["webhookTrigger"]["respond"]["choices"] == ["immediately", "after_last", "respond_step"]
    assert set(params["httpRequest"]) == {"method", "url", "query", "headers", "body", "timeout_seconds",
                                          "fail_on_status", "response", "give", "send_file", "file_part", "send_as",
                                          "ignore_certificate"}  # design of runs, B6; plans 80, 89
    assert (params["httpRequest"]["fail_on_status"]["default"], params["httpRequest"]["response"]["default"],
            params["httpRequest"]["send_as"]["default"]) == (True, "auto", "body")
    assert params["httpRequest"]["url"]["required"] and params["httpRequest"]["timeout_seconds"]["default"] == 30
    assert set(params["if"]) == {"conditions", "combine"} and params["if"]["combine"]["choices"] == ["all", "any"]
    assert set(params["set"]) == {"fields", "keep_others"} and params["set"]["keep_others"]["default"] is True
    assert {param["kind"] for node in params.values() for param in node.values()} <= KINDS


def test_only_the_code_step_is_written_in_javascript():
    """The editor checks what says so as JavaScript: a command of SSH, a query and a page were checked too."""
    said = {(node.type, param["name"]): param["code"] for node in nodes.REGISTRY.values() for param in node.params if "code" in param}
    assert said.pop(("code", "code")) == "javascript"
    assert set(said) >= {("ssh", "command"), ("postgres", "query"), ("mysql", "query"), ("graphql", "query"), ("sendEmail", "html")}
    assert set(said.values()) == {True}


def test_the_api_lists_the_steps_in_the_reader_s_language(client):
    people, _ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    english = {item["type"]: item for item in client.get("/api/v1/node-types").json()["items"]}
    assert english["manualTrigger"]["label"] == "Manual trigger" and english["if"]["outputs"] == ["true", "false"]
    use_language(client, "cs")
    czech = {item["type"]: item for item in client.get("/api/v1/node-types").json()["items"]}
    assert czech["manualTrigger"]["label"] == "Ruční spuštění" and czech["set"]["label"] == "Nastavit pole"
    assert czech["httpRequest"]["params"][1]["label"] == "URL"
    assert client.get("/api/v1/node-types", headers=API).status_code == 200


def test_choices_have_labels_in_the_reader_s_language(client):
    people, _ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    use_language(client, "cs")
    steps = {item["type"]: item for item in client.get("/api/v1/node-types").json()["items"]}
    combine = {param["name"]: param for param in steps["if"]["params"]}["combine"]
    assert combine["choices"] == [{"value": "all", "label": "Všechny podmínky"}, {"value": "any", "label": "Aspoň jedna podmínka"}]
    method = {param["name"]: param for param in steps["httpRequest"]["params"]}["method"]
    assert method["choices"][0] == {"value": "GET", "label": "GET"}


def test_long_texts_take_lines():
    """Review of plan 22: a text written over lines (an email, a query, a command) has a field of lines in the
    editor; the others one line."""
    long = {("sendEmail", "text"), ("sendEmail", "html"), ("graphql", "query"), ("postgres", "query"),
            ("mysql", "query"), ("ssh", "command")}
    for type_name, name in long:
        param = next(one for one in nodes.REGISTRY[type_name].params if one["name"] == name)
        assert param["kind"] == "text" and param.get("lines", 0) >= 4, (type_name, name)
    assert all(param.get("lines", 0) in (0, *range(4, 13)) and (not param.get("lines") or param["kind"] == "text")
               for step in nodes.REGISTRY.values() for param in step.params)


def test_a_field_shown_only_for_a_choice_names_a_choice_of_its_own_step():
    """A field that applies only to some choices is shown only then (the owner, 3. 12.: Schedule showed Every and
    Unit at a time too): shown_when names choices of the same step and values among them."""
    seen = set()
    for step in nodes.REGISTRY.values():
        by_name = {param["name"]: param for param in step.params}
        for param in step.params:
            when = param.get("shown_when") or {}
            for name, values in [pair for one in (when if isinstance(when, list) else [when]) for pair in one.items()]:
                kind = by_name[name]["kind"]  # or a switch, on or off (plan 35: Approval's Expires, Remind once)
                assert (kind in ("choice", "choices") and set(values) <= set(by_name[name]["choices"])) \
                    or (kind == "switch" and set(values) <= {True, False}), (step.type, param["name"])
                seen.add((step.type, param["name"]))
    assert {("scheduleTrigger", "every"), ("scheduleTrigger", "unit"), ("scheduleTrigger", "at"),
            ("scheduleTrigger", "days"), ("scheduleTrigger", "custom_days"), ("respondToWebhook", "text"),
            ("respondToWebhook", "json"), ("toFile", "delimiter"), ("toFile", "field"),
            ("fromFile", "header"), ("fromFile", "delimiter"), ("fromFile", "into"),
            ("merge", "field"), ("html", "attribute"), ("emailTrigger", "move_to")} <= seen
    shown = next(one for one in nodes.describe() if one["type"] == "scheduleTrigger")
    assert next(p for p in shown["params"] if p["name"] == "custom_days")["shown_when"] == \
        {"mode": ["at"], "days": ["custom"]}
