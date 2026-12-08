# SPDX-License-Identifier: AGPL-3.0-or-later
"""The colour tokens and the fonts: fixed colours live only in tokens.css, both themes define the same
variables, the focus is visible, the fonts come from Flowyard itself and pages link the tokens.

A fixed colour (hex, rgb(), hsl() and the other colour functions) outside tokens.css fails, except in
a box-shadow and in ALLOWED: (file name, declaration) pairs with a reason next to each.
"""
import re
from pathlib import Path

import pytest

import flowyard
from tests.test_contrast import COMMENT, RULE, THEMES, TOKENS, VARIABLE, read_variables

pytestmark = pytest.mark.guard

STATIC = Path(flowyard.__file__).resolve().parent / "static"
CSS = STATIC / "css"
ALLOWED: set[tuple[str, str]] = set()
FIXED_COLOUR = re.compile(r"#[0-9A-Fa-f]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(", re.IGNORECASE)
URL = re.compile(r"url\([^)]*\)", re.IGNORECASE)
COLOUR_VARIABLES = {"bg", "canvas", "rail", "rail-raised", "surface", "raised", "field", "line", "line-strong", "text",
                    "text-muted", "primary", "on-primary", "focus", "ok", "ok-bg", "warn", "warn-bg", "danger",
                    "danger-bg", "info", "info-bg", "uat", "backdrop", "shadow-float",
                    # plan 50, Aurora: the glass of the panels, the lights of the page, the glow of a step's kind
                    "glass-panel", "glass-card", "glass-float", "glass-control", "glass-edge", "glass-blur", "glass-shine",
                    "aurora", "aurora-calm", "aurora-1", "aurora-2", "primary-glow",
                    "note-bg", "note-fg", "note-line",  # a sticky note (plan 62)
                    *(f"glow-{kind}" for kind in ("trigger", "action", "logic", "data")),
                    *(f"cat-{kind}-{part}" for kind in ("trigger", "action", "logic", "data") for part in ("fg", "bg"))}
SHARED = {"font-ui": '"Outfit", system-ui, sans-serif', "font-code": '"JetBrains Mono", ui-monospace, monospace',
          "radius-control": "12px", "radius-card": "20px", "radius-dialog": "24px"}  # plan 50: rounder, Aurora
