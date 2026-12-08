# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 70 (the owner, 8. 12.): two kinds of Jira credential. Jira Cloud: the site, the e-mail and an API token;
Jira Data Center: the base address (with a context path, if any) and a personal access token. The values go only to
their own host; the tokens are secrets."""
from __future__ import annotations

import base64

import pytest

from flowyard.credentials import runtime, service
from flowyard.projects import Invalid
from tests._world import build
from tests.fake_jira import API_TOKEN, CLOUD, DATA_CENTER, EMAIL, PAT
from tests.test_credentials import BOX


@pytest.mark.parametrize(("kind", "values", "host", "secrets"), [
    ("jira_cloud", CLOUD, "acme.atlassian.net",  # the token, and as Basic auth sends it with the e-mail
     {API_TOKEN, base64.b64encode(f"{EMAIL}:{API_TOKEN}".encode()).decode()}),
    ("jira_dc", DATA_CENTER, "jira.example.com", {PAT}),
])
def test_a_jira_credential_goes_only_to_its_host(database, kind, values, host, secrets):
    people, ids = build(database)
    with database.session() as db:
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Jira", type=kind,
                              production=values).id
    with database.session() as db:
        found = runtime.values_for(db, BOX, db.merge(people["mia"]), "production", made, None)
    assert found.hosts == [host] and found.kind == kind
    assert secrets <= set(runtime.secrets_of(found))


@pytest.mark.parametrize(("kind", "values", "field"), [
    ("jira_cloud", {**CLOUD, "site": "https://jira.example.com"}, "site"),       # not a Cloud site
    ("jira_cloud", {**CLOUD, "site": "http://acme.atlassian.net"}, "site"),      # not https
    ("jira_dc", {**DATA_CENTER, "address": "jira.example.com"}, "address"),      # no scheme
    ("jira_dc", {**DATA_CENTER, "address": "https://jira.example.com/?x=1"}, "address"),
])
def test_an_address_of_another_shape_is_refused_at_its_field(database, kind, values, field):
    people, ids = build(database)
    with database.session() as db, pytest.raises(Invalid) as refused:
        service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Jira", type=kind, production=values)
    assert [problem.field for problem in refused.value.problems] in ([f"production.{field}"], [field])


def test_the_forms_name_the_kinds_and_hide_the_tokens():
    from flowyard.web import credential_form

    assert {"jira_cloud", "jira_dc"} <= set(credential_form.TYPE_NAMES)
    assert {"api_token"} <= set(credential_form.PASSWORD_FIELDS)
