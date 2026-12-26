# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 61, Task 4: the guide of custom steps. What a person or an AI needs to write a valid file: the format key by
key, the blocks, the sign-in kinds, examples, a prompt for an AI and the JSON Schema; all made from the format's own
constants, so they never say what the check refuses."""
from __future__ import annotations

import copy
import json
import re

import pytest

from flowyard.custom_steps import format as step_format
from flowyard.custom_steps import guide
from flowyard.models import User
from flowyard.projects import Invalid
from tests._world import build, sign_in

PAGE = "/custom-steps/guide"


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def test_every_example_is_a_valid_step():
    assert set(guide.EXAMPLES) == {"simple-api", "cloudflare", "smb-listing"}
    for name, data in guide.EXAMPLES.items():
        assert step_format.check(copy.deepcopy(data)) == data, name
    used = {block["use"] for data in guide.EXAMPLES.values() for operation in data["operations"]
            for block in operation["blocks"]}
    assert {"http", "items", "script", "paginate", "smb"} <= used


def _all_text(value):
    return json.dumps(value)


def test_the_schema_names_every_kind_block_and_limit():
    schema = guide.schema()
    text = _all_text(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert set(schema["required"]) == {"format", "id", "version", "name", "operations"}
    for word in (*step_format.FIELD_KINDS, *step_format.CREDENTIAL_KINDS, *step_format.PROTOCOLS,
                 *step_format.FILE_OPERATIONS, *step_format.METHODS):
        assert json.dumps(word) in text, word
    blocks = schema["$defs"]["block"]["oneOf"]
    assert {one["properties"]["use"]["const"] for one in blocks} == set(step_format.BLOCK_KEYS)
    for one in blocks:
        assert set(one["properties"]) == step_format.BLOCK_KEYS[one["properties"]["use"]["const"]]
    for limit in (step_format.MAX_HOSTS, step_format.MAX_FIELDS, step_format.MAX_OPERATIONS, step_format.MAX_BLOCKS,
                  step_format.MAX_SCRIPTS, step_format.MAX_SCRIPT, step_format.MAX_PAGES, step_format.MAX_NAME):
        assert f": {limit}" in text, limit
    for name, data in guide.EXAMPLES.items():  # each example fits the schema's patterns of names and ids
        assert re.fullmatch(schema["properties"]["id"]["pattern"].strip("^$"), data["id"]), name


def test_the_prompt_holds_the_rules_the_schema_and_an_example():
    prompt = guide.ai_prompt()
    assert "<<what the step should do>>" in prompt
    assert json.dumps(guide.schema(), indent=1) in prompt
    assert guide.EXAMPLES["cloudflare"]["id"] in prompt
    for word in ("never", "allowed", "{{ params.", "answer", "credential"):
        assert word in prompt


def test_the_reference_says_every_top_key_and_block():
    keys = {entry["key"] for entry in guide.reference()["top"]}
    assert keys == step_format.TOP_KEYS
    assert set(guide.reference()["blocks"]) == set(step_format.BLOCK_KEYS)
    for use, entries in guide.reference()["blocks"].items():
        assert {entry["key"] for entry in entries} == step_format.BLOCK_KEYS[use], use


@pytest.mark.parametrize("language", ["en", "cs"])
def test_the_guide_page_in_both_languages(client, world, language):
    people, _ids = world
    sign_in(client, people["owner"])
    with client.app.state.database.session() as db:
        db.get(User, people["owner"].id).language = language
        db.commit()
    page = client.get(PAGE)
    assert page.status_code == 200
    text = page.text
    assert 'data-copy="ai-prompt"' in text and 'id="ai-prompt"' in text
    assert 'href="/custom-steps/schema.json"' in text
    for name in guide.EXAMPLES:
        assert f'href="/custom-steps/examples/{name}.json"' in text
    assert "<script>" not in text and " style=" not in text
    words = {"en": ("Glossary", "Field", "Block", "Answer"), "cs": ("Slovníček", "Pole", "Blok", "Odpověď")}[language]
    for word in words:
        assert word in text, word
    assert 'href="/custom-steps/guide"' in client.get("/custom-steps").text


def test_the_schema_and_examples_download(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    schema = client.get("/custom-steps/schema.json")
    assert schema.status_code == 200 and schema.json() == guide.schema()
    example = client.get("/custom-steps/examples/cloudflare.json")
    assert example.json() == guide.EXAMPLES["cloudflare"]
    assert "attachment" in example.headers["content-disposition"]
    assert client.get("/custom-steps/examples/nope.json").status_code == 404


def test_only_who_may_make_opens_the_guide(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    for path in (PAGE, "/custom-steps/schema.json", "/custom-steps/examples/cloudflare.json"):
        assert client.get(path).status_code == 403, path


def test_the_guide_and_the_maker_say_the_placeholder_the_sql_step_takes():
    """Security review of 7. 12. (L1): the guide, the prompt for an AI and the maker said $1, $2… for PostgreSQL, which
    the SQL step (psycopg, as for MySQL) does not take: a maker following it ended pasting values into the query.
    Everywhere %s, the SQL step's own."""
    from pathlib import Path

    from flowyard.custom_steps import guide

    root = Path(__file__).resolve().parents[1]
    texts = [(root / "flowyard" / "custom_steps" / "guide.py").read_text(encoding="utf-8"),
             (root / "frontend" / "src" / "maker" / "BlockForm.vue").read_text(encoding="utf-8")]
    assert all("$1" not in text for text in texts)
    assert "%s" in guide.ai_prompt() and "$1" not in guide.ai_prompt()


