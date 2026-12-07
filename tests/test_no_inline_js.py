# SPDX-License-Identifier: AGPL-3.0-or-later
"""No inline script, style or event handlers: the CSP forbids them, so they would break."""
import re
from pathlib import Path

import pytest

import flowyard

pytestmark = pytest.mark.guard

TEMPLATES = sorted((Path(flowyard.__file__).resolve().parent / "templates").rglob("*.html"))

INLINE_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc=)[^>]*>|<script\b[^>]*>\s*[^<\s]", re.IGNORECASE)
EVENT_ATTRIBUTE = re.compile(r"<[^>]*\son[a-z]+\s*=", re.IGNORECASE)
STYLE_ATTRIBUTE = re.compile(r"<[^>]*\sstyle\s*=", re.IGNORECASE)
STYLE_ELEMENT = re.compile(r"<style\b", re.IGNORECASE)
JS_URL = re.compile(r"""(?:href|src|action)\s*=\s*["']?\s*javascript:""", re.IGNORECASE)


def inline_problems(html: str) -> list[str]:
    problems = []
    for name, pattern in (("inline <script>", INLINE_SCRIPT), ("on* attribute", EVENT_ATTRIBUTE),
                          ("style attribute", STYLE_ATTRIBUTE), ("<style> element", STYLE_ELEMENT),
                          ("javascript: URL", JS_URL)):
        for match in pattern.finditer(html):
            problems.append(f"{name}: {html[max(0, match.start() - 40):match.end() + 40]!r}")
    return problems


def test_templates_have_no_inline_script_style_or_handlers():
    assert TEMPLATES, "no templates found"
    for template in TEMPLATES:
        assert inline_problems(template.read_text(encoding="utf-8")) == [], template.name


def test_inline_check_catches_what_it_should():
    for bad in ('<script>alert(1)</script>', '<script type="module">x()</script>', '<a onclick="x()">',
                '<div style="color:red">', '<style>p{}</style>', '<a href="javascript:x()">',
                '<button\n  onmouseover = "x()">'):
        assert inline_problems(bad), bad
    for good in ('<script type="module" src="/static/js/common.js"></script>', '<a data-on="1" href="/">',
                 '<p>style is fine in text</p>'):
        assert not inline_problems(good), good


def test_rendered_error_page_has_no_inline_code(client):
    assert inline_problems(client.get("/no-such-page").text) == []
