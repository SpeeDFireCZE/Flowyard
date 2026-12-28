# SPDX-License-Identifier: AGPL-3.0-or-later
"""Secrets typed into the nodes of a file from n8n (plan 89, task 8): none in a note, none in a call that can go without, and
one that stays in a step is said. The keys are put together here, so that no text of this file looks like one."""
from __future__ import annotations

import json
import time

import pytest

from flowyard.foreign.typed import names_a_secret
from tests._speed import slower
from tests.test_foreign_review import came
from tests.test_foreign_import import _links, _node
from tests.test_foreign_steps import one

LONG = "Zx81" * 9  # as if a machine had made it
BOT = "1234567890" + ":" + "Ab3" * 12
KEY = "-----BEGIN " + "PRIVATE KEY-----\nTYPED\nmore TYPED\n-----END " + "PRIVATE KEY-----"
HOOK = "hooks.slack.com" + "/services/" + "T0TYPED/B0TYPED/" + LONG
DISCORD = "discord.com" + "/api/webhooks/" + "123456789012345678/" + LONG
SIGNED = "ey" + "JTYPED" + LONG + "." + LONG + "." + LONG


# --- a note -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("given", [
    {"text": "Authorization: Splunk TYPED\nkept"}, {"text": "Cookie: session=TYPED; lang=TYPED\nkept"}, {"text": "API Key: TYPED\nkept"},
    {"command": 'curl -H "Authorization: Splunk TYPED" https://a.example.com/kept'}, {"command": "sshpass -p TYPED ssh kept"},
    {"command": "tool --password TYPED kept"}, {"command": "tool --api-key='TYPED' kept"}, {"command": "curl -u bob:TYPED https://a.example.com/kept"},
    {"command": "curl --user 'bob:TYPED' kept"}, {"command": "mysql -h kept -pTYPED"}, {"command": "export DB_PASSWORD=TYPED; kept"},
    {"key": KEY, "b": "kept"}, {"password": "TYPED" * 2000, "b": "kept"}, {"text": 'password: "' + "TYPED " * 1000 + '" kept'},
    {"text": '{"password": "TYPED\\"TYPED", "kept": 1}'}, {"text": '{"a": "{\\"password\\": \\"TYPED\\", \\"kept\\": 1}"}'},
    {"url": "https://TYPED@a.example.com/kept"}, {"url": "https://bob:TYPED@kept.example.com/"}, {"url": "https://bob:TY" + "@PED@kept.example.com"},
    {"text": "={{ { password: 'TYPED', id: $json.kept } }}"}, {"text": "={{ $json.kept + ' password=TYPED ' }}"}, {"text": "={{ 'https://bob:TYPED@a.example.com/' + $json.kept }}"},
    {"headers": [{"name": "X-Auth-Key", "value": "TYPED"}, {"name": "kept", "value": "1"}]}, {"headers": [{"name": "Cookie", "value": "a=TYPED"}, {"name": "kept", "value": "1"}]},
    {"headers": [{"name": "Authorization", "value": "=Bearer {{ $json.kept }}{{ 'TYPED' }}"}]}, {"private key": "TYPED", "b": "kept"}, {"text": '"password": "TYPED-{{ $json.kept }}"'},
    {"fields": [{"fieldId": "password", "fieldValue": "TYPED"}, {"fieldId": "kept", "fieldValue": "1"}]}, {"url": "https://TYPED:@kept.example.com/"}, {"text": "Authorization: GenieKey TYPED\nkept"},
    # rows of other names, and what is held deeper
    {"rows": [{"key": "password", "val": "TYPED"}, {"key": "kept", "val": "1"}]}, {"rows": [{"column": "password", "value": "TYPED"}, {"column": "kept", "value": "1"}]},
    {"rows": [{"columnName": "api_key", "columnValue": "TYPED"}], "b": "kept"}, {"rows": [{"parameter": "=password", "content": "TYPED"}], "b": "kept"}, {"password": {"text": "TYPED", "kept": 1}}, {"token": ["TYPED"], "b": "kept"},
    # XML, SQL, commands
    {"body": "<login><user>kept</user><password>TYPED</password></login>"}, {"body": '<wsse:Password Type="x">TYPED</wsse:Password><kept/>'}, {"body": "<api_key><![CDATA[TYPED]]></api_key>kept"},
    {"query": "ALTER USER kept WITH PASSWORD 'TYPED'"}, {"query": "CREATE USER kept IDENTIFIED BY 'TYPED'"}, {"command": "docker login -u kept -p TYPED a.example.com"}, {"command": "redis-cli -h kept -a TYPED ping"},
    {"command": "ldapsearch -D cn=kept -w TYPED"}, {"command": "smbclient //kept/b -U bob%TYPED"}, {"command": "echo TYPED | sudo -S kept"}, {"command": "echo 'bob:TYPED' | chpasswd; kept"},
    # programs and expressions
    {"jsCode": "headers['X-Api-Key'] = 'TYPED'; kept"}, {"token": "={{ $json.kept ? 'TYPED' : '' }}"}, {"token": "={{ $json.kept ? $json.a ? 'x' : 'TYPED' : 'TYPED too' }}"}, {"text": "={{ { token: $json.kept || 'TYPED', a: 'kept' } }}"},
    {"text": "=token={{ 'TYPED' }}&a=kept"}, {"url": "=https://a.example.com/?token={{ $json.a || 'TYPED' }}&a=kept"}, {"text": "=Authorization: Bearer {{ 'TYPED' }}\nkept"},
    # in other words
    {"url": "https://a.example.com/?api%5Fkey=TYPED&a=kept"}, {"url": f"https://a.example.com/?X-Amz-Signature=TYPED{LONG}&a=kept"}, {"url": f"https://a.example.com/?appid=TYPED{LONG}&a=kept"},
    {"text": "heslo: TYPED\nkept"}, {"heslo": "TYPED", "b": "kept"}, {"text": f"kept Bearer TYPED{LONG} there"}, {"headers": [{"name": "X-Auth", "value": "TYPED"}, {"name": "X-Session-Id", "value": "TYPED"}], "b": "kept"}])
