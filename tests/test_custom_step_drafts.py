# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 60, Task 1: drafts of custom steps. A draft is a step being made: kept as it is typed, seen by no workflow,
checked only when it is installed; Edit of an installed step makes a draft of the next patch version."""
from __future__ import annotations

import copy

import pytest
from sqlalchemy import select

from flowyard import nodes
from flowyard.custom_steps import drafts, registry, rights, store
from flowyard.models import CustomStep, CustomStepDraft
from flowyard.projects import Invalid, NotFound
from tests._world import build
from tests.test_custom_step_format import CLOUDFLARE


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    yield people, ids
    with client.app.state.database.session() as db:
        db.query(CustomStepDraft).delete()
        db.query(CustomStep).delete()
        db.commit()
        registry.refresh(db)


def _session(client):
    return client.app.state.database.session()


def test_a_new_draft_is_a_skeleton_that_is_not_yet_valid_and_not_in_the_editor(client, world):
    people, _ids = world
    with _session(client) as db:
        draft = drafts.new(db, people["owner"])
        db.commit()
        assert draft.data["id"] == "my.step" and draft.data["version"] == "1.0.0" and draft.revision == 1
        assert [one["name"] for one in draft.data["operations"]] == ["run"]
        assert drafts.problems(draft.data)  # an operation without a block
    assert "custom:my.step@1.0.0" not in nodes.REGISTRY


def test_edit_of_an_installed_step_raises_its_patch_number(client, world):
    people, _ids = world
    with _session(client) as db:
        row = store.install(db, people["owner"], copy.deepcopy(CLOUDFLARE), None)
        db.commit()
        draft = drafts.from_installed(db, people["owner"], row.id)
        assert draft.data["version"] == "1.2.1" and draft.from_version == "1.2.0"
        assert {k: v for k, v in draft.data.items() if k != "version"} == \
            {k: v for k, v in CLOUDFLARE.items() if k != "version"}


def test_a_save_on_an_older_revision_is_refused(client, world):
    people, _ids = world
    with _session(client) as db:
        draft = drafts.new(db, people["owner"])
        data = dict(draft.data, name="Shop")
        saved = drafts.save(db, people["owner"], draft.id, data, 1)
        assert saved.revision == 2 and saved.data["name"] == "Shop"
        with pytest.raises(drafts.Changed):
            drafts.save(db, people["owner"], draft.id, dict(data, name="Other"), 1)
        assert drafts.get(db, people["owner"], draft.id).data["name"] == "Shop"


def test_a_draft_over_the_limit_or_not_an_object_is_refused(client, world):
    people, _ids = world
    with _session(client) as db:
        draft = drafts.new(db, people["owner"])
        with pytest.raises(Invalid):
            drafts.save(db, people["owner"], draft.id, ["not", "a", "step"], 1)
        with pytest.raises(Invalid):
            drafts.save(db, people["owner"], draft.id, dict(draft.data, description="x" * (2 * 1024 * 1024)), 1)
        assert drafts.get(db, people["owner"], draft.id).revision == 1


def test_install_checks_installs_and_drops_the_draft(client, world):
    people, _ids = world
    with _session(client) as db:
        draft = drafts.new(db, people["owner"])
        with pytest.raises(Invalid):
            drafts.install(db, people["owner"], draft.id, None)
        assert drafts.get(db, people["owner"], draft.id) is not None
        drafts.save(db, people["owner"], draft.id, copy.deepcopy(CLOUDFLARE), 1)
        row = drafts.install(db, people["owner"], draft.id, None)
        db.commit()
        assert (row.step_id, row.version) == ("community.cloudflare", "1.2.0")
        with pytest.raises(NotFound):
            drafts.get(db, people["owner"], draft.id)


def test_install_of_an_installed_version_with_other_content_is_refused(client, world):
    people, _ids = world
    with _session(client) as db:
        store.install(db, people["owner"], copy.deepcopy(CLOUDFLARE), None)
        other = drafts.new(db, people["owner"])
        drafts.save(db, people["owner"], other.id, dict(copy.deepcopy(CLOUDFLARE), description="Changed."), 1)
        with pytest.raises(Invalid) as refused:
            drafts.install(db, people["owner"], other.id, None)
        assert "already installed with other content" in refused.value.problems[0].message
        same = drafts.new(db, people["owner"])
        drafts.save(db, people["owner"], same.id, copy.deepcopy(CLOUDFLARE), 1)
        drafts.install(db, people["owner"], same.id, None)
        db.commit()
        assert len(db.scalars(select(CustomStep)).all()) == 1
        with pytest.raises(NotFound):
            drafts.get(db, people["owner"], same.id)


def test_a_draft_is_found_on_both_databases(client, world):
    people, _ids = world
    with _session(client) as db:
        draft = drafts.new(db, people["owner"])
        drafts.save(db, people["owner"], draft.id, dict(draft.data, description="Příliš žluťoučký kůň ✓"), 1)
        db.commit()
    with _session(client) as db:
        assert drafts.get(db, people["owner"], draft.id).data["description"] == "Příliš žluťoučký kůň ✓"


def test_a_member_sees_only_their_own_drafts(client, world, monkeypatch):
    """Rights in one place (the owner, 7. 12.): making may open to members later; a draft keeps its author, and a
    member then sees their own; an admin sees all."""
    people, _ids = world
    monkeypatch.setattr(rights, "may_make", lambda user: user is not None and not user.disabled)
    member = people["mia"]
    with _session(client) as db:
        admins = drafts.new(db, people["owner"])
        mine = drafts.new(db, member)
        db.commit()
        assert [one.id for one in drafts.listed(db, member)] == [mine.id]
        assert {one.id for one in drafts.listed(db, people["owner"])} == {admins.id, mine.id}
        with pytest.raises(NotFound):
            drafts.get(db, member, admins.id)
        assert drafts.get(db, people["owner"], mine.id).id == mine.id


def test_rights_are_an_admin_s_for_now(client, world):
    people, _ids = world
    assert rights.may_make(people["owner"]) and rights.may_install(people["owner"])
    assert not rights.may_make(people["mia"]) and not rights.may_install(people["mia"])
    assert not rights.may_make(None)


def test_two_saves_on_one_revision_cannot_both_pass(client, world):
    """Review of plan 60, M2: two saves made at once on revision 1 (two sessions) both passed the check."""
    people, _ids = world
    with _session(client) as db:
        draft = drafts.new(db, people["owner"])
        db.commit()
    first, second = _session(client), _session(client)
    with first as one, second as two:
        a = drafts.get(one, people["owner"], draft.id)
        b = drafts.get(two, people["owner"], draft.id)
        drafts.save(one, people["owner"], a.id, dict(a.data, name="One"), 1)
        one.commit()
        with pytest.raises(drafts.Changed):
            drafts.save(two, people["owner"], b.id, dict(b.data, name="Two"), 1)


def test_edit_of_an_older_version_goes_above_the_newest(client, world):
    """Review of plan 60, M3: Edit of 1.0.0 when 1.0.1 is installed made 1.0.1 again (refused at Install)."""
    people, _ids = world
    with _session(client) as db:
        older = store.install(db, people["owner"], dict(copy.deepcopy(CLOUDFLARE), version="1.0.0"), None)
        store.install(db, people["owner"], dict(copy.deepcopy(CLOUDFLARE), version="1.0.1"), None)
        db.commit()
        assert drafts.from_installed(db, people["owner"], older.id).data["version"] == "1.0.2"


@pytest.mark.parametrize("broken", [
    {"operations": [{"name": "run", "label": "Run", "fields": [{"x": 1}], "blocks": []}]},
    {"operations": [{"name": "run", "label": "Run", "fields": [], "blocks": [{"use": ["http"]}]}]},
    {"operations": [{"name": "run", "label": "Run", "fields": [], "blocks": [{"use": {"a": 1}}]}]},
    {"operations": [{"name": ["run"], "label": "Run", "fields": [], "blocks": []}]},
    {"credential": "bearer"},
    {"fields": [{"name": ["x"], "label": "X", "kind": "text"}]},
    {"scripts": {"a": ["code"]}},
    {"allowed": {"http": [["host"]]}},
    # review of plan 61, I1: operations or blocks of another kind than a list
    {"operations": 3}, {"operations": 1.5}, {"operations": True}, {"operations": "run"}, {"operations": {"a": 1}},
    {"operations": [{"name": "run", "label": "Run", "blocks": 5}]},
    {"operations": [{"name": "run", "label": "Run", "blocks": [{"use": "smb"}]}], "credential": 7},
])
def test_a_draft_of_any_shape_has_problems_not_a_crash(broken):
    """Review of plan 60, M1: a draft is whatever was typed; a shape the file never takes raised TypeError (500)."""
    data = dict(copy.deepcopy(drafts.SKELETON), **broken)
    assert drafts.problems(data)


# --- plan 61: a new step from an example or a pasted file ---------------------------------------------------------

def test_a_draft_from_an_example_is_that_example(client, world):
    from flowyard.custom_steps import guide

    people, _ids = world
    with _session(client) as db:
        draft = drafts.new(db, people["owner"], data=guide.EXAMPLES["cloudflare"])
        db.commit()
        assert draft.data == guide.EXAMPLES["cloudflare"] and drafts.problems(draft.data) == []
        draft.data["name"] = "Changed"  # the draft is a copy: the example stays as it is
        assert guide.EXAMPLES["cloudflare"]["name"] == "Cloudflare"


def test_a_pasted_file_becomes_a_draft_with_its_problems(client, world):
    people, _ids = world
    text = '{"format": 1, "id": "ai.weather", "version": "1.0.0", "name": "Weather", "operations": []}'
    with _session(client) as db:
        draft = drafts.new(db, people["owner"], data=drafts.from_text(text))
        db.commit()
        assert draft.data["id"] == "ai.weather"
        assert [problem["part"] for problem in drafts.problems(draft.data)] == ["operations"]


@pytest.mark.parametrize(("text", "message"), [
    ("this is no json", "This is no JSON."), ("[1, 2]", "This is no custom step of Flowyard."),
    ("", "This is no JSON."), ('{"name": "' + "x" * (2 * 1024 * 1024) + '"}', "The file is too big.")])
def test_text_that_is_no_step_is_refused_with_a_sentence(text, message):
    from flowyard import i18n

    with pytest.raises(Invalid) as refused:
        drafts.from_text(text)
    assert i18n.translate(refused.value.problems[0].message, "en").startswith(message.rstrip(".")[:20])


@pytest.mark.parametrize("text", [
    "[" * 100_000 + "]" * 100_000,  # review of plan 61, I2: too deep for the parser
    '{"a":' * 1_500 + "1" + "}" * 1_500,  # parsed, but too deep to keep
    '{"format": 1, "x": NaN}', '{"x": Infinity}',
    '{"x": 1e999}'])  # security review of 7. 12. (L4): a number too large for a float is inf, no JSON number
def test_a_pasted_text_too_deep_or_with_no_json_number_is_refused(text):
    with pytest.raises(Invalid):
        drafts.from_text(text)


def test_a_draft_saved_too_deep_is_refused(client, world):
    people, _ids = world
    deep = {"id": "x"}
    for _ in range(200):
        deep = {"a": deep}
    with _session(client) as db:
        draft = drafts.new(db, people["owner"])
        with pytest.raises(Invalid):
            drafts.save(db, people["owner"], draft.id, deep, 1)


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_draft_saved_with_no_json_number_is_refused(client, world, bad):
    """Security review of 7. 12. (L4): the drafts' API reads NaN, Infinity and 1e999 as floats a JSON column refuses."""
    people, _ids = world
    with _session(client) as db:
        draft = drafts.new(db, people["owner"])
        with pytest.raises(Invalid):
            drafts.save(db, people["owner"], draft.id, {"id": "x", "operations": [{"blocks": [{"body": {"n": bad}}]}]}, 1)

