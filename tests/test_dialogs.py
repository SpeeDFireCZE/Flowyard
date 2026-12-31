# SPDX-License-Identifier: AGPL-3.0-or-later
"""The dialogs of the pages (look spec §7, workflows spec §5): New workflow, Move to project and
Delete workflow, New project, Edit project, Delete project, and Members of a project with a
dialog for removing each member.

Each is a native <dialog> labelled by its heading (aria-labelledby), with a cross in a
<form method="dialog"> and its buttons in a foot, the main action last. It opens with JavaScript
from a <button type="button" data-dialog="<id>">, and the button of an action that cannot be
undone stands only inside a dialog. Without JavaScript the same dialog is a card in the page: a
link to #<id> in <noscript> stands in for the button, and noscript.css shows the dialog while the
address names it (:target) or the page draws it open after a refused form (is-open). The dialogs
of a list's rows (move-workflow, delete-workflow) are filled from the row's button and need
JavaScript, like the menu of the row.

The people and workflows are those of tests/_world.py (see tests/test_overview_pages.py)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import select

import flowyard
from flowyard.models import ProjectMember
from flowyard.web import forms
from tests._world import build, sign_in
from tests.test_forms import Page, page_of, render

STATIC = Path(flowyard.__file__).resolve().parent / "static"
NOSCRIPT_CSS = (STATIC / "css" / "noscript.css").read_text(encoding="utf-8")
DIALOGS_CSS = (STATIC / "css" / "dialogs.css")
APP_JS = (STATIC / "js" / "app.js").read_text(encoding="utf-8")
# The code of app.js without its comments, which name the same calls.
APP_CODE = "\n".join(line for line in re.sub(r"/\*.*?\*/", "", APP_JS, flags=re.DOTALL).splitlines()
                     if not line.strip().startswith("//"))
SIZES = {"dialog-narrow", "dialog-wide"}


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def pages(world, member_ids: list[int]) -> list[tuple[str, str, dict[str, str]]]:
    """(person, path, {dialog id: size}) of every page with dialogs: what each person finds there.
    Mia and Olivia own Finance (`member_ids`: its member rows): its Members dialog has a dialog for
    removing each member."""
    _people, ids = world
    rows = {"new": "dialog-narrow", "import": "dialog-narrow", "move-workflow": "dialog-narrow",
            "delete-workflow": "dialog-narrow"}  # Import a workflow (plan 58)
    # Variables for every member, the vault key for editors and up (plans 36, 34)
    rows = {**rows, "variables": "dialog-wide", "secret-key": "dialog-narrow"}
    owned = {**rows, "edit": "dialog-wide", "delete": "dialog-narrow", "members": "dialog-wide",
             **{f"member-{member_id}-remove": "dialog-narrow" for member_id in member_ids}}
    return [
        ("mia", "/", {key: size for key, size in rows.items() if key not in ("variables", "secret-key")}),
        ("mia", f"/projects/{ids['finance']}", owned),
        ("owner", f"/projects/{ids['finance']}", owned),
        ("owner", f"/projects/{ids['owner']}", {**rows, "members": "dialog-wide"}),  # personal: no edit, no delete
        ("mia", "/projects", {"new": "dialog-wide"}),  # every member makes team projects (plan 28d)
        ("owner", "/projects", {"new": "dialog-wide"}),
        ("mia", f"/workflows/{ids['Invoices']}", {"permissions": "dialog-wide", "move": "dialog-narrow",
                                                   "delete": "dialog-narrow", "run-result": "dialog-narrow",
                                                   "runs-window": "dialog-wide", "export": "dialog-narrow"}),
        # Run and Runs (plans 28b, 28c), Export (plan 58)
    ]


def each_page(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        member_ids = list(db.scalars(select(ProjectMember.id).where(ProjectMember.project_id == ids["finance"])))
    for person, path, expected in pages(world, member_ids):
        sign_in(client, people[person])
        yield f"{person} {path}", page_of(client, path), expected


def text_of(element) -> str:
    return " ".join(element.text.split())


# --- every dialog -------------------------------------------------------------------------------

def test_each_page_has_its_dialogs_in_their_sizes(client, world):
    for where, page, expected in each_page(client, world):
        found = {dialog.attrs.get("id"): SIZES & set(dialog.classes()) for dialog in page.find("dialog")}
        assert found == {key: {size} for key, size in expected.items()}, where
        assert all("dialog" in dialog.classes() for dialog in page.find("dialog")), where


# What a dialog holds that one types into: closing it by a stray click outside would lose it.
TYPED_FIELDS = {"textarea"}
TYPED_INPUTS = {"text", "search", "email", "url", "password", "number", "file", None}  # a file chosen (plan 58)


def typed_into(page: Page, dialog) -> bool:
    return any(e.inside("dialog") is dialog and (e.tag in TYPED_FIELDS or
                                                 (e.tag == "input" and e.attrs.get("type") in TYPED_INPUTS))
               for e in page.elements)


def test_a_dialog_one_types_into_closes_only_by_its_cross_escape_or_cancel(client, world):
    """New workflow, New project and Edit project close by the cross, Escape or Cancel, never by
    a click outside (closedby="closerequest"), which would throw away what was typed; a
    confirmation or a single choice (Delete, Move) closes on a click outside too (closedby="any")."""
    typed = set()
    for where, page, _expected in each_page(client, world):
        for dialog in page.find("dialog"):
            key = dialog.attrs.get("id")
            if typed_into(page, dialog):
                typed.add(key)
                assert dialog.attrs.get("closedby") == "closerequest", (where, key)
            elif key == "run-result":  # a second click of a double click on Run must not close it (review of 28b)
                assert dialog.attrs.get("closedby") == "closerequest", (where, key)
            else:
                assert dialog.attrs.get("closedby") == "any", (where, key)
    assert typed == {"new", "import", "edit", "variables", "secret-key"}  # the dialogs it guards (plans 34, 36, 58)


def test_every_dialog_is_labelled_by_its_heading(client, world):
    for where, page, _expected in each_page(client, world):
        for dialog in page.find("dialog"):
            heading = page.by_id(dialog.attrs.get("aria-labelledby") or "")
            assert heading is not None and heading.tag == "h2", (where, dialog.attrs.get("id"))
            assert heading.inside("dialog") is dialog and text_of(heading), (where, dialog.attrs.get("id"))
            assert "aria-modal" not in dialog.attrs and "role" not in dialog.attrs  # showModal() says it


def test_every_dialog_has_its_cross_in_a_form_of_method_dialog(client, world):
    for where, page, _expected in each_page(client, world):
        for dialog in page.find("dialog"):
            crosses = [button for button in page.find("button", cls="dialog-close")
                       if button.inside("dialog") is dialog]
            assert len(crosses) == 1, (where, dialog.attrs.get("id"))
            cross = crosses[0]
            assert cross.attrs.get("type") == "submit" and cross.attrs.get("aria-label") == "Close"
            form = cross.inside("form")
            assert form is not None and form.attrs.get("method") == "dialog", (where, dialog.attrs.get("id"))
            assert form.inside("dialog") is dialog


def test_every_dialog_ends_with_its_main_action(client, world):
    """The buttons stand in the foot of the dialog, the main action (a submit button) last."""
    for where, page, _expected in each_page(client, world):
        for dialog in page.find("dialog"):
            feet = [e for e in page.find(cls="dialog-foot") if e.inside("dialog") is dialog]
            assert len(feet) == 1, (where, dialog.attrs.get("id"))
            actions = [e for e in page.elements if e.tag in ("a", "button") and feet[0] in e.parents
                       and e.inside("noscript") is None]
            assert actions, (where, dialog.attrs.get("id"))
            submits = [e for e in actions if e.tag == "button" and e.attrs.get("type") == "submit"]
            if submits:  # a dialog that only explains (a project that still has workflows) has none
                assert actions[-1] is submits[-1] and len(submits) == 1, (where, dialog.attrs.get("id"))


def test_a_dialog_can_be_cancelled_with_and_without_javascript(client, world):
    """Cancel is a link to #content: without JavaScript it hides the card the address showed;
    app.js closes the dialog instead (data-dialog-close)."""
    for where, page, _expected in each_page(client, world):
        for dialog in page.find("dialog"):
            cancel = [e for e in page.find("a", href="#content") if e.inside("dialog") is dialog]
            assert len(cancel) == 1 and "data-dialog-close" in cancel[0].attrs, (where, dialog.attrs.get("id"))


# --- what cannot be undone ----------------------------------------------------------------------

def test_a_button_that_cannot_be_undone_stands_only_inside_a_dialog(client, world):
    seen = 0
    for where, page, _expected in each_page(client, world):
        deleting = [button for button in page.find("button")
                    if "danger" in button.classes()
                    or (button.inside("form") is not None
                        and (button.inside("form").attrs.get("action") or "").endswith("/delete"))]
        for button in deleting:
            assert button.inside("dialog") is not None, (where, text_of(button))
            assert "danger" in button.classes() and button.attrs.get("type") == "submit", (where, text_of(button))
        seen += len(deleting)
        # No link, menu item or other control outside a dialog posts to a delete address.
        for form in page.find("form"):
            if (form.attrs.get("action") or "").endswith("/delete"):
                assert form.inside("dialog") is not None, where
    assert seen >= 4  # the test sees the delete buttons it guards


def test_a_dialog_opens_from_a_button_of_type_button_that_names_it(client, world):
    for where, page, _expected in each_page(client, world):
        for trigger in [e for e in page.elements if "data-dialog" in e.attrs]:
            target = page.by_id(trigger.attrs["data-dialog"])
            assert target is not None and target.tag == "dialog", (where, trigger.attrs["data-dialog"])
            assert trigger.tag == "button" and trigger.attrs.get("type") == "button", (where, text_of(trigger))
            assert trigger.attrs.get("aria-haspopup") == "dialog", (where, text_of(trigger))


def test_without_javascript_a_link_stands_in_for_each_button_of_the_page(client, world):
    """A button that opens a dialog does nothing without JavaScript (noscript.css hides it); a
    link to the dialog in <noscript> next to it shows the dialog as a card (:target). The buttons
    of a row's menu need none: without JavaScript the row has a link to the workflow instead."""
    for where, page, _expected in each_page(client, world):
        for trigger in [e for e in page.elements if "data-dialog" in e.attrs]:
            if trigger.inside(role="menu") is not None:
                continue
            key = trigger.attrs["data-dialog"]
            # Runs frames the editor (a script gives the frame its address): without JavaScript its stand-in is the
            # list of runs on the page itself, #runs (plan 28c)
            links = [link for link in page.find("a", href="#runs" if key == "runs-window" else f"#{key}")
                     if link.inside("noscript") is not None]
            assert any(texts_match(link, trigger) for link in links), (where, key)  # its own stand-in
            if key != "runs-window":  # its address would open an empty one
                assert "reveal" in page.by_id(key).classes(), (where, key)