def test_none_stands_in_a_note(given):
    _made, notes, _said = one("someoneElses", given)
    assert "TYPED" not in notes and "PED@" not in notes and list(given)[0] in notes and "kept" in notes, notes


@pytest.mark.parametrize("look", [BOT, HOOK, DISCORD, SIGNED, LONG])
def test_one_is_known_by_its_look_or_its_place(look):
    urls = {BOT: f"https://api.telegram.org/bot{BOT}/sendMessage?chat=kept", LONG: f"https://maps.example.com/?key={LONG}&q=kept", SIGNED: f"kept {SIGNED} kept"}
    given = urls.get(look, f"https://{look}?kept=1")
    _made, notes, _said = one("someoneElses", {"url": given})
    assert look not in notes and look[-20:] not in notes and "kept" in notes


@pytest.mark.parametrize("plain", [
    "https://api.example.com?at=10:30" + "&mail=ada@example.org", "mailto:ada@example.org", "https://a.example.com/@ada/x:y", "Password: {{ $json.pw }}", "key=PROJ-1",
    "https://a.example.com/?key=PROJ-1", "basic subscription of a customer", "https://{{ $json.user }}:{{ $json.pw }}@a.example.com/"])
def test_what_is_none_stays_as_it_is(plain):
    _made, notes, _said = one("someoneElses", {"text": f"={plain}"})
    assert plain in notes


def test_more_names_of_one():
    secret = ["X-Auth-Key", "api key", "API Key", "access_key", "Cookie", "Set-Cookie", "signing key", "client key", "account-key", "license key"]
    plain = ["key", "issue key", "primary key", "keyboard", "cookiecutter", "author", "monkey", "sort_key", "keys"]
    assert [name for name in [*secret, *plain] if names_a_secret(name)] == secret


@pytest.mark.parametrize("odd", ["a" * 1_900_000, "a=" * 900_000, '"' * 1_900_000, 'password="' * 190_000, "password:" * 210_000, "://a:" * 380_000, "ey" + "J" * 1_900_000,
                                 "--password " * 170_000, "{{ 'a' " * 270_000, "{{ 'a' }}" * 200_000, "-----BEGIN " * 170_000, "/bot1" * 380_000, "a b " * 470_000, "Bearer " * 270_000, "<password>" * 190_000, "<a " * 600_000, "echo a|" * 270_000, "password '" * 190_000, "{{ a ? 'b' : " * 140_000, "token={{ 'a' }}" * 120_000, "ldapsearch -w" * 140_000,
                                 "token=" + "Bearer " * 270_000, "{{ { token: " + "a || " * 380_000, "{{ " + "'a' :" * 380_000])
