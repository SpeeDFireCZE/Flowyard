# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 59, Task 1 (spec 2026-12-06 custom steps): a custom step's file and its check. What a stranger's file may
hold: its fields, its operations of blocks (http, script, items), the hosts it may reach; never a secret."""
from __future__ import annotations

import copy

import pytest

from flowyard.custom_steps import format as step_format
from flowyard.net.hosts import host_allowed
from flowyard.projects import Invalid

CLOUDFLARE = {
    "format": 1, "id": "community.cloudflare", "version": "1.2.0", "name": "Cloudflare",
    "description": "Zones and the cache of Cloudflare.", "icon": "httpRequest", "author": "Someone",
    "allowed": {"http": ["api.cloudflare.com"]}, "credential": {"kind": "bearer"},
    "fields": [{"name": "zone", "label": "Zone", "kind": "text", "required": True}],
    "operations": [
        {"name": "zones", "label": "List the zones", "fields": [],
         "blocks": [{"use": "http", "method": "GET", "url": "https://api.cloudflare.com/client/v4/zones",
                     "sign_in": True},
                    {"use": "items", "from": "{{ answer.body.result }}"}]},
        {"name": "purge", "label": "Purge the cache", "fields": ["zone"],
         "blocks": [{"use": "http", "method": "POST", "sign_in": True,
                     "url": "https://api.cloudflare.com/client/v4/zones/{{ params.zone }}/purge_cache",
                     "body": {"purge_everything": True}},
                    {"use": "script", "name": "tidy"}]}],
    "scripts": {"tidy": "return { done: answer.body.success };"},
}


def test_a_good_file_is_taken_as_it_is():
    found = step_format.check(copy.deepcopy(CLOUDFLARE))
    assert found["id"] == "community.cloudflare" and found["version"] == "1.2.0"
    assert [one["name"] for one in found["operations"]] == ["zones", "purge"]


def _with(**changes):
    data = copy.deepcopy(CLOUDFLARE)
    for path, value in changes.items():
        target = data
        *heads, last = path.split("__")
        for head in heads:
            target = target[int(head)] if head.isdigit() else target[head]
        if value is ...:
            del target[last]
        else:
            target[int(last) if last.isdigit() else last] = value
    return data


@pytest.mark.parametrize(("changes", "field"), [
    ({"format": 2}, "format"), ({"id": "Cloudflare"}, "id"), ({"id": "x" * 90 + ".a"}, "id"),
    ({"version": "1.2"}, "version"), ({"name": ""}, "name"),
    ({"allowed": {"http": ["*"]}}, "allowed"), ({"allowed": {"http": ["10.0.0.5"]}}, "allowed"),
    ({"allowed": {"http": ["api.cloudflare.com:8443"]}}, "allowed"), ({"allowed": {"gopher": ["x.example"]}}, "allowed"),
    ({"credential": {"kind": "ssh"}}, "credential"), ({"credential": {"kind": "bearer", "token": "abc"}}, "credential"),
    ({"fields__0__kind": "people"}, "fields"), ({"operations": []}, "operations"),
    ({"operations__0__blocks__0__use": "shell"}, "operations"), ({"operations__1__fields": ["nope"]}, "operations"),
    ({"operations__1__blocks__1__name": "missing"}, "operations"), ({"scripts__tidy": "x" * 20_001}, "scripts"),
    ({"icon": "<svg/>"}, "icon"),
    # review of plans 55-59, Important 3: a field's hint, default and required must be what the editor reads
    ({"fields__0__hint": {"x": 1}}, "fields"), ({"fields__0__hint": ["a"]}, "fields"),
    ({"fields__0__required": "yes"}, "fields"), ({"fields__0__default": {"a": 1}}, "fields"),
    ({"fields__0__label": "Zone {x}"}, "fields"), ({"name": "Cloud {x}"}, "name")])
def test_what_a_file_may_not_hold_is_refused_at_its_part(changes, field):
    with pytest.raises(Invalid) as refused:
        step_format.check(_with(**changes))
    assert field in {problem.field for problem in refused.value.problems}


def test_a_file_never_holds_a_secret_and_unknown_keys_are_refused():
    with pytest.raises(Invalid):
        step_format.check({**copy.deepcopy(CLOUDFLARE), "token": "abc"})
    with pytest.raises(Invalid):
        step_format.check(_with(operations__0__blocks__0__password="x"))
    assert step_format.check(_with(signature=None))["id"]  # reserved for the store


@pytest.mark.parametrize(("host", "allowed", "fits"), [
    ("api.cloudflare.com", ["api.cloudflare.com"], True), ("API.Cloudflare.com", ["api.cloudflare.com"], True),
    ("evil.com", ["api.cloudflare.com"], False), ("a.cloudflare.com", ["*.cloudflare.com"], True),
    ("cloudflare.com", ["*.cloudflare.com"], False), ("x.evilcloudflare.com", ["*.cloudflare.com"], False),
    ("203.0.113.9%.cloudflare.com", ["*.cloudflare.com"], False), ("203.0.113.9<.cloudflare.com", ["*.cloudflare.com"], False)])
def test_a_host_fits_the_list_exactly_or_under_a_star(host, allowed, fits):
    assert host_allowed(host, allowed) is fits


def test_a_choice_s_default_is_one_of_its_choices_and_a_number_s_a_number():
    data = copy.deepcopy(CLOUDFLARE)
    data["fields"] += [{"name": "kind", "label": "Kind", "kind": "choice", "choices": ["a", "b"], "default": "c"}]
    with pytest.raises(Invalid):
        step_format.check(data)
    data["fields"][-1] = {"name": "size", "label": "Size", "kind": "number", "default": "ten"}
    with pytest.raises(Invalid):
        step_format.check(data)
    data["fields"][-1] = {"name": "size", "label": "Size", "kind": "number", "default": 10, "hint": "How many."}
    assert step_format.check(data)["fields"][-1]["default"] == 10


# --- plan 61: protocol blocks, paginate, EdgeGrid -------------------------------------------------------------------

def _files(block, kind="smb", allowed=None):
    return {"format": 1, "id": "community.files", "version": "1.0.0", "name": "Files",
            "allowed": allowed if allowed is not None else {"smb": ["files.example.com"]},
            **({"credential": {"kind": kind}} if kind else {}),
            "operations": [{"name": "run", "label": "Run", "blocks": [block]}]}


SMB_LIST = {"use": "smb", "operation": "list", "path": "{{ params.folder }}"}


def _parts(data):
    with pytest.raises(Invalid) as refused:
        step_format.check(data)
    return " ".join(f"{one.field}: {one.message.format(**one.values)}" for one in refused.value.problems)


def test_protocol_blocks_need_their_credential_kind():
    assert step_format.check(_files(SMB_LIST))["id"] == "community.files"
    assert "smb" in _parts(_files(SMB_LIST, kind="bearer"))
    assert "smb" in _parts(_files(SMB_LIST, kind=None))


def test_ftp_takes_ftp_or_ssh():
    block = {"use": "ftp", "operation": "read", "path": "/in/a.csv"}
    for kind in ("ftp", "ssh"):
        assert step_format.check(_files(block, kind, {"ftp": ["files.example.com"]}))
    assert "ftp" in _parts(_files(block, "smb", {"ftp": ["files.example.com"]}))


@pytest.mark.parametrize("block", [
    {"use": "smb", "operation": "move", "path": "a"}, {"use": "smb", "operation": "list"},
    {"use": "smb", "operation": "list", "path": "a", "shell": "x"}, {"use": "ssh"}, {"use": "sql", "query": ""},
    {"use": "sql", "query": "select 1", "parameters": "{{ [1] }}x" * 30_000}, {"use": "email", "subject": "x"}])
def test_a_protocol_block_of_another_shape_is_refused(block):
    kind = {"smb": "smb", "ssh": "ssh", "sql": "postgres", "email": "smtp"}[block["use"]]
    protocol = {"smb": "smb", "ssh": "ssh", "sql": "sql", "email": "smtp"}[block["use"]]
    assert "operations" in _parts(_files(block, kind, {protocol: ["h.example.com"]}))


def test_hosts_per_protocol_are_checked():
    assert step_format.check(_files(SMB_LIST, allowed={"smb": ["*.example.com"], "http": []}))
    assert "allowed" in _parts(_files(SMB_LIST, allowed={"smb": ["not a host"]}))
    assert "allowed" in _parts(_files(SMB_LIST, allowed={"gopher": ["files.example.com"]}))


def test_paginate_follows_a_block_and_has_a_limit():
    http = {"use": "http", "url": "https://api.example.com/x?page={{ page }}"}
    pages = {"use": "paginate", "start": 1, "more": "{{ answer.body.next }}", "collect": "{{ answer.body.items }}",
             "max": 10}

    def with_blocks(*blocks, scripts=None):
        return {"format": 1, "id": "community.pages", "version": "1.0.0", "name": "Pages",
                "allowed": {"http": ["api.example.com"]}, "scripts": scripts or {},
                "operations": [{"name": "run", "label": "Run", "blocks": list(blocks)}]}

    assert step_format.check(with_blocks(http, pages))
    assert step_format.check(with_blocks(http, {**pages, "more": "next"}, scripts={"next": "return null;"}))
    assert "operations" in _parts(with_blocks(pages, http))  # it repeats the block before it
    assert "operations" in _parts(with_blocks({"use": "items", "from": "{{ json }}"}, pages))
    for wrong in ({"max": 0}, {"max": 101}, {"max": "5"}, {"more": "nope"}, {"collect": 5}):
        assert "operations" in _parts(with_blocks(http, {**pages, **wrong}))


def test_akamai_signs_http_only():
    signed = {"format": 1, "id": "community.edge", "version": "1.0.0", "name": "Edge",
              "allowed": {"http": ["*.luna.akamaiapis.net"]}, "credential": {"kind": "akamai"},
              "operations": [{"name": "run", "label": "Run", "blocks": [
                  {"use": "http", "url": "https://akab-x.luna.akamaiapis.net/papi/v1/groups", "sign_in": True}]}]}
    assert step_format.check(signed)
    assert "smb" in _parts(_files(SMB_LIST, kind="akamai"))
    assert "credential" in _parts(_with(credential={"kind": "ssh"}))  # an http block signs in with no http kind


def test_a_plan_60_file_stays_valid():
    assert step_format.check(copy.deepcopy(CLOUDFLARE)) == CLOUDFLARE


def test_a_host_on_the_local_network_may_be_listed_for_a_protocol_but_not_for_http():
    """Review of plan 61, M7: a NAS, a database or a server of the local network has a single name or an address."""
    for host in ("nas", "postgres", "192.168.1.10"):
        assert step_format.check(_files(SMB_LIST, allowed={"smb": [host]}))
        assert "allowed" in _parts(_files(SMB_LIST, allowed={"smb": ["files.example.com"], "http": [host]}))
    assert "allowed" in _parts(_files(SMB_LIST, allowed={"smb": ["999.1.1.1"]}))
    assert "allowed" in _parts(_files(SMB_LIST, allowed={"smb": ["nas:445"]}))


@pytest.mark.parametrize("kind, default", [
    ("text", "{{ steps }}"), ("text", "a {% if vars %}b{% endif %}"), ("json", {"all": "{{ vars }}"}),
    ("json", ["x", {"deep": ["{{ steps }}"]}]), ("pairs", [{"name": "h", "value": "{{ steps }}"}]),
    ("number", float("inf")), ("number", float("nan"))])
def test_a_default_is_a_plain_value_never_an_expression(kind, default):
    """Security review of 7. 12. (M1): a field's default is evaluated where the step runs, with the other steps' data
    and the project's variables; a field hidden for the operation chosen still was. A default holds no expression
    (and a number is a finite one, L4)."""
    data = copy.deepcopy(CLOUDFLARE)
    data["fields"] += [{"name": "x", "label": "X", "kind": kind, "default": default}]
    with pytest.raises(Invalid):
        step_format.check(data)


@pytest.mark.parametrize(("default", "fits"), [
    ({"tags": ["a"]}, True), (["a"], True), ("a word", True), (7, True), (None, True), ("", True),
    ('{"tags": ["a"]}', False), (' ["a"]', False), ('{"tags": ', False)])
def test_a_json_default_is_the_value_never_its_text(default, fits):
    """Audit of 24. 12. 2026: the maker kept what was typed; Try worked with the object, and every run of the installed
    step, whose version never changes, sent the text."""
    data = copy.deepcopy(CLOUDFLARE)
    data["fields"] += [{"name": "x", "label": "X", "kind": "json", "default": default}]
    if fits:
        assert step_format.check(data)["fields"][-1]["default"] == default
    else:
        assert "not a text of it" in [str(one.message) for one in pytest.raises(Invalid, step_format.check, data).value.problems][0]


@pytest.mark.parametrize("method", [["GET"], {"a": 1}, 7])
def test_an_http_block_s_method_of_another_shape_is_a_problem_not_a_crash(method):
    """Review of 7. 12.: the method's check kept no guard of its type; a list or an object stays a problem."""
    data = copy.deepcopy(CLOUDFLARE)
    data["operations"][0]["blocks"][0]["method"] = method
    with pytest.raises(Invalid):
        step_format.check(data)


