# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner, 7. 12.: Settings straightened. Cards of a row are as high as each other (no holes under the short ones),
a long form (LDAP, Backup) takes the whole width, every card keeps its gap to the next, and a card's sentence and its
parts below it keep theirs; Notifications in rows as the rest (columns pushed its cards to the right)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.guard


def _css() -> str:
    return (ROOT / "flowyard" / "static" / "css" / "app.css").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    found = re.search(re.escape(selector) + r" \{([^}]*)\}", _css())
    assert found, selector
    return found.group(1)


def test_cards_of_a_row_are_as_high_as_each_other_and_a_long_form_takes_the_row():
    grid = _rule(".settings-grid")
    assert "align-items: stretch" in grid and "grid-auto-flow: row dense" in grid and "margin-bottom" in grid
    assert "grid-column: 1 / -1" in _rule(".settings-grid > .card-wide")
    templates = ROOT / "flowyard" / "templates" / "settings"
    assert 'data-task="{{ name }}"' in (templates / "tasks.html").read_text() and \
        "card-wide" in (templates / "tasks.html").read_text()
    assert "card-wide" in (templates / "sign-in.html").read_text()
    assert "settings-masonry" not in (templates / "notifications.html").read_text() + _css()


def test_a_card_s_sentence_and_parts_keep_their_gaps():
    assert "margin: -6px 0 14px" in _rule(".card-head + .hint")
    assert "margin-top: 16px" in _rule(".form-actions + .form")


def test_interface_has_all_its_cards_in_its_grid():
    text = (ROOT / "flowyard" / "templates" / "settings" / "interface.html").read_text()
    grid = text[text.index('<div class="settings-grid">'):]
    depth, end = 0, None
    for match in re.finditer(r"<div\b|</div>", grid):
        depth += 1 if match.group() == "<div" else -1
        if depth == 0:
            end = match.end()
            break
    assert grid[:end].count('<section class="card') == text.count('<section class="card')
