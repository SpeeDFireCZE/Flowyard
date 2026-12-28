# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 58, Task 1 (spec 2026-12-06 workflow export; the owner, 6. 12.: between instances, without credentials and
internal data such as URLs, only the build of the steps): a workflow's file, anonymized."""
from __future__ import annotations

import re
import time

import pytest

from flowyard import definitions, nodes, workflow_files
from flowyard.projects import Invalid
from tests._engine import definition, edge, node
from tests._speed import slower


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


def test_what_a_step_chose_reads_back_whatever_it_is_called():
    """auth, signature_algorithm and max_tokens hold no secret: emptied as one, no file with a Webhook was read back."""
    steps, kept = [], {}
    for kind, step in sorted(nodes.REGISTRY.items()):
        for param in step.params:
            values = {"choice": param.get("choices"), "number": [7, 2.5], "switch": [True, False]}.get(param["kind"], [])
            for value in values:
                steps.append(node(f"n{len(steps)}", kind, "Step", {param["name"]: value}))
                kept[steps[-1]["id"]] = {param["name"]: value}
    steps.append(node("j", "jira", "Tell", {"operation": "notify", "to": "reporter, watchers, eva@example.com"}))
    for chunk in (steps[at:at + 200] for at in range(0, len(steps), 200)):
        _name, back = workflow_files.read_file(workflow_files.to_file("X", definition(chunk, []), structure_only=False))
        errors, _unfinished = definitions.check(back, full=False)
        assert [one for one in errors if one.message == definitions.BAD_VALUE] == []
        assert all({**one["params"], **kept[one["id"]]} == one["params"] for one in back["nodes"] if one["id"] != "j")
    assert "eva" not in back["nodes"][-1]["params"]["to"] and "reporter, watchers" in back["nodes"][-1]["params"]["to"]


@pytest.mark.parametrize(("kind", "auth"), [("webhookTrigger", "token"), ("formTrigger", "password")])
def test_a_file_of_1_2_2_reads_back_and_leaves_no_start_open(kind, auth):
    written = workflow_files.to_file("Orders", definition([node("w", kind, "Start", {"path": "in"})], []), structure_only=False)
    params = written["definition"]["nodes"][0]["params"]
    params.update({"path": "", "auth": "", **({"signature_algorithm": "", "signature_encoding": ""} if kind == "webhookTrigger" else {})})
    _name, back = workflow_files.read_file(written)
    assert back["nodes"][0]["params"] == {"path": "", "auth": auth}


@pytest.mark.parametrize("kind", [kind for kind in nodes.REGISTRY if not kind.startswith("package")])
def test_a_file_whose_steps_leave_out_their_parameters_is_read(kind):
    """37 kinds of step were a server error; 1.2.2 read them all."""
    step = {"id": "h", "name": "Call", "type": kind, "position": [0, 0]}
    _name, read = workflow_files.read_file({"format": 1, "kind": workflow_files.KIND, "name": "Bare",
                                            "definition": {"engine_version": 1, "nodes": [step], "edges": [], "settings": {}}})
    assert read["nodes"][0]["type"] == kind and isinstance(read["nodes"][0]["params"], dict)


def test_the_file_reads_back_and_refuses_what_is_not_one():
    written = workflow_files.to_file("Invoices", _flow(), structure_only=False)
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
                                     structure_only=True)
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
        "bearer": "Authorization: Bearer " + "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJ"
                  + "zdWIiOiIxIn0.c2lnbmF0dXJlLXNlY3JldA",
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
    secret = ("see https://hooks.slack" + ".com/services/T0/B0/X and Bearer " + "eyJ"
              + "hbGciOiJIUzI1NiJ9.e30.c2lnbmF0dXJl")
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


@pytest.mark.parametrize("text", ["{{" * 100_000, "a" * 200_000, "a-" * 100_000, "a." * 100_000, "a:" * 100_000,
                                  "1." * 100_000])
def test_a_long_crafted_text_is_cleaned_in_linear_time(text):  # GitHub's code scanning of 1.2.0 (polynomial ReDoS)
    started = time.monotonic()
    workflow_files._without_addresses(text)
    assert time.monotonic() - started < 2 * slower()


def test_a_long_crafted_address_field_is_cleaned_in_linear_time():  # GitHub's code scanning of 1.2.0
    started = time.monotonic()
    workflow_files._scrubbed("{{" * 100_000, "url")
    assert time.monotonic() - started < 2 * slower()