def test_a_long_text_takes_no_time(odd):
    from flowyard.foreign import typed

    began = time.monotonic()
    typed.hidden({"text": f"={odd}"})
    assert time.monotonic() - began < 3 * slower()


@pytest.mark.parametrize("odd", [" " * 1_900_000, "Bearer " * 270_000, "a " * 900_000, "\t" * 1_900_000 + "x", "a=" * 900_000, "{{ $json.a }} " * 130_000])
def test_a_long_secret_takes_no_time(odd):
    """Blanks under the name of one were read anew from each of them: forty thousand held the whole server for minutes."""
    from flowyard.foreign import typed

    began = time.monotonic()
    typed.hidden({"password": f"={odd}", "Cookie": odd, "text": f"={{{{ {{ token: '{odd}' }} }}}}"})
    typed.names_in({"password": odd, "command": f"password='{odd}'"})
    assert time.monotonic() - began < 6 * slower()


def test_an_address_of_many_sign_ins_takes_no_time():
    """It was cut anew for each of them: 1.9 MB took 22 seconds."""
    from flowyard.foreign.typed import without_sign_in

    began = time.monotonic()
    assert without_sign_in("http://a:b@c" * 150_000) == ("http://c" * 150_000, True)
    assert time.monotonic() - began < 3 * slower()


# --- a call -----------------------------------------------------------------------------------------------------------

def called(**given):
    (kind, params), notes, _said = one("httpRequest", {"url": "https://a.example.com/", **given}, 4.2)
    assert kind == "httpRequest"
    return params, notes


def test_an_address_with_a_mail_in_it_goes_where_it_went():
    """The critical one: everything up to the @ was taken for a name and a password, and the call went to example.org."""
    for address in ("https://api.example.com?at=10:30" + "&mail=ada@example.org", "https://api.example.com/x:y/@ada", "https://api.example.com/#a:b@c"):
        params, notes = called(url=address)
        assert params["url"] == address and "password" not in notes
    for address, left in (("https://bob:TY" + "@PED@a.example.com/x?m=a@b", "https://a.example.com/x?m=a@b"), ("https://TYPED@a.example.com/x", "https://a.example.com/x"),
                          ("=https://{{ $json.user }}:TYPED@a.example.com/{{ $json.a }}", "https://a.example.com/{{ json.a }}")):
        params, notes = called(url=address)
        assert params["url"] == left and "password was typed into url" in notes and "TYPED" not in notes
    params, notes = called(url="=https://{{ $json.user }}:{{ $json.pw }}@a.example.com/")
    assert params["url"] == "https://{{ json.user }}:{{ json.pw }}@a.example.com/"


def test_a_body_made_by_one_expression_sends_the_secret_not_its_name():
    body = {"method": "POST", "sendBody": True, "specifyBody": "json"}
    params, notes = called(**body, jsonBody='={{ { "password": "TYPED", "id": $json.id } }}')
    assert params["body"] == {"password": "{{ secret }}", "id": "{{ json.id }}"} and "typed into password" in notes
    params, _notes = called(**body, jsonBody='={{ JSON.stringify({ token: "TYPED", id: $json.id }) }}')
    assert params["body"] == {"token": "{{ secret }}", "id": "{{ json.id }}"}
    params, _notes = called(**body, jsonBody='={ "password": "{{ \'TYPED\' }}", "id": {{ $json.id }} }')
    assert params["body"] == {"password": "{{ secret }}", "id": "{{ json.id|fromjson }}"}


def test_secrets_of_a_call_wherever_they_stand():
    row = {"sendHeaders": True, "headerParameters": {"parameters": [{"name": "Authorization", "value": "={{ 'Bearer TYPED' }}"}, {"name": "Accept", "value": "text/plain"}]}}
    params, notes = called(**row)
    assert params["headers"] == [{"name": "Authorization", "value": "{{ secret }}"}, {"name": "Accept", "value": "text/plain"}] and "typed into Authorization" in notes
    for name in ("X-Auth-Key", "Cookie"):
        params, notes = called(sendHeaders=True, headerParameters={"parameters": [{"name": name, "value": "TYPED"}]})
        assert params["headers"] == [{"name": name, "value": "{{ secret }}"}] and f"typed into {name}" in notes
    params, notes = called(sendHeaders=True, headerParameters={"parameters": [{"name": "Authorization", "value": "=Bearer {{ $json.t }}"}]})
    assert params["headers"] == [{"name": "Authorization", "value": "Bearer {{ json.t }}"}] and "password" not in notes
    for address, left in ((f"https://api.telegram.org/bot{BOT}/sendMessage", "https://api.telegram.org/bot{{ secret }}/sendMessage"), (f"https://{HOOK}", "https://hooks.slack.com/{{ secret }}"),
                          (f"https://{DISCORD}?wait=true", "https://discord.com/api/webhooks/{{ secret }}?wait=true"), (f"https://a.example.com/?key={LONG}&q=1", "https://a.example.com/?key={{ secret }}&q=1")):
        params, notes = called(url=address)
        assert params["url"] == left and "password was typed" in notes and LONG not in notes, address
    params, notes = called(url="https://a.example.com/?key=PROJ-1")
    assert params["url"] == "https://a.example.com/?key=PROJ-1" and "password" not in notes


