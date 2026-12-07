# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release notes from markdown to HTML (flowyard/release_notes.py, taken over from Jellyscope): a
foreign text, so it is escaped first and only the markdown of release notes becomes tags."""
from __future__ import annotations

import pytest

from flowyard.release_notes import to_html


def test_tags_in_the_text_stay_text():
    assert "<script>" not in to_html("Fixed <script>alert(1)</script> in **bold**")
    assert "&lt;script&gt;" in to_html("<script>")


@pytest.mark.parametrize("link", ["[click](javascript:alert(1))", "[x](data:text/html,hi)", "![img](javascript:x)"])
def test_only_web_addresses_become_links(link):
    assert "href=\"javascript" not in to_html(link) and "href=\"data" not in to_html(link)


def test_the_markdown_of_release_notes():
    rendered = to_html("### ✨ Features\n- Add **colours** to projects (#12)\n- See [docs](https://example.org)")
    assert "<h4>✨ Features</h4>" in rendered
    assert "<strong>colours</strong>" in rendered
    assert 'href="https://github.com/SpeeDFireCZE/flowyard/pull/12"' in rendered or \
        'href="https://github.com/SpeeDFireCZE/flowyard/issues/12"' in rendered
    assert 'href="https://example.org"' in rendered


def test_nothing_raises_on_odd_input():
    for text in ("", "```", "> " * 50, "- " * 1000, "[" * 500 + "]" * 500, "\x00\x01"):
        to_html(text)