# --- audit of 24. 12. 2026 ------------------------------------------------------------------------------------------

def _refused(data):
    with pytest.raises(Invalid) as refused:
        step_format.check(data)
    return {problem.field for problem in refused.value.problems}


def test_what_can_never_work_is_refused():
    """A step that signs in and names no kind of credential was installed: each run said "Choose a credential.", and there
    was no place to choose one."""
    assert _refused(_with(credential=...)) == {"credential"}
    assert _refused(_with(credential=None)) == {"credential"}
    data = _with(credential=...)
    for operation in data["operations"]:
        for block in operation["blocks"]:
            block.pop("sign_in", None)
    assert step_format.check(data)


def test_a_signature_is_null_so_a_token_cannot_hide_in_one():
    assert step_format.check(_with(signature=None))
    assert _refused(_with(signature={"token": "x"})) == _refused(_with(signature="x")) == {"signature"}


@pytest.mark.parametrize("version", ["1.\u0663.0", "\u0661.0.0", "1.0.01"])
def test_a_version_is_written_in_digits_everybody_reads(version):
    """With another script's digit no workflow was found that uses it, and Delete took it away from under one that did."""
    assert _refused(_with(version=version)) == {"version"}


@pytest.mark.parametrize(("listed", "kept", "allowed"), [
    ("NAS", "nas", True), ("db_1", "db_1", True), ("fd00::5", "fd00::5", True), ("FD00:0::5", "fd00::5", False),
    ("192.168.1.10", "192.168.1.10", True), ("*.Example.com", "files.example.com", True), ("*.example.com", "example.com", False)])
def test_a_server_of_the_local_network_is_named_as_its_credential_names_it(listed, kept, allowed):
    from flowyard.net import hosts

    data = _with(allowed={"smb": [listed]}, credential={"kind": "smb"}, scripts={}, fields=[],
                 operations=[{"name": "go", "label": "Go", "blocks": [{"use": "smb", "operation": "list", "path": "/"}]}])
    assert step_format.check(data) and hosts.listed(kept, [listed]) is allowed


@pytest.mark.parametrize("host", ["nas:445", "a b", "-", "nas/x", "http://nas", "::::", "", ".", "[fd00::5]", "x" * 260])
def test_what_is_no_host_is_none(host):
    assert "allowed" in _refused(_with(allowed={"smb": [host]}))


def test_the_name_of_a_web_host_may_be_written_in_capitals():
    assert step_format.check(_with(allowed={"http": ["API.Cloudflare.com"]}))
    assert host_allowed("api.cloudflare.com", ["API.Cloudflare.com"])