def test_the_prompt_for_an_ai_is_reached_by_the_keyboard():
    """accesslint, 7. 12.: the prompt's scrolling box is reached by the keyboard (a read-only text box, said so)."""
    from pathlib import Path

    page = (Path(__file__).resolve().parents[1] / "flowyard" / "templates" / "custom-steps-guide.html").read_text()
    assert '<textarea id="ai-prompt" class="code guide-prompt" rows="14" readonly tabindex="0"' in page


# --- the schema says what the check takes (audit of 24. 12. 2026) -----------------------------------------------------

KINDS = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": (int, float), "null": type(None)}


def _is(kind, value):
    return isinstance(value, KINDS[kind]) and not (kind in ("integer", "number") and isinstance(value, bool))


def fits(schema, value, whole=None):
    """Whether a value fits a JSON Schema: the words the guide's own uses, as JSON Schema 2020-12 reads them."""
    whole = whole or schema
    ask = lambda one, what: fits(one, what, whole)  # noqa: E731
    if "$ref" in schema:
        return ask(whole["$defs"][schema["$ref"].rsplit("/", 1)[-1]], value)
    kinds = schema.get("type", [])
    kinds = [kinds] if isinstance(kinds, str) else kinds
    wrong = [
        kinds and not any(_is(kind, value) for kind in kinds),
        "const" in schema and (value != schema["const"] or type(value) is not type(schema["const"])),
        "enum" in schema and value not in schema["enum"],
        "not" in schema and ask(schema["not"], value),
        "oneOf" in schema and sum(ask(one, value) for one in schema["oneOf"]) != 1,
        not all(ask(one, value) for one in schema.get("allOf", [])),
        "if" in schema and ask(schema["if"], value) and not ask(schema["then"], value)]
    if isinstance(value, str):
        wrong += [len(value) < schema.get("minLength", 0), len(value) > schema.get("maxLength", 10**9),
                  "pattern" in schema and not re.search(schema["pattern"], value)]
    if _is("integer", value):
        wrong += [value < schema.get("minimum", value), value > schema.get("maximum", value)]
    if isinstance(value, list):
        wrong += [len(value) < schema.get("minItems", 0), len(value) > schema.get("maxItems", 10**9),
                  "items" in schema and not all(ask(schema["items"], one) for one in value),
                  "contains" in schema and not any(ask(schema["contains"], one) for one in value)]
    if isinstance(value, dict):
        own, more = schema.get("properties", {}), schema.get("additionalProperties", True)
        wrong += [not set(schema.get("required", [])) <= set(value), len(value) > schema.get("maxProperties", 10**9),
                  "propertyNames" in schema and not all(ask(schema["propertyNames"], name) for name in value),
                  not all(ask(own[name], one) if name in own else more is True or (more is not False and ask(more, one))
                          for name, one in value.items())]
    return not any(wrong)


CALL = {"use": "http", "url": "https://api.example.com/"}
FILE = {"format": 1, "id": "a.b", "version": "1.0.0", "name": "S", "allowed": {"http": ["api.example.com"]},
        "operations": [{"name": "go", "label": "Go", "blocks": [CALL]}]}


