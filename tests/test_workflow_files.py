# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 58, Task 1 (spec 2026-12-06 workflow export; the owner, 6. 12.: between instances, without credentials and
internal data such as URLs, only the build of the steps): a workflow's file, anonymized."""
from __future__ import annotations

import pytest

from flowyard import workflow_files
from flowyard.projects import Invalid
from tests._engine import definition, edge, node


def _flow():
    hook = node("w", "webhookTrigger", "Hook", {"path": "orders/in", "method": "POST"})
    hook["credentials"] = {"basic": 3}
    hook["settings"] = {"on_failure": {"run": "workflow", "workflow": 7, "set_by": 1}}
    call = node("h", "httpRequest", "Call", {
        "method": "POST", "url": "https://intranet.example.com/api", "timeout_seconds": 30,
        "headers": [{"name": "X-Mail", "value": "ops@example.com"}, {"name": "X-Id", "value": "{{ json.id }}"}],
        "body": {"to": {"host": "10.0.0.5", "note": "plain words"}, "expr": "{{ vars.base_url }}"}},
        settings={"on_error": "continue", "retry": {"max": 2}})
    call["credentials"] = {"auth": 9}
    other = node("r", "runWorkflow", "Other", {"workflow": 42})
    ask = node("a", "approval", "Ask", {"who": "people", "approvers": "1,2", "text": "Approve?"})
    ssh = node("s", "ssh", "Shell", {"command": "ls /srv", "host": "db1.internal"})
    flow = definition([hook, call, other, ask, ssh], [edge("w", "h"), edge("h", "r"), edge("r", "a"), edge("a", "s")])
    flow["settings"] = {"timezone": "Europe/Prague"}
    flow["nodes"][1]["pinned"] = {"main": []}
    return flow


def test_only_the_structure_keeps_the_steps_and_connections_and_no_value():
    out = workflow_files.exported(_flow(), structure_only=True)
    assert [(one["id"], one["type"], one["name"], one["position"]) for one in out["nodes"]] == \
        [(one["id"], one["type"], one["name"], one["position"]) for one in _flow()["nodes"]]
    assert out["edges"] == _flow()["edges"]
    assert all(one["params"] == {} and one["credentials"] == {} for one in out["nodes"])
    assert out["nodes"][1]["settings"] == {"on_error": "continue", "retry": {"max": 2}}  # how it runs stays
    assert out["settings"] == {"timezone": "Europe/Prague"} and "pinned" not in out["nodes"][1]
    assert out["nodes"][0]["settings"] == {}  # the failure action names a workflow of this instance


def test_with_the_settings_nothing_internal_is_left():
    out = {one["id"]: one for one in workflow_files.exported(_flow(), structure_only=False)["nodes"]}
    assert all(one["credentials"] == {} for one in out.values())
    assert out["w"]["params"]["path"] == "" and out["w"]["params"]["method"] == "POST"
    call = out["h"]["params"]
    assert call["url"] == "" and call["method"] == "POST" and call["timeout_seconds"] == 30
    assert call["headers"] == [{"name": "X-Mail", "value": ""}, {"name": "X-Id", "value": "{{ json.id }}"}]
    assert call["body"] == {"to": {"host": "", "note": "plain words"}, "expr": "{{ vars.base_url }}"}
    assert out["r"]["params"]["workflow"] is None and out["a"]["params"]["approvers"] == ""
    assert out["a"]["params"]["text"] == "Approve?" and out["s"]["params"]["host"] == ""
    assert out["s"]["params"]["command"] == "ls /srv"  # a command is no address


def test_the_file_reads_back_and_refuses_what_is_not_one():
    written = workflow_files.to_file("Invoices", _flow(), structure_only=False, version="1.0.0")
    assert written["format"] == 1 and written["kind"] == "flowyard-workflow" and written["structure_only"] is False
    name, flow = workflow_files.read_file(written)
    assert name == "Invoices" and [one["id"] for one in flow["nodes"]] == ["w", "h", "r", "a", "s"]
    for wrong in ({}, {"kind": "flowyard-workflow", "format": 2}, {**written, "definition": {"nodes": "x"}},
                  {**written, "name": ""}, [1], "x"):
        with pytest.raises(Invalid):
            workflow_files.read_file(wrong)


def test_a_step_this_flowyard_does_not_know_is_named():
    written = workflow_files.to_file("X", definition([node("m", "manualTrigger", "Start"),
                                                      node("z", "cloudflareMagic", "Magic")], [edge("m", "z")]),
                                     structure_only=True, version="1.0.0")
    with pytest.raises(Invalid) as refused:
        workflow_files.read_file(written)
    assert "cloudflareMagic" in str(refused.value.problems[0].values)


