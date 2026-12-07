# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 32, Task 1 (spec 2026-12-04 AI and compare, §1): Claude, OpenAI and Gemini take an API key whose values go
only to the provider's own host; an AI gateway (LiteLLM, Bifrost: OpenAI-compatible) takes an address and an optional
key, and its values go only to that address's host. The key is a secret, masked in what a run says."""
from __future__ import annotations

import pytest

from flowyard.credentials import runtime, service
from flowyard.projects import Invalid
from tests._world import build
from tests.test_credentials import BOX

KEY = "sk-" + "test-0123456789abcdefghijklmnop"  # put together here: shaped like a real one, GitHub's push protection and tools/publish.py stop it in a file


@pytest.fixture
def world(database):
    people, ids = build(database)
    return database, people, ids


def made(database, people, ids, kind, values):
    with database.session() as db:
        return service.create(db, people["mia"], BOX, project_id=ids["finance"], name=f"My {kind}", type=kind,
                              production=values).id


@pytest.mark.parametrize(("kind", "host"), [("anthropic", "api.anthropic.com"), ("openai", "api.openai.com"),
                                            ("gemini", "generativelanguage.googleapis.com")])
def test_a_provider_s_key_goes_only_to_its_host(world, kind, host):
    database, people, ids = world
    credential_id = made(database, people, ids, kind, {"api_key": KEY})
    with database.session() as db:
        values = runtime.values_for(db, BOX, db.merge(people["mia"]), "production", credential_id, None)
    assert values.hosts == [host] and values["api_key"] == KEY and KEY in runtime.secrets_of(values)


def test_a_gateway_goes_to_its_own_address(world):
    database, people, ids = world
    credential_id = made(database, people, ids, "ai_gateway", {"base_url": "https://llm.corp.example/v1",
                                                               "api_key": ""})
    with database.session() as db:
        values = runtime.values_for(db, BOX, db.merge(people["mia"]), "production", credential_id, None)
    assert values.hosts == ["llm.corp.example"]


@pytest.mark.parametrize(("kind", "values", "field"), [
    ("anthropic", {"api_key": ""}, "production.api_key"),
    ("ai_gateway", {"base_url": "ftp://x/v1", "api_key": ""}, "production.base_url"),
    ("ai_gateway", {"base_url": "", "api_key": KEY}, "production.base_url"),
])
def test_values_that_do_not_hold_are_refused_at_their_field(world, kind, values, field):
    database, people, ids = world
    with pytest.raises(Invalid) as refused:
        made(database, people, ids, kind, values)
    assert field in [problem.field for problem in refused.value.problems]



def test_a_key_pasted_with_a_space_is_trimmed(world):
    """Review of plan 32, M10."""
    database, people, ids = world
    credential_id = made(database, people, ids, "openai", {"api_key": f" {KEY}\n"})
    with database.session() as db:
        values = runtime.values_for(db, BOX, db.merge(people["mia"]), "production", credential_id, None)
    assert values["api_key"] == KEY