def texts_match(link, button) -> bool:
    return text_of(link) == text_of(button) and set(link.classes()) == set(button.classes())


def test_the_dialogs_of_the_rows_cannot_be_opened_by_the_address(client, world):
    """move-workflow and delete-workflow get their workflow from the row's button, so they are no
    card without JavaScript (no class reveal) and their form has no address of its own yet."""
    people, _ids = world
    sign_in(client, people["mia"])
    page = page_of(client, "/")
    for key in ("move-workflow", "delete-workflow"):
        dialog = page.by_id(key)
        assert "reveal" not in dialog.classes(), key
        form = [f for f in page.find("form", method="post") if f.inside("dialog") is dialog]
        assert len(form) == 1 and "action" not in form[0].attrs and "data-dialog-form" in form[0].attrs, key


def test_noscript_css_shows_a_named_dialog_as_a_card_and_hides_what_needs_javascript():
    css = re.sub(r"/\*.*?\*/", "", NOSCRIPT_CSS, flags=re.DOTALL)
    assert re.search(r"dialog\.reveal:target[^{]*\{[^}]*display:\s*block", css)
    assert re.search(r"dialog\.reveal\.is-open[^{]*\{[^}]*display:\s*block", css)
    assert re.search(r"dialog\.reveal:target[^{]*\{[^}]*position:\s*static", css)
    for hidden in (r"\[data-dialog\]", r"\.dialog-close", r"\[data-menu-button\]"):
        assert re.search(hidden + r"[^{]*\{[^}]*display:\s*none", css), hidden
    assert re.search(r"\.filter-button[^{]*\{[^}]*display:\s*inline-flex", css)


