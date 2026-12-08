# SPDX-License-Identifier: AGPL-3.0-or-later
"""WCAG contrast of the colour tokens, in both themes.

flowyard/static/css/tokens.css holds the colours twice: for the dark theme (the default, selector
`:root, [data-theme="dark"]`) and for the light one (`[data-theme="light"]`). Text needs 4.5 : 1 on
every surface it stands on; the borders of controls (`line-strong`), the focus outline and icons need
3 : 1 (WCAG 1.4.11). `--line` is decoration and is checked by eye only.
"""
import random
import re
from pathlib import Path

import pytest

import flowyard
from flowyard.nodes.sections import SECTIONS
from flowyard.web import project_colors

pytestmark = pytest.mark.guard

TOKENS = Path(flowyard.__file__).resolve().parent / "static" / "css" / "tokens.css"
THEME_SELECTORS = {':root, [data-theme="dark"]': "dark", '[data-theme="light"]': "light"}
THEMES = ("dark", "light")
COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
VARIABLE = re.compile(r"--([a-z0-9-]+)\s*:\s*([^;]+?)\s*(?:;|$)")
HEX = re.compile(r"#[0-9A-Fa-f]{6}")
TEXT = 4.5
NON_TEXT = 3.0
STATES = ("ok", "warn", "danger", "info")
STEP_KINDS = ("trigger", "action", "logic", "data")
# --rail: the side panel, whose menu, foot and focus ring stand on it; --rail-raised: its hover
# and current item.
TEXT_PAIRS = [*((text, surface) for text in ("text", "text-muted")
                for surface in ("bg", "rail", "rail-raised", "surface", "raised", "field")),
              ("on-primary", "primary"), *((state, f"{state}-bg") for state in STATES)]
CONTROL_PAIRS = [("line-strong", "field"), ("line-strong", "surface")]
LINK_PAIRS = [("focus", "bg"), ("focus", "rail"), ("focus", "surface")]
TILE_PAIRS = [(f"cat-{kind}-fg", f"cat-{kind}-bg") for kind in STEP_KINDS]
NOTE_PAIRS = [("note-fg", "note-bg")]  # a sticky note's text on its paper (plan 62)
# The colours of projects are any #rrggbb, drawn per theme by flowyard.web.project_colors: the
# tile of a workflow carries its icon in the square's colour on the tile's, and the small square
# before a project's name (the side panel, the chip of a row) stands on the page, the panel and its
# hover, the card and a raised row. The tile is held to the contrast of text, as the tiles of the
# step kinds are, so a colour stays readable wherever it is put.
PROJECT_PLATES = ("bg", "rail", "rail-raised", "surface", "raised")
# The six named colours of before migration 0006, black, white and the primaries, then 200 random
# ones (always the same: the seed).
PROJECT_SAMPLES = ["#a39fad", "#f0c25e", "#7db2ff", "#c2a2ff", "#5fd0ae", "#f07a7a", "#000000", "#ffffff",
                   "#ff0000", "#00ff00", "#0000ff", "#ffff00", "#00ffff", "#ff00ff", "#808080", "#222127",
                   "#ecebf0"]
RANDOM_PROJECT_COLOURS = 200
# The forms (templates/_macros.html): the error under a field is --danger text on the card, the
# border of a field with a problem is --danger on --field, and the summary of the problems is
# text on --danger-bg. The toast is a --surface plate with an icon in the colour of its level.
FORM_TEXT_PAIRS = [("danger", "surface"), ("text", "danger-bg")]
FORM_CONTROL_PAIRS = [("danger", "field"), *((state, "surface") for state in STATES)]


def read_variables(path: Path) -> dict[str, dict[str, str]]:
    """Theme -> variable name (without the leading --) -> value as written, for both theme rules."""
    themes: dict[str, dict[str, str]] = {}
    for selector, body in RULE.findall(COMMENT.sub("", path.read_text(encoding="utf-8"))):
        theme = THEME_SELECTORS.get(" ".join(selector.split()))
        if theme is not None:
            assert theme not in themes, f"the {theme} theme is defined twice"
            themes[theme] = dict(VARIABLE.findall(body))
    return themes


