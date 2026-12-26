# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every route with a number that no row can have, in its path and in its body. SQLite holds no more than 2**63 and PostgreSQL's
ids no more than 2**31: each says so in an error of its own, which was a server error to whoever sent it. One route after
another was mended when somebody came upon it (audit of 24. 12. 2026); this asks all there are."""
from __future__ import annotations

import re

import pytest
from fastapi.routing import APIRoute
from pydantic import TypeAdapter

from tests._routes import flat_routes
from tests._world import API, build, sign_in
from tests.conftest import form_token

# these end the session of the test or the server itself, or ask for a new version, whatever the number
NOT_ASKED = re.compile(r"POST /(?:logout|account/sessions|settings/(?:updates?|restart|database)\b.*)")


def _params(dependant, kind):
    """{name: annotation} of a route's parameters, its dependencies' among them."""
    found = {one.alias: one.field_info.annotation for one in getattr(dependant, kind)}
    for inner in dependant.dependencies:
        found.update(_params(inner, kind))
    return found


def _sample(schema, known, number):
    """What a JSON schema lets through: the fields that have to be there and all ids; every number in it is `number`."""
    if "$ref" in schema:
        schema = known[schema["$ref"].rpartition("/")[2]]
    if "enum" in schema or "const" in schema:
        return schema["const"] if "const" in schema else schema["enum"][0]
    if "anyOf" in schema:
        return _sample(schema["anyOf"][0], known, number)
    if schema.get("type") == "object":
        return {name: _sample(one, known, number) for name, one in schema.get("properties", {}).items()
                if name in schema.get("required", ()) or re.search(r"ids?$", name)}
    if schema.get("type") == "array":
        return [_sample(schema.get("items", {}), known, number)]
    return {"integer": number, "number": number, "boolean": True, "null": None}.get(schema.get("type"), "x")


@pytest.mark.parametrize("number", [2**31, 2**63, -1])
def test_a_number_no_row_has_is_no_server_error(client, number):
    people, _ids = build(client.app.state.database)
    sign_in(client, people["owner"])
    token, asked, broken = form_token(client, "/account"), 0, []
    for route in flat_routes(client.app):
        numbers = isinstance(route, APIRoute) and [name for name, kind in _params(route.dependant, "path_params").items() if kind is int]
        bodies = _params(route.dependant, "body_params") if isinstance(route, APIRoute) else {}
        for method in sorted(getattr(route, "methods", None) or ()):
            if not (numbers or bodies) or method == "HEAD" or NOT_ASKED.fullmatch(f"{method} {route.path}"):
                continue
            path = re.sub(r"\{(\w+)(?::\w+)?\}", lambda name: str(number) if name[1] in numbers else "x", route.path)
            if path.startswith("/api/"):
                schemas = [TypeAdapter(kind).json_schema() for kind in bodies.values()]
                sent = [_sample(one, one.get("$defs", {}), number) for one in schemas]
                more = {"headers": API, "json": sent[0] if sent else {}} if method != "GET" else {}
            else:
                more = {"data": {**{name: str(number) for name in bodies}, "csrf_token": token}} if method != "GET" else {}
            status = client.request(method, path, **more, follow_redirects=False).status_code
            asked += 1
            if status >= 500:
                broken.append(f"{method} {route.path} -> {status}")
    assert asked > 150 and broken == []
