# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 78 (the owner, 11. 12. 2026): the chosen steps of the editor as a file, made as an export is (never a credential;
with settings, no address), and a file read for the editor to paste its steps into the open workflow."""
from __future__ import annotations

import pytest

from flowyard import workflow_files
from tests._engine import definition, edge, node
from tests._world import API, build, sign_in


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def _chosen():
    call = node("h", "httpRequest", "Call", {"method": "GET", "url": "https://intranet.example.com/api?token=abc"})
    call["credentials"] = {"auth": 7}
    return definition([node("m", "manualTrigger", "Start"), call], [edge("m", "h")])


def test_the_chosen_steps_go_out_as_a_file_without_credentials_or_addresses(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    for structure_only in (True, False):
        answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/steps-file", headers=API,
                             json={"definition": _chosen(), "structure_only": structure_only})
        assert answer.status_code == 200, answer.text
        made = answer.json()
        assert made["kind"] == workflow_files.KIND and "attachment" in answer.headers["content-disposition"]
        [call] = [one for one in made["definition"]["nodes"] if one["id"] == "h"]
        assert call["credentials"] == {} and "intranet.example.com" not in answer.text and "abc" not in answer.text
        assert made["definition"]["edges"] == [{"from": "m", "output": "main", "to": "h", "input": "main"}]


def test_a_file_is_read_for_its_steps_and_one_of_nothing_is_refused(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    made = workflow_files.to_file("Old", _chosen(), structure_only=False, version="1.1.2")
    read = client.post("/api/v1/steps-file/read", headers=API, json={"file": made})
    assert read.status_code == 200
    assert [one["id"] for one in read.json()["definition"]["nodes"]] == ["m", "h"]
    assert read.json()["definition"]["nodes"][1]["credentials"] == {}
    refused = client.post("/api/v1/steps-file/read", headers=API, json={"file": {"something": "else"}})
    assert refused.status_code == 422 and refused.json()["problems"]


def test_a_stranger_makes_no_file_of_a_workflow_they_do_not_see(world):
    client, people, ids = world
    sign_in(client, people["otto"])
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/steps-file", headers=API,
                         json={"definition": _chosen(), "structure_only": True})
    assert answer.status_code == 404


def test_a_file_s_credentials_never_come_in(world):  # Review Focus 2: a file written by hand
    client, people, ids = world
    sign_in(client, people["mia"])
    made = workflow_files.to_file("Old", _chosen(), structure_only=False, version="1.1.2")
    made["definition"]["nodes"][1]["credentials"] = {"auth": 7}
    read = client.post("/api/v1/steps-file/read", headers=API, json={"file": made})
    assert read.json()["definition"]["nodes"][1]["credentials"] == {}
    assert workflow_files.read_file(made)[1]["nodes"][1]["credentials"] == {}  # a whole workflow's import too


def test_a_file_with_a_step_this_flowyard_lacks_is_refused_in_words(world):  # Review Focus 3
    client, people, ids = world
    sign_in(client, people["mia"])
    made = workflow_files.to_file("Old", _chosen(), structure_only=True, version="1.1.2")
    made["definition"]["nodes"][1]["type"] = "somethingElse"
    refused = client.post("/api/v1/steps-file/read", headers=API, json={"file": made})
    assert refused.status_code == 422 and "somethingElse" in refused.text