def read_tokens(path: Path) -> dict[str, dict[str, str]]:
    """Theme -> variable name (without the leading --) -> #RRGGBB, only the plain hex colours."""
    return {theme: {name: value for name, value in variables.items() if HEX.fullmatch(value)}
            for theme, variables in read_variables(path).items()}


def relative_luminance(colour: str) -> float:
    """WCAG 2.2 relative luminance of a #RRGGBB colour."""
    channels = (int(colour[index:index + 2], 16) / 255 for index in (1, 3, 5))
    red, green, blue = (value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(foreground: str, background: str) -> float:
    lighter, darker = sorted((relative_luminance(foreground), relative_luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def weak_pairs(theme: dict[str, str], pairs: list[tuple[str, str]], minimum: float) -> list[str]:
    """Every pair of `pairs` below `minimum` in `theme` (or with a colour missing), as text."""
    weak = []
    for foreground, background in pairs:
        if foreground not in theme or background not in theme:
            weak.append(f"{foreground} on {background}: missing")
        elif (ratio := contrast(theme[foreground], theme[background])) < minimum:
            weak.append(f"{foreground} on {background}: {ratio:.2f} < {minimum}")
    return weak


def weak_in_both_themes(pairs: list[tuple[str, str]], minimum: float) -> list[str]:
    tokens = read_tokens(TOKENS)
    assert sorted(tokens) == sorted(THEMES)
    return [f"{name}: {problem}" for name in THEMES for problem in weak_pairs(tokens[name], pairs, minimum)]


def test_text_contrast():
    assert weak_in_both_themes(TEXT_PAIRS, TEXT) == []


def test_sticky_note_contrast():
    assert weak_in_both_themes(NOTE_PAIRS, TEXT) == []


def test_control_and_focus_contrast():
    """The focus colour is also the colour of links, so it needs the contrast of text."""
    assert weak_in_both_themes(CONTROL_PAIRS, NON_TEXT) == []
    assert weak_in_both_themes(LINK_PAIRS, TEXT) == []


def test_form_problem_and_toast_contrast():
    assert weak_in_both_themes(FORM_TEXT_PAIRS, TEXT) == []
    assert weak_in_both_themes(FORM_CONTROL_PAIRS, NON_TEXT) == []


SERVICES = [key for key, _label in SECTIONS if key not in ("trigger", "action", "logic", "data", "custom")]
SERVICE_TILE_PAIRS = [(f"svc-{kind}-fg", f"svc-{kind}-bg") for kind in SERVICES]


def test_service_tiles_contrast():
    """Plan 72: a service's drawing on its tile in the store, at least 3:1 in both themes (no brand's logo, its
    colour)."""
    assert weak_in_both_themes(SERVICE_TILE_PAIRS, NON_TEXT) == []


def test_step_kind_tiles_contrast():
    """The tile of a step kind carries an icon in its foreground colour."""
    assert weak_in_both_themes(TILE_PAIRS, NON_TEXT) == []


def weak_project_colour(colour: str, tokens: dict[str, dict[str, str]],
                        derived: dict[str, tuple[str, str]]) -> list[str]:
    """What is too weak of a project colour as `derived` draws it (theme -> (square, tile))."""
    weak = []
    for theme in THEMES:
        square, tile = derived[theme]
        if (ratio := contrast(square, tile)) < TEXT:
            weak.append(f"{colour} {theme}: square {square} on tile {tile}: {ratio:.2f} < {TEXT}")
        weak += [f"{colour} {theme}: square {square} on {plate}: {ratio:.2f} < {NON_TEXT}" for plate in PROJECT_PLATES
                 if (ratio := contrast(square, tokens[theme][plate])) < NON_TEXT]
    return weak


def test_project_colour_contrast():
    """Any colour one picks, in both themes."""
    tokens = read_tokens(TOKENS)
    picker = random.Random(20261127)
    colours = PROJECT_SAMPLES + [f"#{picker.randrange(0x1000000):06x}" for _ in range(RANDOM_PROJECT_COLOURS)]
    assert len(set(colours)) == len(PROJECT_SAMPLES) + RANDOM_PROJECT_COLOURS
    assert [problem for colour in colours
            for problem in weak_project_colour(colour, tokens, project_colors.derive(colour))] == []


def test_project_colour_check_catches_a_weak_square():
    tokens = read_tokens(TOKENS)
    weak = {"dark": ("#3a3841", "#2d2c33"), "light": ("#000000", "#ffffff")}
    problems = weak_project_colour("#3a3841", tokens, weak)
    assert problems and all(problem.startswith("#3a3841 dark: square #3a3841 on ") for problem in problems)


def test_contrast_check_catches_a_bad_pair():
    assert contrast("#777777", "#888888") < NON_TEXT
    assert round(contrast("#000000", "#FFFFFF"), 2) == 21.0
    assert contrast("#FFFFFF", "#000000") == contrast("#000000", "#FFFFFF")
    theme = {"text": "#777777", "bg": "#888888", "surface": "#000000"}
    assert weak_pairs(theme, [("text", "bg"), ("text", "surface")], TEXT) == ["text on bg: 1.26 < 4.5"]
    assert weak_pairs(theme, [("text", "field")], TEXT) == ["text on field: missing"]


def test_reader_takes_both_themes_and_only_hex_colours(tmp_path):
    css = tmp_path / "tokens.css"
    css.write_text('/* a {} */\n:root,\n  [data-theme="dark"] { --bg: #18171B; --backdrop: rgba(0,0,0,.5); '
                   'color-scheme: dark; }\n[data-theme="light"] { --bg: #F4F3F7 }\n'
                   ':focus-visible { outline: 2px solid var(--focus); }\n', encoding="utf-8")
    assert read_variables(css) == {"dark": {"bg": "#18171B", "backdrop": "rgba(0,0,0,.5)"},
                                   "light": {"bg": "#F4F3F7"}}
    assert read_tokens(css) == {"dark": {"bg": "#18171B"}, "light": {"bg": "#F4F3F7"}}


def test_muted_text_meets_the_enhanced_contrast():
    """The review of the GUI, 4. 12. (accesslint, AAA 1.4.6): hints, dates and labels in --text-muted at 7 : 1 on
    every surface they stand on, as the main text."""
    pairs = [("text-muted", surface) for surface in ("bg", "rail", "rail-raised", "surface", "raised", "field")]
    assert weak_in_both_themes(pairs, 7.0) == []


# --- plan 50, the look Aurora: text on glass over the brightest light of the aurora ---------------------------------
# The panels (side panel, cards, the floating dialogs, menus and toasts) are glass: --glass-<kind> is a translucent
# rgba() over the page, whose background (--aurora) is --bg with soft lights (`color-mix(in srgb, var(--aurora-N) P%,
# transparent)`). The worst place for text is the glass over a light at its full strength: text needs 7 : 1 there
# (the main text, as muted text has on every opaque surface), muted text and links 4.5 : 1.
GLASSES = ("panel", "card", "float")
GLASS_TEXT = {"text": 7.0, "text-muted": TEXT, "focus": TEXT}
RGBA = re.compile(r"rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([0-9.]+)\s*\)")
LIGHT = re.compile(r"color-mix\(\s*in srgb\s*,\s*var\(--(aurora-\d)\)\s+([0-9.]+)%\s*,\s*transparent\s*\)")


def blend(base: str, top: tuple[int, int, int], alpha: float) -> str:
    channels = [int(base[index:index + 2], 16) for index in (1, 3, 5)]
    return "#" + "".join(f"{round(low + (high - low) * alpha):02x}" for low, high in zip(channels, top))


def glass_plates(variables: dict[str, str], tokens: dict[str, str]) -> dict[str, list[str]]:
    """Glass -> the colours it shows: over --bg alone and over each light of --aurora at its strength."""
    lights = [(tokens[name], float(percent) / 100) for name, percent in LIGHT.findall(variables["aurora"])]
    assert lights, "--aurora has no light"
    grounds = [tokens["bg"]] + [blend(tokens["bg"], tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5)), strength)
                                for colour, strength in lights]
    plates = {}
    for glass in GLASSES:
        found = RGBA.fullmatch(variables[f"glass-{glass}"])
        assert found, f"--glass-{glass} is no rgba(): {variables[f'glass-{glass}']}"
        red, green, blue, alpha = int(found[1]), int(found[2]), int(found[3]), float(found[4])
        plates[glass] = [blend(ground, (red, green, blue), alpha) for ground in grounds]
    return plates


def test_text_on_glass_over_the_aurora():
    variables, tokens = read_variables(TOKENS), read_tokens(TOKENS)
    weak = []
    for theme in THEMES:
        for glass, plates in glass_plates(variables[theme], tokens[theme]).items():
            for name, minimum in GLASS_TEXT.items():
                worst = min(contrast(tokens[theme][name], plate) for plate in plates)
                if worst < minimum:
                    weak.append(f"{theme}: {name} on glass-{glass}: {worst:.2f} < {minimum}")
    assert weak == []


def test_glass_check_catches_a_clear_glass():
    variables = {"aurora": "radial-gradient(at 0 0, color-mix(in srgb, var(--aurora-1) 80%, transparent), transparent), "
                           "var(--bg)", "glass-panel": "rgba(255, 255, 255, 0.05)", "glass-card": "rgba(0, 0, 0, 0.9)",
                 "glass-float": "rgba(0, 0, 0, 0.9)"}
    tokens = {"bg": "#000000", "aurora-1": "#FFFFFF", "text": "#FFFFFF"}
    plates = glass_plates(variables, tokens)
    assert min(contrast(tokens["text"], plate) for plate in plates["panel"]) < 2


# Text that stands on the page itself, over the lights at their full strength (the review of plan 50; the owner, 5. 12.:
# the lights as strong as the design shows them): the headings (--text) and the page's small text, the subtitle, the
# count and the pager, in its own --text-page (glass.css) at 4.5 : 1; the focus ring 3 : 1 (no link stands on the
# bare page: the page's links are in cards, panels and toasts, all glass).
PAGE_TEXT = {"text": TEXT, "text-page": TEXT, "focus": NON_TEXT}


def test_text_on_the_page_over_the_aurora():
    variables, tokens = read_variables(TOKENS), read_tokens(TOKENS)
    weak = []
    for theme in THEMES:
        found = tokens[theme]
        for name, percent in LIGHT.findall(variables[theme]["aurora"] + variables[theme]["aurora-calm"]):
            light = tuple(int(found[name][i:i + 2], 16) for i in (1, 3, 5))
            plate = blend(found["bg"], light, float(percent) / 100)
            weak += [f"{theme}: {text} over {name} at {percent}%: {contrast(found[text], plate):.2f} < {minimum}"
                     for text, minimum in PAGE_TEXT.items() if contrast(found[text], plate) < minimum]
    assert weak == []


def test_the_lights_are_not_too_faint():
    """The owner, 5. 12.: dimmed for small text, the lights "did not look like the design at all"; 7. 12.: four
    colliding colours were too loud. Two neighbouring lights, calmer, still there (tests/test_look_choices.py)."""
    variables = read_variables(TOKENS)["dark"]
    strengths = {name: float(percent) for name, percent in LIGHT.findall(variables["aurora"])}
    assert min(strengths.values()) >= 30
