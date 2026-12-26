# SPDX-License-Identifier: AGPL-3.0-or-later
"""GraphQL (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 6): a query and its variables posted
to an endpoint with HTTP Request's Authentication; `data` and `errors` of the answer."""
from __future__ import annotations

import json

import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from tests._engine import context, definition, edge, node
from tests.fakes.http import Handler, serving

SEEN: list[dict] = []


class _Api(Handler):
    def do_POST(self):  # noqa: N802 - the name http.server calls
        asked = json.loads(self.content())
        SEEN.append({"body": asked, "auth": self.headers.get("Authorization")})
        if "broken" in asked["query"]:
            answer = {"data": None, "errors": [{"message": "Cannot query field broken"}]}
        else:
            answer = {"data": {"user": {"id": asked["variables"]["id"], "name": "Ada"}}}
        self.answer(200, answer)


@pytest.fixture(scope="module")
def server():
    with serving(_Api) as address:
        yield f"http://{address}/graphql"


def run(url, params, with_token=True):
    SEEN.clear()
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("g", "graphql", "Ask", {"url": url, **params}, 200),
                            credentials={"auth": 3} if with_token else {})], [edge("m", "g")])
    records = []
    given = Values({"token": "t0ken"}, ["127.0.0.1"], "bearer", "Api")
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"id": 7}}],
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda _id: given), on_step=records.append)
    return outcome, records[-1]


def test_a_query_with_variables_and_its_answer(server):
    outcome, record = run(server, {"query": "query ($id: ID!) { user(id: $id) { name } }",
                                   "variables": {"id": "{{ json.id }}"}, "operation_name": ""})
    assert outcome.status == "success"
    assert SEEN[0]["body"] == {"query": "query ($id: ID!) { user(id: $id) { name } }", "variables": {"id": 7}}
    assert SEEN[0]["auth"] == "Bearer t0ken"
    assert record.outputs["main"][0]["json"]["graphql"] == {"data": {"user": {"id": 7, "name": "Ada"}}, "errors": []}


def test_errors_of_the_answer_fail_the_step_unless_told_not_to(server):
    outcome, record = run(server, {"query": "{ broken }"}, with_token=False)
    assert (outcome.status, record.error["message"]) == ("error", "The GraphQL answer has errors: {detail}")
    assert "Cannot query field broken" in record.error["values"]["detail"] and SEEN[0]["auth"] is None
    outcome, record = run(server, {"query": "{ broken }", "fail_on_errors": False}, with_token=False)
    assert outcome.status == "success" and record.outputs["main"][0]["json"]["graphql"]["errors"]