def test_secrets_and_bare_hosts_never_go_out():
    """Review of plans 55-59, Important 2: a literal secret in a field, in a header or a query, and a host name without
    a scheme are emptied; Minor 6: a text keeps its words, only the address in it goes (Code's code stays)."""
    crypto = node("c", "crypto", "Sign", {"operation": "hmac", "secret": "k3y-literal", "value": "x"})
    call = node("h", "httpRequest", "Call", {"method": "GET", "url": "{{ vars.base }}/x", "headers": [
        {"name": "Authorization", "value": "Bearer abc123"}, {"name": "X-Api-Key", "value": "zzz"},
        {"name": "Accept", "value": "application/json"}], "query": [{"name": "api_key", "value": "q1"},
                                                                   {"name": "page", "value": "2"}]})
    sql = node("q", "postgres", "Query", {"query": "SELECT * FROM orders -- copied from db01.corp.local"})
    code = node("k", "code", "Code", {"code": "const u = 'https://intranet.example.com/x';\\nreturn items;"})
    flow = definition([node("m", "manualTrigger", "Start"), crypto, call, sql, code],
                      [edge("m", "c"), edge("c", "h"), edge("h", "q"), edge("q", "k")])
    flow["comments"] = [{"text": "ask ops@example.com"}]  # no part of a definition (notes are, plan 62)
    out = {one["id"]: one["params"] for one in workflow_files.exported(flow, structure_only=False)["nodes"]}
    assert out["c"]["secret"] == "" and out["c"]["value"] == "x"
    assert out["h"]["headers"] == [{"name": "Authorization", "value": ""}, {"name": "X-Api-Key", "value": ""},
                                   {"name": "Accept", "value": "application/json"}]
    assert out["h"]["query"] == [{"name": "api_key", "value": ""}, {"name": "page", "value": "2"}]
    assert out["h"]["url"] == "{{ vars.base }}/x"  # an expression is no address
    assert "db01.corp.local" not in out["q"]["query"] and out["q"]["query"].startswith("SELECT * FROM orders")
    assert "intranet.example.com" not in out["k"]["code"] and "return items;" in out["k"]["code"]
    assert "comments" not in workflow_files.exported(flow, structure_only=False)  # Minor 7: only the known parts go


def test_a_whole_address_goes_with_its_path_and_query_and_token_shaped_secrets_go_too():
    """Security review of 7. 12.: an address lost only its scheme and its host's first letter, so a webhook's secret
    path, a bot's token and a token in a query went out (MEDIUM); a secret typed into code or a text in a token's shape
    went out as it was (LOW)."""
    texts = {
        "slack": 'await fetch("https://hooks.slack' + '.com/services/T0/B0/SECRETPATH");',
        "discord": "https://discord.com/api/webhooks/123/SECRETTOKEN",
        "telegram": "https://api.telegram.org/botSECRET:TOKEN/send",
        "query": "see https://intranet.acme.xyz/admin?token=abc123 now",
        # the shapes put together here: the publish guard (tests/test_publish.py) takes them for leaks in a file
        "key": 'const apiKey = "' + "sk-" + 'live-1234567890abcdef";',
        "bearer": "Authorization: Bearer " + "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJ" + "zdWIiOiIxIn0.c2lnbmF0dXJlLXNlY3JldA",
        "github": "token " + "ghp" + "_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 here",
        "slack_bot": "xo" + "xb-1234-5678-abcdefSECRET",
    }
    code = node("k", "code", "Code", {"code": "\n".join(texts.values()) + "\nreturn items;"})
    flow = definition([node("m", "manualTrigger", "Start"), code], [edge("m", "k")])
    out = workflow_files.exported(flow, structure_only=False)["nodes"][1]["params"]["code"]
    for secret in ("SECRETPATH", "SECRETTOKEN", "SECRET:TOKEN", "abc123", "intranet.acme", "live-1234567890abcdef",
                   "hbGciOiJIUzI1NiJ9", "_ABCDEFGHIJ", "xb-1234"):
        assert secret not in out, secret
    assert "await fetch(" in out and "const apiKey = " in out and "return items;" in out  # the code's words stay


def _with_notes():
    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", x=200)], [edge("m", "s")])
    secret = "see https://hooks.slack" + ".com/services/T0/B0/X and Bearer " + "eyJ" + "hbGciOiJIUzI1NiJ9.e30.c2lnbmF0dXJl"
    flow["notes"] = [{"id": "n1", "text": secret, "step": "s", "side": "right"},
                     {"id": "n2", "text": "Ask Pavel first", "position": [40, 300]}]
    return flow


def test_notes_go_with_the_steps_settings_cleaned():
    """Plan 62: notes travel with the workflow; their text is cleaned as a field's (Review Focus 5)."""
    out = workflow_files.exported(_with_notes(), structure_only=False)["notes"]
    assert [one["id"] for one in out] == ["n1", "n2"]
    assert (out[0]["step"], out[0]["side"], out[1]["position"]) == ("s", "right", [40, 300])
    assert "hooks.slack" not in out[0]["text"] and "eyJ" not in out[0]["text"] and out[0]["text"].startswith("see")
    assert out[1]["text"] == "Ask Pavel first"


def test_a_structure_only_export_keeps_the_notes_without_their_text():
    out = workflow_files.exported(_with_notes(), structure_only=True)["notes"]
    assert [one["text"] for one in out] == ["", ""] and out[0]["side"] == "right" and out[1]["position"] == [40, 300]