def test_the_style_of_dialogs():
    """Radius 18, widths 520 and 760, the backdrop and the shadow from tokens.css."""
    css = re.sub(r"/\*.*?\*/", "", DIALOGS_CSS.read_text(encoding="utf-8"), flags=re.DOTALL)
    assert DIALOGS_CSS.read_text(encoding="utf-8").splitlines()[0] == "/* SPDX-License-Identifier: AGPL-3.0-or-later */"
    assert re.search(r"\.dialog\s*\{[^}]*border-radius:\s*var\(--radius-dialog\)", css)
    assert re.search(r"\.dialog\s*\{[^}]*box-shadow:\s*var\(--shadow-float\)", css)
    assert re.search(r"\.dialog-narrow\s*\{[^}]*520px", css) and re.search(r"\.dialog-wide\s*\{[^}]*760px", css)
    assert re.search(r"::backdrop\s*\{[^}]*background:\s*var\(--backdrop\)", css)


# --- the macro ----------------------------------------------------------------------------------

def macro(source: str, **values) -> Page:
    return Page(render('{% from "_macros.html" import dialog %}' + source, **values))


def test_the_dialog_macro_draws_a_labelled_native_dialog_with_its_body():
    page = macro('{% call dialog("rename", "Rename it", size="wide") %}<p class="body">Words</p>{% endcall %}')
    dialog = page.by_id("rename")
    assert dialog.tag == "dialog" and dialog.classes() == ["dialog", "dialog-wide", "reveal"]
    assert dialog.attrs.get("aria-labelledby") == "rename-title" and dialog.attrs.get("closedby") == "any"
    assert text_of(page.by_id("rename-title")) == "Rename it"
    assert page.find("p", cls="body")[0].inside("dialog") is dialog
    assert page.find("form", method="dialog")[0].inside("dialog") is dialog
    narrow = macro('{% call dialog("x", "X") %}{% endcall %}').by_id("x")
    assert narrow.classes() == ["dialog", "dialog-narrow", "reveal"]


