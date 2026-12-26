# SPDX-License-Identifier: AGPL-3.0-or-later
"""The editor's page (design of the editor, E1, E2, E5): whoever sees the workflow opens it, below
an editor read only; without a built editor the page says how to build it; the editor's texts come
from Flowyard's dictionaries, and every text the editor asks for is one of them."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from flowyard.web import editor as editor_page
from flowyard.web.editor_texts import EDITOR_PLURALS, EDITOR_TEXTS
from tests._world import API, set_role, sign_in
from tests.test_forms import Page
from tests.test_overview_pages import use_language
from tests.test_saving import TRIGGER, flow
from tests.test_workflow_roles import build_roles_world

FRONTEND_SRC = Path(__file__).resolve().parents[1] / "frontend" / "src"


@pytest.fixture
def world(client, tmp_path, monkeypatch):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"src/main.js": {"file": "assets/main-abc.js", "css": ["assets/main-abc.css"],
                                                    "isEntry": True}}))
    monkeypatch.setattr(editor_page, "MANIFEST", manifest)
    return build_roles_world(client.app.state.database)


def test_whoever_sees_the_workflow_opens_the_editor(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    page = Page(client.get(f"/workflows/{ids['Invoices']}/editor").text)
    mount = page.by_id("editor")
    assert mount.attrs["data-workflow"] == str(ids["Invoices"]) and mount.attrs["data-read-only"] == "false"
    assert page.find("script", src="/static/editor/assets/main-abc.js", type="module")
    assert page.find("link", href="/static/editor/assets/main-abc.css")
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    sign_in(client, people["otto"])
    assert Page(client.get(f"/workflows/{ids['Invoices']}/editor").text).by_id("editor").attrs["data-read-only"] == "true"
    assert client.get(f"/workflows/{ids['Plan']}/editor").status_code == 404


def test_a_page_left_open_is_not_taken_for_the_next_one_who_signs_in(client, world):
    """One computer, two people: within seconds the unsaved work of the first was the draft of the other."""
    people, ids = world
    sign_in(client, people["mia"])
    address = f"/api/v1/workflows/{ids['Invoices']}/draft"
    person = re.search(r'<html[^>]* data-person="(\d+)"', client.get(f"/workflows/{ids['Invoices']}/editor").text).group(1)
    made_for_mia, body = {**API, "X-Flowyard-Person": person}, {"base_version": 1, "definition": flow(TRIGGER)}
    assert person == str(people["mia"].id) and client.put(address, json=body, headers=made_for_mia).status_code == 200
    sign_in(client, people["admin"])  # who may edit every workflow
    assert client.put(address, json=body, headers=made_for_mia).status_code == 401
    assert client.get(address, headers=made_for_mia).status_code == 401 and client.get(address).json() == {"draft": None}
    assert 'data-person="' not in client.get("/login", headers={"Cookie": ""}).text


def test_without_a_built_editor_the_page_says_how_to_build_it(client, world, tmp_path, monkeypatch):
    people, ids = world
    monkeypatch.setattr(editor_page, "MANIFEST", tmp_path / "missing.json")
    sign_in(client, people["mia"])
    response = client.get(f"/workflows/{ids['Invoices']}/editor")
    assert response.status_code == 200 and "npm --prefix frontend run build" in response.text
    assert Page(response.text).by_id("editor") is None


def test_an_editor_left_by_an_older_version_is_said_to_the_admins(client, world, tmp_path, monkeypatch):
    """Update and restart of 1.2.2 and before installed the new server and never built its editor: the old one went on asking
    in its own way."""
    from flowyard import __version__

    people, _ids = world
    sign_in(client, people["owner"])
    said = "The workflow editor was built for another version of Flowyard"
    built = tmp_path / "version.txt"
    for text, told in ((None, True), ("1.0.0\n", True), (__version__, False)):
        if text is not None:
            built.write_text(text)
        assert editor_page.of_another_version() is told
        assert (said in client.get("/settings?section=updates").text) is told, text
    monkeypatch.setattr(editor_page, "MANIFEST", tmp_path / "nowhere" / "manifest.json")
    assert not editor_page.of_another_version()  # none is built: its page says so


def test_the_build_says_the_version_of_flowyard():
    from flowyard import __version__

    root = FRONTEND_SRC.parent
    assert json.loads((root / "package.json").read_text(encoding="utf-8"))["version"] == __version__
    config = (root / "vite.config.js").read_text(encoding="utf-8")
    assert '"package.json"' in config and '".vite/version.txt"' in config


def test_the_editor_s_texts_come_in_the_reader_s_language(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    use_language(client, "cs")
    texts = client.get("/editor-texts.json").json()
    plurals = {f"{key}_{tag}" for key in EDITOR_PLURALS for tag in ("one", "few", "other")}
    assert set(texts) == set(EDITOR_TEXTS) | plurals and texts["Steps"] == "Kroky"
    # A text with a count in each Czech form, its {count} kept for the editor (plan 16, Task 1).
    assert (texts["{count} item_one"], texts["{count} item_few"], texts["{count} item_other"]) == \
        ("{count} položka", "{count} položky", "{count} položek")
    use_language(client, "en")
    texts = client.get("/editor-texts.json").json()
    assert (texts["{count} item_one"], texts["{count} item_other"]) == ("{count} item", "{count} items")


# t("…") or t('…'): a text ends at the quote it began with (an apostrophe in "the step's" belongs to it; plan 61)
QUOTED = r"""\b{name}\(\s*(["'])((?:(?!\1).)+)\1"""


def _sources():
    """The editor's sources, a text written in several parts put together ("…" + "…")."""
    for path in FRONTEND_SRC.rglob("*"):
        if path.suffix in (".js", ".vue") and not path.name.endswith(".test.js"):
            yield re.sub(r"""(["'])\s*\n?\s*\+\s*\1""", "", path.read_text(encoding="utf-8"))


def test_every_text_the_editor_asks_for_is_known():
    sources = list(_sources())
    asked = {match for text in sources for _quote, match in re.findall(QUOTED.format(name="t"), text)}
    assert asked and asked - set(EDITOR_TEXTS) == set()
    counted = {match for text in sources for _quote, match in re.findall(QUOTED.format(name="tn"), text)}
    assert counted - set(EDITOR_PLURALS) == set()


def test_every_sentence_of_the_editor_is_known():
    """One kept in a constant and shown by t(problem) was looked for by nobody: it stayed English in every language."""
    sentences = set()
    for text in _sources():
        text = re.sub(r"<!--.*?-->|(?:^|(?<=\s))//[^\n]*", "", text, flags=re.DOTALL)
        for quote in "\"'":
            written = re.findall(rf"{quote}((?:[^{quote}\\\n]|\\.)+){quote}", text)
            sentences |= {one.replace("\\", "") for one in written if re.match(r"[A-Z{][^=<>]* [^=<>]*[.?!]$", one)}
    assert len(sentences) > 200 and sentences - {*EDITOR_TEXTS, *EDITOR_PLURALS} == set()


def test_every_text_the_editor_is_given_is_one_it_shows_and_given_once():
    """17 texts of an earlier maker went out to every editor and waited for translators (audit of 24. 12. 2026)."""
    sources, listed = "\n".join(_sources()), [*EDITOR_TEXTS, *EDITOR_PLURALS]
    assert [key for key in listed if not any(quote + key.replace(quote, "\\" + quote) + quote in sources for quote in "\"'`")] == []
    assert sorted({key for key in listed if listed.count(key) > 1}) == []


def test_on_a_phone_the_keyboard_leaves_the_bar_in_view(client, world):
    """The owner on a phone (27. 11.): after typing in a step's settings the editor's bar was gone
    until a tap. Chrome on Android pans the page under the keyboard unless the page says the
    keyboard resizes it; and 100vh is taller than the screen while the address bar shows."""
    people, ids = world
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}/editor").text
    viewport = re.search(r'<meta name="viewport" content="([^"]+)"', page).group(1)
    assert "interactive-widget=resizes-content" in viewport
    styles = (Path(__file__).resolve().parents[1] / "frontend" / "src" / "editor.css").read_text(encoding="utf-8")  # plan 60: out of App.vue
    assert re.search(r"body\.editor-page \{[^}]*height: 100dvh", styles)
    # app.css gives every body min-height: 100vh, which would win over 100dvh (review of plan 10, M2)
    assert re.search(r"body\.editor-page \{[^}]*min-height: 0", styles)


def test_the_embedded_runs_may_be_framed_by_flowyard_only(client, world):
    """Plan 28c (the owner, 3. 12.): the Runs window of the workflow's page frames the editor's tab Runs; only that
    answer may be framed, and only by Flowyard's own pages."""
    people, ids = world
    sign_in(client, people["mia"])
    embedded = client.get(f"/workflows/{ids['Invoices']}/editor?runs=1&embed=1")
    assert Page(embedded.text).by_id("editor").attrs["data-embed"] == "true"
    assert "frame-ancestors 'self'" in embedded.headers["content-security-policy"]
    assert embedded.headers["x-frame-options"] == "SAMEORIGIN"
    for address in (f"/workflows/{ids['Invoices']}/editor", f"/workflows/{ids['Invoices']}?embed=1", "/?embed=1"):
        answer = client.get(address)
        assert "frame-ancestors 'none'" in answer.headers["content-security-policy"], address
        assert answer.headers["x-frame-options"] == "DENY", address
    assert "data-embed" not in Page(client.get(f"/workflows/{ids['Invoices']}/editor").text).by_id("editor").attrs


def test_an_entry_brings_the_style_sheets_of_the_parts_it_shares(tmp_path, monkeypatch):
    """Plan 60: the editor and the maker of custom steps share a part (its own style sheet); each page links it."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "_editor-1.js": {"file": "assets/editor-1.js", "css": ["assets/editor-1.css"]},
        "src/main.js": {"file": "assets/main-2.js", "css": ["assets/main-2.css"], "imports": ["_editor-1.js"]},
        "src/maker/main.js": {"file": "assets/maker-3.js", "css": ["assets/maker-3.css"], "imports": ["_editor-1.js"]}}))
    monkeypatch.setattr(editor_page, "MANIFEST", manifest)
    assert editor_page.built() == {"js": "assets/main-2.js", "css": ["assets/editor-1.css", "assets/main-2.css"]}
    assert editor_page.built(editor_page.MAKER_ENTRY)["css"] == ["assets/editor-1.css", "assets/maker-3.css"]