@pytest.mark.parametrize("text", [
    "1.https://hooks.example.org/services/T0/B0/SECRETxyz", "-https://hooks.example.com/hook/abcSECRET",
    "--server-db01.corp.local", "-hdb01.corp.local", "see ...db01.corp.local",
    "x-ghp_" + "abcdefghijklmnopqrstuvwxyz0123", "key-AKIA" + "IOSFODNN7EXAMPLE", "a-sk-abcdefghijklmnop",
    "id-aB3dE5gH7jK9mN1p" + "Q3sT5vW7yZ9bC1dE3", "t.eyJhbGciOi.eyJzdWIiOi.abcdefgh"])
def test_an_address_or_a_token_glued_to_a_dash_a_dot_or_a_digit_goes_too(text):  # code review of 1.2.1
    cleaned = workflow_files._without_addresses(f"before {text} after")
    assert cleaned.startswith("before ") and cleaned.endswith(" after")
    for secret in ("SECRET", "hooks", "db01", "corp", "ghp_", "AKIA", "sk-abcdefgh", "aB3dE5gH7", "eyJ"):
        assert secret not in cleaned, cleaned


def test_words_that_only_look_alike_stay():  # no host nor token: a property chain, a word with sk- inside it
    for text in ("item.json.name", "risk-assessment-template", "steps.get.json", "version 1.2.3"):
        assert workflow_files._without_addresses(text) == text



def test_a_bearer_s_token_goes_also_when_a_host_is_glued_before_the_word():  # code review of 1.2.1
    assert "abcdefghijkl" not in workflow_files._without_addresses("x.comBearer abcdefghijkl")


@pytest.mark.parametrize(("text", "gone"), [
    ("alice@acme.fr,bob@acme.fr", ("alice", "bob", "acme")), ("alice@example.com;bob@example.com", ("bob", "example")),
    ('["alice@acme.fr","bob@acme.fr"]', ("alice", "bob", "acme")),
    ('{"to":"alice@acme.fr","cc":"bob@acme.fr"}', ("alice", "bob", "acme")),
    ("a@acme.fr,b@acme.fr,c@acme.fr,d@acme.fr", ("acme",)), ('https://x.com/a"<john.smith@acme.fr>', ("john", "acme")),
    ("ops@acme.fr-http://localhost:5678/webhook/SECRETPATH", ("SECRET", "localhost")),
    ("fe80::1:2:3-https://hooks.example.org/services/T0/B0/SECRETxyz", ("SECRET", "hooks")),
    ("api.example.com.ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789", ("ghp", "abcdefghijklmnop")),
    ("Bearer john.smith@acme.fr", ("john", "acme")),
    ('{"email":"john@acme.fr","webhook":"https://hooks.example.org/services/T/B/SECRET"}', ("SECRET", "john")),
    ('"https://user:pw@hooks.example.com/hook/SECRETPATH"', ("SECRET", "user:pw"))])
def test_addresses_in_lists_and_glued_together_all_go(text, gone):  # security review of 1.2.1
    cleaned = workflow_files._without_addresses(text)
    assert not [one for one in gone if one in cleaned], cleaned


@pytest.mark.parametrize("text", ["@" * 200_000, "a@" * 100_000, "://" * 60_000, "eyJ-" * 50_000, "a,b@c.de;" * 20_000])
def test_more_crafted_texts_are_cleaned_in_linear_time(text):
    started = time.monotonic()
    workflow_files._without_addresses(text)
    assert time.monotonic() - started < 2 * slower()


# 1.1.2's cleaning, kept here as what the cleaning must take at least (security review of 1.2.1): every character it
# found in one piece of a text, the cleaning takes out too
_OLD_BARE_HOST = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:com|net|org|io|cz|sk|de|eu|at|ch|pl|uk|"
                            r"us|local|lan|internal|corp|home|intranet|dev|app|cloud)\b", re.IGNORECASE)
_OLD_TOKEN = re.compile(r"(?<=Bearer )[A-Za-z0-9._~+/=-]{8,}"
                        r"|\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"
                        r"|\b(?:sk|pk|rk)-[A-Za-z0-9_-]{12,}"
                        r"|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"
                        r"|\bxox[abposr]-[A-Za-z0-9-]{8,}"
                        r"|\bAKIA[0-9A-Z]{16}\b|\bglpat-[A-Za-z0-9_-]{16,}"
                        r"|\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[A-Z])[A-Za-z0-9_-]{32,}\b")