def test_the_dialog_macro_closes_on_a_click_outside_unless_told_otherwise():
    assert macro('{% call dialog("x", "X") %}{% endcall %}').by_id("x").attrs.get("closedby") == "any"
    kept = macro('{% call dialog("x", "X", closedby="closerequest") %}{% endcall %}').by_id("x")
    assert kept.attrs.get("closedby") == "closerequest"
    assert macro('{% call dialog("x", "X", closedby="none") %}{% endcall %}').by_id("x").attrs.get("closedby") == \
        "none"


def test_the_dialog_macro_draws_it_open_after_a_refusal_and_without_reveal_for_rows():
    assert "is-open" in macro('{% call dialog("x", "X", open=true) %}{% endcall %}').by_id("x").classes()
    assert "reveal" not in macro('{% call dialog("x", "X", reveal=false) %}{% endcall %}').by_id("x").classes()


def test_the_dialog_macro_has_a_sentence_that_describes_it():
    page = macro('{% call dialog("x", "X", text="It cannot be undone.") %}{% endcall %}')
    assert page.by_id("x").attrs.get("aria-describedby") == "x-text"
    assert text_of(page.by_id("x-text")) == "It cannot be undone."
    assert "aria-describedby" not in macro('{% call dialog("x", "X") %}{% endcall %}').by_id("x").attrs


def test_the_dialog_macro_puts_a_name_where_the_title_has_its_slot():
    """The name of a row's workflow is filled in by app.js ([data-dialog-name]); the page writes
    the title around it, in the reader's language."""
    source = '{% call dialog("x", "Delete “" ~ slot ~ "”?", name=name) %}{% endcall %}'
    page = macro(source, name="<b>Invoices</b>")
    heading = page.by_id("x-title")
    assert text_of(heading) == "Delete “<b>Invoices</b>”?"
    spans = [e for e in page.elements if "data-dialog-name" in e.attrs]
    assert len(spans) == 1 and spans[0].inside("h2") is heading and spans[0].text == "<b>Invoices</b>"
    assert "<b>" not in render('{% from "_macros.html" import dialog %}' + source, name="<b>I</b>")


def _calls(source: str) -> list[list[str]]:
    """The arguments of each call of dialog() and question() in a template."""
    found = []
    for call in re.finditer(r"\b(?:dialog|question)\(", source):
        arguments, depth, quote, start = [], 0, "", call.end()
        for at in range(call.end(), len(source)):
            char = source[at]
            if quote:
                quote = "" if char == quote else quote
            elif char in "\"'":
                quote = char
            elif char in ",)" and depth == 0:
                arguments.append(source[start:at].strip())
                start = at + 1
                if char == ")":
                    break
            else:
                depth += (char in "([{") - (char in ")]}")
        found.append(arguments)
    return found


def test_a_dialog_with_a_name_has_a_place_for_it_in_its_title():
    """Without one the name stuck to the end of the question: "Stop the run?Long export"."""
    calls = [(path.name, one) for path in sorted((STATIC.parent / "templates").rglob("*.html")) for one in _calls(path.read_text(encoding="utf-8"))]
    named = [(name, one[1]) for name, one in calls if one[1].startswith("_(") and any(each.startswith("name=") for each in one[2:])]
    assert len(named) > 10 and [one for one in named if "name=slot" not in one[1]] == []


def test_around_cuts_a_sentence_at_its_slot():
    assert forms.around(f"Delete “{forms.SLOT}”?") == ("Delete “", "”?")
    assert forms.around("No slot here") == ("No slot here", "")  # a translation without it: name at the end
    assert forms.around(f"{forms.SLOT} and {forms.SLOT}") == ("", " and ")  # one name, at the first


# --- app.js -------------------------------------------------------------------------------------

def test_app_js_opens_and_closes_the_dialogs():
    """showModal() for a button's dialog, for the one the address names (#new) and for one a
    refused form draws open (is-open); the row's values go into the dialog; Cancel closes it; the
    focus comes back to the button (or the menu's button); no window.confirm()."""
    for hook in (".showModal()", "data-dialog", "data-dialog-close", "data-dialog-action", "data-dialog-name",
                 "data-dialog-value", "data-dialog-form", "hashchange", "is-open", '"close"', "data-menu-button",
                 "aria-invalid"):
        assert hook in APP_CODE, hook
    assert ".show()" not in APP_CODE  # not modal: the page behind would stay usable
    assert "confirm(" not in APP_JS and "innerHTML" not in APP_JS
    assert "details[data-menu]" not in APP_JS  # the row menu is overview.js's now
