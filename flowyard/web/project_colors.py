# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the colour of a project is drawn: one class per colour (pc-<rrggbb>) that sets --pc-fg
(the square before a project's name, the icon on its tile) and --pc-bg (the tile) for the dark
theme and for the light one; overview.css draws .swatch and .tile with them. The CSP allows no
style attribute, so the classes come in a style sheet of their own, GET /project-colors.css
(web/projects.py): the colours of the projects the user sees, or one colour for the preview of
the colour field (app.js).

The colours of the themes are read from static/css/tokens.css, the one place that holds them. A
colour as it was picked is kept where it is clear enough; otherwise only its lightness moves (OKLCH,
flowyard.project_colors: the hue and the chroma stay, as far as the screen can show them, so it
looks like the same colour) until it is:
- the square has 3 : 1 against every plate it stands on (MARK_ON: the page, the side panel and its
  hover, the card, a raised row; WCAG 1.4.11), and 4.5 : 1 against its own tile, as the tiles of
  the step kinds and the named colours before had (tests/test_contrast.py checks 200 random ones);
- the tile is the colour as the dark theme draws it, mixed into --surface: 16 % on the dark card
  (the state colours' -bg are made so too), 25 % on the white one of the light theme, so a light
  tile is a pale tint of the colour, not of its darkened square.
So the six named colours of old (migration 0006 stored them as their dark squares) look as before
in the dark theme; the light theme darkens them a little less than its old tokens did."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path

from ..project_colors import channels, from_channels, from_oklch, normalize, oklch

TOKENS = Path(__file__).resolve().parent.parent / "static" / "css" / "tokens.css"
SHEET_PATH = "/project-colors.css"
THEME_SELECTORS = {':root, [data-theme="dark"]': "dark", '[data-theme="light"]': "light"}
# The selector each theme's rules of a colour start with (dark is the default of the page).
THEME_PREFIX = {"dark": "", "light": '[data-theme="light"] '}
MARK_ON = ("bg", "rail", "rail-raised", "surface", "raised")
TILE_ON = "surface"
TILE_SHARE = {"dark": 0.16, "light": 0.25}
MARK_CONTRAST = 3.0
TILE_CONTRAST = 4.5
# Halvings of the lightness while looking for the nearest one that is clear enough: far finer
# than the 256 steps of a channel.
STEPS = 20
COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
VARIABLE = re.compile(r"--([a-z0-9-]+)\s*:\s*(#[0-9A-Fa-f]{6})\s*(?:;|$)")


@lru_cache(maxsize=1)
def theme_colors() -> dict[str, dict[str, str]]:
    """Theme -> token name (without --) -> #rrggbb, every plain hex colour of tokens.css."""
    themes: dict[str, dict[str, str]] = {}
    for selector, body in RULE.findall(COMMENT.sub("", TOKENS.read_text(encoding="utf-8"))):
        theme = THEME_SELECTORS.get(" ".join(selector.split()))
        if theme is not None:
            themes[theme] = {name: value.lower() for name, value in VARIABLE.findall(body)}
    return themes


def luminance(color: str) -> float:
    """WCAG 2.2 relative luminance of a #rrggbb colour."""
    red, green, blue = (value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                        for value in channels(color))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def mix(color: str, base: str, share: float) -> str:
    """`share` of `color` over `base`."""
    return from_channels(*(under + share * (over - under) for over, under in zip(channels(color), channels(base))))


def _clear(square: str, tile: str, theme: dict[str, str]) -> bool:
    return contrast(square, tile) >= TILE_CONTRAST and all(contrast(square, theme[name]) >= MARK_CONTRAST
                                                           for name in MARK_ON)


def _clear_square(color: str, theme: dict[str, str], tile_of: Callable[[str], str]) -> str:
    """`color` if it is clear enough on the plates of `theme` and on its tile (tile_of(square)),
    else the nearest lightness of its hue and chroma that is: lighter on a dark theme, darker on
    a light one. White on the dark plates and black on the light ones always are."""
    if _clear(color, tile_of(color), theme):
        return color
    lightness, chroma, hue = oklch(color)
    low, high = lightness, (1.0 if luminance(theme[TILE_ON]) < 0.5 else 0.0)
    best = from_oklch(high, chroma, hue)
    for _ in range(STEPS):
        middle = (low + high) / 2
        candidate = from_oklch(middle, chroma, hue)
        if _clear(candidate, tile_of(candidate), theme):
            high, best = middle, candidate
        else:
            low = middle
    return best


@lru_cache(maxsize=4096)
def derive(color: str) -> dict[str, tuple[str, str]]:
    """Theme -> (square, tile) of a stored colour (#rrggbb)."""
    themes = theme_colors()
    dark, light = themes["dark"], themes["light"]
    dark_square = _clear_square(color, dark, lambda square: mix(square, dark[TILE_ON], TILE_SHARE["dark"]))
    light_tile = mix(dark_square, light[TILE_ON], TILE_SHARE["light"])
    light_square = _clear_square(color, light, lambda _square: light_tile)
    return {"dark": (dark_square, mix(dark_square, dark[TILE_ON], TILE_SHARE["dark"])),
            "light": (light_square, light_tile)}


def class_name(value: str) -> str:
    """The class of a colour (pc-<rrggbb>); "" for what is no colour, which draws the default
    grey of .swatch and .tile."""
    color = normalize(value)
    return f"pc-{color[1:]}" if color else ""


def stylesheet(colors: Iterable[str]) -> str:
    """The rules of `colors` (each once, in order; what is no colour left out): per colour one
    for the dark theme and one for the light."""
    rules = []
    for color in sorted({stored for value in colors if (stored := normalize(value))}):
        for theme, (square, tile) in derive(color).items():
            rules.append(f"{THEME_PREFIX[theme]}.{class_name(color)} {{ --pc-fg: {square}; --pc-bg: {tile}; }}")
    return "".join(f"{rule}\n" for rule in rules)


def version(css: str) -> str:
    """What the address of a style sheet carries (?v=): its content's hash, so the same address
    always means the same rules and the browser may keep them."""
    return hashlib.sha256(css.encode()).hexdigest()[:16]


def href(colors: Iterable[str]) -> str:
    """The address of the style sheet of `colors` (a page links the colours its user sees)."""
    return f"{SHEET_PATH}?v={version(stylesheet(colors))}"
