# SPDX-License-Identifier: AGPL-3.0-or-later
"""The dialog Variables of a project's page (plan 36, Task 6): the list with each variable's origin, New, Edit and
Delete only where the person may, a refused form back in the open dialog."""
from __future__ import annotations

import html
import json
import re

import pytest

from flowyard import variables
from tests._world import add_user, build, set_role, sign_in


@pytest.fixture
def world(client):
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        people["rita"] = add_user(db, "Rita", "member")
    set_role(database, ids["finance"], people["otto"], "editor")
    set_role(database, ids["finance"], people["rita"], "runner")
    with database.session() as db:
        made = variables.create(db, db.merge(people["otto"]), ids["finance"], name="limit", type="number",
                                production="100", uat="5", uat_same=False, comment="The most one invoice may be").id
    return client, people, ids, made


def _token(page):
    return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def test_the_dialog_lists_variables_with_their_origin(world):
    client, people, ids, made = world
    sign_in(client, people["rita"])
    page = client.get(f"/projects/{ids['finance']}").text
    assert 'data-dialog="variables"' in page and 'id="variables"' in page
    row = page[page.index(f'data-variable="{made}"'):]
    assert "limit" in row and "100" in row and "The most one invoice may be" in row and "Otto" in row
    assert "Passwords and tokens belong in credentials." in page
    assert f'action="/projects/{ids["finance"]}/variables/{made}"' not in page  # a runner who did not make it
    assert f'action="/projects/{ids["finance"]}/variables"' not in page  # nor may make one
    assert re.search(r'<textarea id="field-variable_production-new" name="variable_production"', page) is None  # a runner
    sign_in(client, people["otto"])  # multi-line values keep their lines (review of plans 34-36, I6)
    page = client.get(f"/projects/{ids['finance']}").text
    assert re.search(r'<textarea id="field-variable_production-new" name="variable_production"', page)


def test_who_may_not_change_a_long_value_reads_it_whole_too(world):
    """The list cut it at 300 characters, and the whole one stood only in the form of those who may change it."""
    client, people, ids, _made = world
    long = json.dumps({f"rate-{number}": number for number in range(60)})
    with client.app.state.database.session() as db:
        made = variables.create(db, db.merge(people["otto"]), ids["finance"], name="rates", type="json", production=long, uat=None,
                                uat_same=True, comment="").id
    sign_in(client, people["rita"])
    page = client.get(f"/projects/{ids['finance']}").text
    assert "rate-59" not in page and page.count('aria-label="Open rates"') == 1 and 'aria-label="Open limit"' not in page
    address = re.search(r'href="([^"]+)"[^>]*aria-label="Open rates"', page).group(1)
    opened = client.get(html.unescape(address).partition("#")[0]).text
    assert "rate-59" in opened and f"variable={made}" in address and 'aria-label="Open rates"' not in opened
    sign_in(client, people["otto"])  # who may change it has the form
    assert 'aria-label="Open rates"' not in client.get(f"/projects/{ids['finance']}").text


def test_an_editor_makes_and_changes_one(world):
    client, people, ids, made = world
    sign_in(client, people["otto"])
    page = client.get(f"/projects/{ids['finance']}").text
    answer = client.post(f"/projects/{ids['finance']}/variables", data={
        "csrf_token": _token(page), "variable_name": "region", "variable_type": "text", "variable_production": "eu",
        "variable_uat_same": "1", "variable_comment": "Where invoices go"}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"].endswith("#variables")
    answer = client.post(f"/projects/{ids['finance']}/variables/{made}", data={
        "csrf_token": _token(page), "variable_name": "limit", "variable_type": "number", "variable_production": "250",
        "variable_uat": "5", "variable_comment": "Raised"}, follow_redirects=False)
    assert answer.status_code == 303
    with client.app.state.database.session() as db:
        assert variables.get(db, made).production == 250 and variables.read(db, ids["finance"], ["region"],
                                                                             "uat") == {"region": "eu"}


def test_a_refused_form_opens_the_dialog_again(world):
    client, people, ids, _made = world
    sign_in(client, people["otto"])
    page = client.get(f"/projects/{ids['finance']}").text
    refused = client.post(f"/projects/{ids['finance']}/variables", data={
        "csrf_token": _token(page), "variable_name": "limit", "variable_type": "number",
        "variable_production": "ten", "variable_uat_same": "1", "variable_comment": ""})
    assert refused.status_code == 422
    assert re.search(r'<dialog[^>]*is-open[^>]*id="variables"', refused.text)
    assert "Another variable of this project has this name." in refused.text and '>ten</textarea>' in refused.text
    assert 'id="field-variable_name-new"' in refused.text and 'aria-invalid="true"' in refused.text


def test_edit_and_delete_only_where_allowed(world):
    client, people, ids, made = world
    sign_in(client, people["rita"])
    page = client.get(f"/projects/{ids['finance']}").text
    assert client.post(f"/projects/{ids['finance']}/variables/{made}/delete",
                       data={"csrf_token": _token(page)}).status_code == 403
    assert client.post(f"/projects/{ids['finance']}/variables", data={
        "csrf_token": _token(page), "variable_name": "x", "variable_type": "text", "variable_production": "1",
        "variable_uat_same": "1"}).status_code == 403
    outsider = add_user_and_sign_in(client)
    assert client.post(f"/projects/{ids['finance']}/variables/{made}/delete",
                       data={"csrf_token": _token(client.get('/').text)}).status_code == 404
    assert outsider
    sign_in(client, people["otto"])  # its maker
    page = client.get(f"/projects/{ids['finance']}").text
    assert client.post(f"/projects/{ids['finance']}/variables/{made}/delete", data={"csrf_token": _token(page)},
                       follow_redirects=False).status_code == 303


def add_user_and_sign_in(client):
    with client.app.state.database.session() as db:
        stranger = add_user(db, "Stranger", "member")
    sign_in(client, stranger)
    return stranger