FONTS = {"Outfit": ("outfit", "100 900"), "JetBrains Mono": ("jetbrains-mono", "400 700")}  # plan 50: Aurora
FONT_FACE = re.compile(r"@font-face\s*\{([^{}]*)\}")
SOURCE = re.compile(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)\s*format\(\s*['\"]woff2['\"]\s*\)")
MARK = "M3 8h18M3 16h18M7 8l10 8"


def fixed_colours(css: str, file_name: str) -> list[str]:
    """Every declaration of `css` with a fixed colour, but not a box-shadow nor an ALLOWED one."""
    found = []
    for _selector, body in RULE.findall(COMMENT.sub("", css)):
        for declaration in (" ".join(part.split()) for part in body.split(";")):
            if ("box-shadow" not in declaration and (file_name, declaration) not in ALLOWED
                    and FIXED_COLOUR.search(URL.sub("url()", declaration))):
                found.append(f"{file_name}: {declaration}")
    return found


def declarations(css: str, selector_part: str) -> list[str]:
    """The declarations of every rule whose selector contains `selector_part`."""
    return [" ".join(part.split()) for selector, body in RULE.findall(COMMENT.sub("", css))
            if selector_part in selector for part in body.split(";") if part.strip()]


def test_colours_only_in_tokens():
    sheets = [path for path in sorted(CSS.glob("*.css")) if path.name != "tokens.css"]
    assert [path.name for path in sheets if path.name == "fonts.css"] == ["fonts.css"]
    assert [found for path in sheets for found in fixed_colours(path.read_text(encoding="utf-8"), path.name)] == []


def test_colour_check_catches_fixed_colours():
    css = ("/* #fff in a comment */ .a { color: #fff; background: rgb(0 0 0); }\n"
           ".b { border-color: HSL(0, 0%, 0%) } .c { box-shadow: 0 1px 2px rgba(0, 0, 0, 0.3); }\n"
           ".d { color: var(--text); background: url(/static/icons.svg#face); } #add { color: oklch(0.5 0 0) }")
    assert fixed_colours(css, "app.css") == ["app.css: color: #fff", "app.css: background: rgb(0 0 0)",
                                             "app.css: border-color: HSL(0, 0%, 0%)",
                                             "app.css: color: oklch(0.5 0 0)"]


def test_tokens_write_colours_as_six_digit_hex():
    """rgba() only for what is translucent: --backdrop, shadows and glows, and the glass (plan 50); every other colour
    is #RRGGBB."""
    css = COMMENT.sub("", TOKENS.read_text(encoding="utf-8"))
    odd = [declaration for _selector, body in RULE.findall(css) for declaration in body.split(";")
           if FIXED_COLOUR.search(re.sub(r"#[0-9A-Fa-f]{6}\b", "", declaration))
           and not re.search(r"--backdrop|shadow|--glass-|--glow-|--primary-glow|--nav-current", declaration)]
    assert odd == []


def test_both_themes_define_the_same_variables():
    themes = read_variables(TOKENS)
    assert sorted(themes) == sorted(THEMES)
    assert set(themes["dark"]) == set(themes["light"])
    assert COLOUR_VARIABLES <= set(themes["dark"])
    # A project's colour is any colour: /project-colors.css draws it (flowyard.web.project_colors).
    assert not [name for name in themes["dark"] if name.startswith("project-")]


def test_type_and_radius_tokens():
    """Type and radii do not change with the theme, so they live in a rule of their own on :root."""
    css = COMMENT.sub("", TOKENS.read_text(encoding="utf-8"))
    shared = {name: value for selector, body in RULE.findall(css) if " ".join(selector.split()) == ":root"
              for name, value in VARIABLE.findall(body)}
    assert {name: shared.get(name) for name in SHARED} == SHARED


def test_focus_rule_uses_the_focus_variable():
    """app.css takes the rule over from tokens.css once it exists; until then tokens.css has it."""
    sheets = [CSS / "app.css", TOKENS]
    rules = [declaration for path in sheets if path.exists()
             for declaration in declarations(path.read_text(encoding="utf-8"), ":focus-visible")]
    assert any(declaration.startswith("outline") and "var(--focus)" in declaration for declaration in rules), rules


def test_fonts_are_served_from_flowyard(client):
    css = (CSS / "fonts.css").read_text(encoding="utf-8")
    assert not re.search(r"https?:|//", COMMENT.sub("", css))
    faces = FONT_FACE.findall(css)
    for family, (folder, weights) in FONTS.items():
        own = [face for face in faces if f'font-family: "{family}"' in face]
        assert len(own) == 2, family
        for face in own:
            assert "font-display: swap" in face and f"font-weight: {weights}" in face and "unicode-range:" in face
            [source] = SOURCE.findall(face)
            assert source.startswith(f"/static/fonts/{folder}/") and source.endswith(".woff2"), source
            response = client.get(source)
            assert response.status_code == 200 and response.headers["content-type"] == "font/woff2"
            assert response.content[:4] == b"wOF2"
        assert "SIL OPEN FONT LICENSE" in (STATIC / "fonts" / folder / "OFL.txt").read_text(encoding="utf-8")


def test_pages_link_the_fonts_and_tokens_before_the_style(client, owner):
    page = client.get("/login")
    assert page.status_code == 200
    links = re.findall(r'<link rel="stylesheet" href="([^"?]+)(?:\?v=[0-9a-f]{12})?">', page.text)  # plan 52: versions
    assert links[:2] == ["/static/css/fonts.css", "/static/css/tokens.css"]
    for link in links:
        assert client.get(link).status_code == 200


def test_favicon_draws_the_mark():
    svg = (STATIC / "favicon.svg").read_text(encoding="utf-8")
    assert f'd="{MARK}"' in svg and 'fill="#0A0F22"' in svg and 'stroke="#3EE6C4"' in svg  # plan 52: Aurora
    assert 'stroke-width="2"' in svg and 'stroke-linecap="round"' in svg