def _go(*blocks, kind=None):
    return {"operations": [{"name": "go", "label": "Go", "blocks": list(blocks)}], **({"credential": {"kind": kind}} if kind else {})}


def _field(**more):
    return {"fields": [{"name": "x", "label": "X", "kind": "text", **more}]}


@pytest.mark.parametrize("change", [
    {}, {"icon": "httpRequest"}, {"icon": "rocket"}, {"icon": None}, {"name": "   "}, {"name": "a {b}"}, {"signature": None},
    {"signature": "x"}, {"version": "1.\u0663.0"}, {"allowed": None}, {"description": None}, {"fields": None}, {"scripts": None},
    {"credential": None}, {"credential": {"kind": "bearer", "token": "x"}}, {"more": 1},
    {"allowed": {"http": ["nas"]}}, {"allowed": {"smb": ["nas", "DB_1", "10.0.0.5", "fd00::5", "*.example.com"]}},
    {"allowed": {"smb": ["nas:445"]}}, {"allowed": {"smb": ["db:445"]}}, {"allowed": {"http": ["API.example.com"]}}, {"allowed": {"gopher": []}},
    _field(), _field(name="operation"), _field(default="{{ now }}"), _field(default="{% x %}"), _field(default="x"),
    _field(kind="number", default="5"), _field(kind="number", default=5.5), _field(kind="number", default=True),
    _field(kind="switch", default=None), _field(kind="switch", default="yes"), _field(kind="choice"),
    _field(kind="choice", choices=[]), _field(kind="choice", choices=["a"], default="a"),
    _field(kind="pairs", default=[{"name": "a", "value": "b"}]), _field(kind="pairs", default=[{"key": "a"}]),
    _field(kind="pairs", default={"a": "b"}), _field(kind="people"), _field(required="yes"),
    _go({**CALL, "url": ""}), _go({**CALL, "url": "  "}), _go({**CALL, "method": "BREW"}), _go({**CALL, "body": {"a": 1}}),
    _go({**CALL, "sign_in": True}), _go({**CALL, "sign_in": True}, kind="bearer"), _go({**CALL, "sign_in": True}, kind="smb"),
    _go({**CALL, "sign_in": False}), _go({"use": "shell"}), _go(), _go({"use": "items", "from": " "}),
    _go({"use": "smb", "operation": "list", "path": "x"}), _go({"use": "smb", "operation": "list", "path": "x"}, kind="smb"),
    _go({"use": "ftp", "operation": "list", "path": " "}, kind="ftp"), _go({"use": "ftp", "operation": "list", "path": "x"}, kind="ssh"),
    _go({"use": "smb", "operation": "rename", "path": "x"}, kind="smb"),
    _go({"use": "smb", "operation": "rename", "path": "x", "new_path": "y"}, kind="smb"),
    _go({"use": "ftp", "operation": "rename", "path": "x", "new_path": " "}, kind="ftp"),
    _go({"use": "smb", "operation": "write", "path": "x"}, kind="smb"),
    _go({"use": "smb", "operation": "write", "path": "x", "content": ""}, kind="smb"),
    _go({"use": "sql", "query": " "}, kind="postgres"), _go({"use": "sql", "query": "select 1"}, kind="mysql"),
    _go({"use": "ssh", "command": "ls"}, kind="smtp"), _go({"use": "email", "to": "ada@example.com"}, kind="smtp"),
    _go(CALL, {"use": "paginate", "more": "{{ 1 }}", "collect": "{{ 1 }}", "max": 1}),
    _go(CALL, {"use": "paginate", "more": "{{ 1 }}", "collect": "{{ 1 }}", "max": 0}),
    _go(CALL, {"use": "paginate", "start": "x" * 600, "more": "{{ 1 }}", "collect": "{{ 1 }}", "max": 1})],
    ids=lambda change: json.dumps(change)[:90])
def test_the_schema_takes_what_the_check_takes(change):
    """What an AI is told to follow took fifteen kinds of file the check refuses, and refused one it took."""
    data = {**copy.deepcopy(FILE), **copy.deepcopy(change)}
    try:
        step_format.check(data)
        taken = True
    except Invalid:
        taken = False
    assert fits(guide.schema(), data) is taken


def test_the_examples_fit_the_schema_and_the_reader_of_it_tells_a_wrong_one():
    schema = guide.schema()
    assert all(fits(schema, data) for data in guide.EXAMPLES.values())
    assert not fits(schema, []) and not fits(schema, {**FILE, "format": True})