def test_secrets_of_a_call_in_rows_and_expressions():
    """Each went out as it was typed, and nothing said so."""
    params, notes = called(url="=https://a.example.com/?token={{ 'TYPED' }}&a={{ $json.a }}")
    assert params["url"] == "https://a.example.com/?token={{ secret }}&a={{ json.a }}" and "typed into token" in notes
    params, notes = called(url="=https://a.example.com/?token={{ $json.t || 'TYPED' }}")
    assert "TYPED" not in params["url"] and "secret" in params["url"] and "typed into token" in notes
    body = {"method": "POST", "sendBody": True, "specifyBody": "json"}
    params, notes = called(**body, jsonBody='{"fields": [{"name": "password", "value": "TYPED"}, {"name": "id", "value": "1"}], "all": {"key": "api_key", "value": "TYPED"}}')
    assert params["body"] == {"fields": [{"name": "password", "value": "{{ secret }}"}, {"name": "id", "value": "1"}], "all": {"key": "api_key", "value": "{{ secret }}"}} and "typed into password, api_key" in notes
    for name, value in (("key", LONG), ("appid", LONG), ("token", "TYPED")):
        params, notes = called(sendQuery=True, queryParameters={"parameters": [{"name": name, "value": value}]})
        assert params["query"] == [{"name": name, "value": "{{ secret }}"}] and f"typed into {name}" in notes
    for name, value in (("key", "PROJ-1"), ("key", "={{ $json['order number 2026'] }}"), ("X-Auth-User", "bob")):
        params, notes = called(sendQuery=True, queryParameters={"parameters": [{"name": name, "value": value}]})
        assert "secret" not in params["query"][0]["value"] and "password" not in notes
    for name in ("X-Auth", "X-Session-Id"):
        params, notes = called(sendHeaders=True, headerParameters={"parameters": [{"name": name, "value": "TYPED"}]})
        assert params["headers"] == [{"name": name, "value": "{{ secret }}"}] and f"typed into {name}" in notes
    params, notes = called(sendHeaders=True, headerParameters={"parameters": [{"name": "Authorization", "value": "={{ $json.live ? 'Bearer TYPED' : $json.other }}"}]})
    assert params["headers"] == [{"name": "Authorization", "value": "{{ secret if json.live else json.other }}"}] and "typed into Authorization" in notes


@pytest.mark.parametrize(("given", "written"), [
    ("=Bearer {{ $('Get token').item.json.access_token }}", 'Bearer {{ origin["Get token"].access_token }}'), ("={{ $json['api token'] }}", '{{ json["api token"] }}'), ("={{ 'Bearer ' + $json['api token'] }}", 'Bearer {{ json["api token"] }}'),
    ("={{ $json.a == 'x' ? $json.b : $json.c }}", '{{ json.b if json.a is alike "x" else json.c }}'), ("={{ $json.t.replace('abc', 'def') }}", '{{ json.t.replace("abc", "def", 1) }}'), ("={{ $json.all.split('and')[0] }}", '{{ json.all.split("and")[0] }}'),
    ("={{ $json.a ? $json.token : $json['other token'] }}", '{{ json.token if json.a else json["other token"] }}'), ("={{ 'Bearer' + ' ' + $json.t }}", None), ("={{ 'key=' + $json.k }}", None), ("={{ $json.t || '' }}", None)])
