# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 78 (the owner, 11. 12. 2026): the chosen steps of the editor as a file, made as an export is (never a credential;
with settings, no address), and a file read for the editor to paste its steps into the open workflow."""
from __future__ import annotations

from sqlalchemy import select

from flowyard import step_versions, workflow_files
from flowyard.models import AuditEvent
from tests._engine import definition, edge, node
from tests._world import API, sign_in


def _chosen():
    call = node("h", "httpRequest", "Call", {"method": "GET", "url": "https://intranet.example.com/api?token=abc"})
    call["credentials"] = {"auth": 7}
    return definition([node("m", "manualTrigger", "Start"), call], [edge("m", "h")])


def test_the_chosen_steps_go_out_as_a_file_without_credentials_or_addresses(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    for structure_only in (True, False):
        answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/steps-file", headers=API,
                             json={"definition": _chosen(), "structure_only": structure_only, "whole": False})
        assert answer.status_code == 200, answer.text
        made = answer.json()["file"]
        assert (made["kind"], answer.json()["name"]) == (workflow_files.KIND, "Invoices-steps.flowyard-workflow.json")
        [call] = [one for one in made["definition"]["nodes"] if one["id"] == "h"]
        assert call["credentials"] == {} and "intranet.example.com" not in answer.text and "abc" not in answer.text
        assert made["definition"]["edges"] == [{"from": "m", "output": "main", "to": "h", "input": "main"}]


def test_the_whole_goes_out_as_the_editor_shows_it(world):
    """Export gave the newest saved version, over unsaved changes and from the page of an older version too (audit of
    24. 12. 2026): the content comes from the editor, and the file is the workflow's."""
    client, people, ids = world
    sign_in(client, people["mia"])
    shown = {**_chosen(), "packages": [{"id": "p", "name": "Billing"}]}
    shown["nodes"] += [{**node("i", "packageInput", "In"), "package": "p"}, {**node("o", "packageOutput", "Out"), "package": "p"}]
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/steps-file", headers=API,
                         json={"definition": shown, "structure_only": False, "whole": True}).json()
    assert answer["name"] == "Invoices.flowyard-workflow.json"
    assert [one["name"] for one in answer["file"]["definition"]["packages"]] == ["Billing"]
    with client.app.state.database.session() as db:
        assert db.scalar(select(AuditEvent.action).order_by(AuditEvent.id.desc()).limit(1)) == "workflow.exported"


def test_the_editor_of_1_2_2_still_gets_the_file_itself(world):
    """Left by an update that did not build the new one, or open in a tab: it saves the answer as it is, and no Flowyard
    read that."""
    client, people, ids = world
    sign_in(client, people["mia"])
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/steps-file", headers=API,
                         json={"definition": _chosen(), "structure_only": True})
    assert 'filename="Invoices-steps.flowyard-workflow.json"' in answer.headers["content-disposition"]
    name, back = workflow_files.read_file(answer.json())
    assert name == "Invoices" and [one["id"] for one in back["nodes"]] == ["m", "h"]
    shown = client.post(f"/api/v1/workflows/{ids['Invoices']}/expression-preview", headers=API,
                        json={"expression": "{{ 1 + 1 }}", "run": None, "node": "h"})
    assert shown.status_code == 200, shown.text  # it asked with another name for the value


def test_more_than_a_workflow_holds_is_refused_as_that(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    many = definition([node(f"s{number}", "noOp", f"S{number}") for number in range(501)], [])
    for path, body in ((f"/api/v1/workflows/{ids['Invoices']}/steps-file", {"definition": many}),
                       (f"/api/v1/workflows/{ids['Invoices']}/save", {"definition": many, "target": "uat", "base_version": 1}),
                       ("/api/v1/steps-file/read", {"file": {"format": 1, "kind": workflow_files.KIND, "name": "Many", "definition": many}})):
        refused = client.post(path, headers=API, json=body)
        assert refused.status_code == 422 and "at most 500 steps" in refused.text, (path, refused.text[:200])


def test_a_step_of_an_older_version_is_filed_as_it_is_now(world):
    """Whatever its values were: a list of them was a 500."""
    client, people, ids = world
    sign_in(client, people["mia"])
    old = {**node("s", "switch", "Switch"), "type_version": 1, "params": [1]}
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/steps-file", headers=API,
                         json={"definition": definition([old], []), "structure_only": False, "whole": False})
    assert answer.status_code == 200, answer.text
    (made,) = answer.json()["file"]["definition"]["nodes"]
    assert made["type_version"] == step_versions.latest("switch") and len(made["params"]["cases"]) == 4


def test_a_file_is_read_for_its_steps_and_one_of_nothing_is_refused(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    made = workflow_files.to_file("Old", _chosen(), structure_only=False)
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
    made = workflow_files.to_file("Old", _chosen(), structure_only=False)
    made["definition"]["nodes"][1]["credentials"] = {"auth": 7}
    read = client.post("/api/v1/steps-file/read", headers=API, json={"file": made})
    assert read.json()["definition"]["nodes"][1]["credentials"] == {}
    assert workflow_files.read_file(made)[1]["nodes"][1]["credentials"] == {}  # a whole workflow's import too


def test_a_file_with_a_step_this_flowyard_lacks_is_refused_in_words(world):  # Review Focus 3
    client, people, ids = world
    sign_in(client, people["mia"])
    made = workflow_files.to_file("Old", _chosen(), structure_only=True)
    made["definition"]["nodes"][1]["type"] = "somethingElse"
    refused = client.post("/api/v1/steps-file/read", headers=API, json={"file": made})
    assert refused.status_code == 422 and "somethingElse" in refused.text
