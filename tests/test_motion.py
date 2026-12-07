# SPDX-License-Identifier: AGPL-3.0-or-later
"""Light motion (plan 54; the owner, 5. 12. night: light transitions, an opening animation of the editor): static/css/
motion.css, linked last. Every movement only for who has not asked for less motion, and short: the page links the
sheet with the media of the account's choice (the owner, 7. 12.: as the system asks, on, or off; tests/test_look_choices.py)."""
import re

import pytest

from tests.test_glass import CSS, TEMPLATES, rules

pytestmark = pytest.mark.guard


@pytest.fixture(scope="module")
def sheet():
    return (CSS / "motion.css").read_text(encoding="utf-8")


def test_every_page_links_the_motion_last():
    for template in ("base.html", "editor.html"):
        page = re.sub(r"<noscript>.*?</noscript>", "", (TEMPLATES / template).read_text(), flags=re.DOTALL)
        links = re.findall(r"asset\('/static/css/([^']+)'\)", page)
        assert links[-1] == "glass.css" and "look_sheets(" in page.split("glass.css", 1)[1], (template, links)
    look = (TEMPLATES / "_look.html").read_text(encoding="utf-8")
    assert look.index("motion.css") < look.index("still.css")


def test_everything_moves_only_for_who_did_not_ask_for_less(sheet):
    """No media of its own: its link's media says who gets it (base.html and editor.html, _look.html)."""
    assert "@media" not in sheet
    look = (TEMPLATES / "_look.html").read_text(encoding="utf-8")
    assert "prefers-reduced-motion: no-preference" in look and "prefers-reduced-motion: reduce" in look


def test_pages_change_at_once_without_a_blink():
    """The owner, 6. 12.: going between pages blinked. The cross-fade of plan 54 let the old page fade out faster than
    the new came in, and the dark aurora showed through for some 150 ms (measured frame by frame); without it Chromium
    keeps the old page until the new one paints. Pages change at once, prerendered (tests/test_instant_pages.py)."""
    text = (CSS / "motion.css").read_text(encoding="utf-8")
    assert "@view-transition" not in text and "view-transition-name" not in text


def test_the_editor_opens_and_its_windows_and_menus_come_in(sheet):
    animated = {selector for selector, found in rules(sheet).items() if "animation" in found}
    for wanted in (".editor-page .editor-canvas", ".editor-page .settings-window", ".editor-page .store",
                   ".more-menu:not([hidden])", ".run-menu-list"):
        assert any(wanted in [part.strip() for part in selector.split(",")] for selector in animated), wanted


def test_every_movement_is_short(sheet):
    text = (CSS / "motion.css").read_text(encoding="utf-8")
    durations = [float(value) * (1000 if unit == "s" else 1) for value, unit in re.findall(r"(\d*\.?\d+)(ms|s)\b", text)]
    assert durations and max(durations) <= 400


def test_less_motion_makes_no_transitions():
    """0.01 ms on every element (transition-property is "all" by default) made every change a transition: a script
    that reads a height or a colour right after changing it read the old one (the overview jumped to the top after a
    search; found when the walk-through first ran with less motion, plan 54). No transition at all, then."""
    found = rules((CSS / "still.css").read_text(encoding="utf-8"))["*, *::before, *::after"]
    assert found["transition-duration"] == "0s !important" and found["transition-delay"] == "0s !important"


ENTER = "html.enter main.main > :not(.page-head):not(dialog):not([data-toast])"


def test_the_content_comes_in_below_a_steady_head(sheet):
    """The owner, 6. 12. (instead of a page's transition, a light coming in of its data): the side panel and the
    page's head stand at once; the blocks under the head rise in one after another. A page opened by a link only,
    not one shown again after a save (?saved=: it stays where it was, as the owner wants)."""
    found = rules(sheet)
    assert "content-in" in found[ENTER]["animation"] and "backwards" in found[ENTER]["animation"]  # no layer after
    delays = [found[f"html.enter main.main > :nth-child({n})"]["animation-delay"] for n in (3, 4, 5)]
    assert all(delay.endswith("ms") for delay in delays)
    assert [int(delay[:-2]) for delay in delays] == sorted(int(delay[:-2]) for delay in delays)
    # a page prepared ahead waits, its content hidden, until it is shown (app.js takes "waiting" away)
    assert found[f"html.enter.waiting {ENTER[len('html.enter '):]}"]["animation-play-state"] == "paused"


def test_a_page_opened_by_a_link_comes_in_and_one_after_a_save_does_not(client, owner):
    from tests.conftest import sign_in_cookie

    sign_in_cookie(client, owner[0].id)
    opened = re.search(r"<html[^>]*>", client.get("/account").text).group(0)
    saved = re.search(r"<html[^>]*>", client.get("/account?saved=theme").text).group(0)
    assert 'class="enter"' in opened and "enter" not in saved


def test_a_prerendered_page_waits_to_come_in():
    source = (CSS.parent / "js" / "app.js").read_text(encoding="utf-8")
    assert 'classList.add("waiting")' in source and 'classList.remove("waiting")' in source


def test_the_folded_panel_unfolds_gradually():
    """The owner, 7. 12.: the folded side panel jumped open under the mouse. Its folded width is a length (a width of
    auto is never animated), the unfold is a transition of the width, its words fade in, all in motion.css."""
    css = (CSS / "app.css").read_text(encoding="utf-8")
    glass = (CSS / "glass.css").read_text(encoding="utf-8")
    motion = (CSS / "motion.css").read_text(encoding="utf-8")
    assert re.search(r"\.sidebar-folded:not\(\.sidebar-peek\) \.sidebar \{[^}]*width: 72px", css)
    assert re.search(r"\.sidebar-folded:not\(\.sidebar-peek\) \.sidebar \{[^}]*width: 76px", glass)
    assert re.search(r"\.sidebar-folded \.sidebar \{[^}]*transition: width", motion)
    assert re.search(r"\.sidebar-peek [^{]*\{[^}]*animation: [^;]*words-in", motion)