def test_a_name_in_an_expression_is_no_secret(given, written):
    """The token an earlier step fetched is what most calls send: its step's name was taken for a typed one, origin[secret]."""
    steps, notes, _definition = came([_node("Start", "manualTrigger"), _node("Get token", "noOp"), _node("Call", "httpRequest", {
        "url": "https://a.example.com/", "sendHeaders": True, "headerParameters": {"parameters": [{"name": "Authorization", "value": given}]}}, 4.2)], _links(("Start", "Get token"), ("Get token", "Call")))
    [header] = steps["Call"]["params"]["headers"]
    assert "secret" not in header["value"] and written in (None, header["value"]) and "password" not in notes.get("Call", ""), header
    _made, placed, _said = one("someoneElses", {"headers": [{"name": "Authorization", "value": given}]})
    assert "\u2022" not in placed and "\\u2022" not in placed, placed


def test_a_part_of_a_secret_is_left_and_said():
    params, notes = called(sendHeaders=True, headerParameters={"parameters": [{"name": "Authorization", "value": "=Basic TYPED{{ $json.t }}"}]})
    assert params["headers"][0]["value"] == "Basic TYPED{{ json.t }}" and "Authorization may be another password" in notes and "TYPED" not in notes


# --- any other step ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("kind", "given", "version", "named"), [
    ("set", {"assignments": {"assignments": [{"name": "apiKey", "value": "TYPED", "type": "string"}]}}, 3.4, "apiKey"),
    ("ssh", {"command": "curl -u bob:TYPED https://a.example.com/"}, 1, "command"), ("ssh", {"command": "tool --password TYPED"}, 1, "command"),
    ("respondToWebhook", {"respondWith": "json", "responseBody": '{"token": "TYPED"}', "options": {}}, 1.1, "token"),
    ("respondToWebhook", {"respondWith": "text", "responseBody": "x", "options": {"responseHeaders": {"entries": [{"name": "Set-Cookie", "value": "a=TYPED"}]}}}, 1.1, "Set-Cookie"),
    ("code", {"jsCode": "const token = 'TYPED';\nreturn items;"}, 2, "code"), ("code", {"jsCode": "return [{ json: { password: $json.a ? 'TYPED' : '' } }];"}, 2, "code"), ("ssh", {"command": "redis-cli -a TYPED ping"}, 1, "command"),
    ("respondToWebhook", {"respondWith": "json", "responseBody": '{"fields": [{"key": "password", "value": "TYPED"}]}', "options": {}}, 1.1, "password"),
    ("postgres", {"operation": "insert", "table": "users", "columns": {"mappingMode": "defineBelow", "value": {"name": "bob", "password": "TYPED"}}}, 2.5, "password"),
    ("mySql", {"operation": "update", "table": "users", "dataMode": "defineBelow", "columnToMatchOn": "id", "valueToMatchOn": 5, "valuesToSend": {"values": [{"column": "api_key", "value": "TYPED"}]}}, 2.4, "api_key"), ("postgres", {"operation": "executeQuery", "query": "ALTER USER bob PASSWORD='TYPED'"}, 2.5, "query")])
def test_one_that_stays_in_a_step_is_said(kind, given, version, named):
    _made, notes, _said = one(kind, given, version)
    assert f"{named} may hold a typed password" in notes and "TYPED" not in notes


@pytest.mark.parametrize(("kind", "given", "version"), [
    ("set", {"assignments": {"assignments": [{"name": "token", "value": "={{ $json.t }}", "type": "string"}, {"name": "note", "value": "Your password: see the letter", "type": "string"}]}}, 3.4),
    ("telegram", {"chatId": "1", "text": "Password: ask Joe"}, 1.2), ("ssh", {"command": "ls -p /tmp"}, 1), ("code", {"jsCode": "const token = items[0].token;"}, 2),
    ("code", {"jsCode": "const kind = $json.a ? 'password' : 'text';\nconst b = { token: items[0].token, name: 'kept' };"}, 2), ("ssh", {"command": "mysql -h db -p shop; docker run -p 80:80 web; grep -w word file"}, 1)])
def test_what_is_none_is_not_said(kind, given, version):
    _made, notes, _said = one(kind, given, version)
    assert "typed password" not in notes


def test_a_file_of_long_texts_is_read_in_time():
    """A text of two megabytes under a name kept the server for three and a half seconds."""
    began = time.monotonic()
    steps, _notes, _definition = came([_node("Start", "manualTrigger"), _node("Odd", "someoneElses", {"text": "a" * 1_900_000})], _links(("Start", "Odd")))
    assert steps["Odd"]["type"] == "code" and time.monotonic() - began < 3 * slower()
    assert json.dumps(steps["Odd"]["params"])