_OLD_ADDRESS = re.compile(r"[a-z][a-z0-9+.-]*://[^\s\"'`<>{}]*|[^\s@{}]+@[^\s@{}]+\.[a-z]{2,}"
                          r"|\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){3,7}\b", re.IGNORECASE)


def _taken(text, rounds, whole_only=False):
    """The places of `text` the rounds take out: each round a list of (start, end) in what is left. `whole_only`: only
    what a round found in one piece of the text as it came (1.1.2 took out one kind after another, so a later kind
    found runs glued over what an earlier one took: such a run held no address nor token in the text as it came)."""
    places, taken = list(range(len(text))), set()
    for spans_of in rounds:
        gone = set()
        for start, end in spans_of(text):
            gone.update(range(start, end))
            found = places[start:end]
            if found and (not whole_only or found == list(range(found[0], found[-1] + 1))):
                taken.update(found)
        text = "".join(char for at, char in enumerate(text) if at not in gone)
        places = [place for at, place in enumerate(places) if at not in gone]
    return taken


def _old_taken(text):
    return _taken(text, [lambda now, pattern=pattern: [one.span() for one in pattern.finditer(now)]
                         for pattern in (_OLD_ADDRESS, _OLD_BARE_HOST, _OLD_TOKEN)], whole_only=True)


def _new_taken(text):
    return _taken(text, [workflow_files._spans] * workflow_files.MAX_PASSES)


def test_the_cleaning_takes_at_least_what_1_1_2_s_took():  # security review of 1.2.1
    import random

    pieces = ["Bearer ", "eyJ", "abcde", ".", "-", "_", ",", ";", '"', "<", ">", "(", "ghp_", "sk-", "AKIA",
              "IOSFODNN7EXAMPLE", "xoxb-", "glpat-", "db01", "corp", "local", ".com", ".fr", "example", "https://",
              "http://", "hooks", "/x/", "SECRET", "@", "user", "1", "2.", "{", "}", ":", "::1", "10.0.0.5", "x", "Q",
              "9", "=", "+", "aB3dE5gH7jK9mN1pQ3" + "sT5vW7yZ9bC1dE3fG", "alice", "acme", " "]
    generator = random.Random(12)
    for _ in range(4000):
        text = "".join(generator.choice(pieces) for _ in range(generator.randint(1, 14)))
        missed = _old_taken(text) - _new_taken(text)
        assert not missed, (text, workflow_files._without_addresses(text))


@pytest.mark.parametrize("text", ['@app.route("/x")\nreturn 1', "@pytest.mark.slow", "ask @jan.novak about it",
                                  "const surveyJson = item.json.surveyJson.answers;", "monkeyJump.a.b", "keyJ.a.b"])
def test_code_with_an_at_or_a_name_holding_eyj_stays(text):  # code review of 1.2.1: no address, no token there
    assert workflow_files._without_addresses(text) == text


def test_a_host_s_whole_run_goes():  # code review of 1.2.1: what is glued after its top-level name too
    assert workflow_files._without_addresses("host db01.corp.local-backup ok") == "host  ok"
    assert "prod01" not in workflow_files._without_addresses("at api.acme.com-prod01 now")


def test_an_address_whose_name_is_an_expression_goes_too():  # code review of 1.2.1, important
    assert workflow_files._without_addresses("{{ $json.login }}@acme-internal.fr") == "{{ $json.login }}"
    cleaned = workflow_files._without_addresses("To {{ $json.a }}{{ $json.b }}@acme.cz, thanks")
    assert "acme" not in cleaned and cleaned.endswith(" thanks")  # the run of the address goes whole


@pytest.mark.parametrize("token", ["eyJhbGciOiJub25lIn0." + "eyJzdWIiOiJhbGljZSJ9.",  # unsigned: no third part
                                   "x_eyJhbGciOiJI." + "eyJzdWIiOiIx.abcdefgh"])  # glued after _
def test_an_unsigned_jwt_and_one_glued_after_an_underscore_go(token):  # code review of 1.2.1
    assert "eyJ" not in workflow_files._without_addresses(f"key {token} end")


def test_a_property_chain_after_a_top_level_name_stays_as_in_1_1_2():  # code review of 1.2.1
    assert workflow_files._without_addresses("$json.app.name and x") == "$.name and x"


def test_a_bearer_s_token_goes_with_an_address_glued_to_it():  # 1.1.2 took the token after the address it removed
    assert "abcdexlocal" not in workflow_files._without_addresses("Bearer fe80:::abcdexlocal@abcdef end")
