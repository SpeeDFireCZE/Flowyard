# SPDX-License-Identifier: AGPL-3.0-or-later
"""The look Aurora's glass (plan 50): static/css/glass.css lays the aurora under the pages and makes the panels glass,
only where the browser blurs what is behind (@supports backdrop-filter), and gives every glass panel back its opaque
plate where the person asked for less transparency or more contrast."""
import re
from pathlib import Path

import pytest

import flowyard

pytestmark = pytest.mark.guard

CSS = Path(flowyard.__file__).resolve().parent / "static" / "css"
TEMPLATES = Path(flowyard.__file__).resolve().parent / "templates"
SUPPORTS = "@supports (backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))"
FALLBACK = "@media (prefers-reduced-transparency: reduce), (prefers-contrast: more)"
OPAQUE = {"var(--bg)", "var(--rail)", "var(--surface)", "var(--raised)", "var(--canvas)"}


def blocks(css: str) -> list[tuple[str, str]]:
    """(prelude, body) of the top-level blocks of `css`, comments left out."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    found, depth, start, prelude_start = [], 0, 0, 0
    for index, char in enumerate(css):
        if char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                found.append((" ".join(css[prelude_start:start].split()), css[start + 1:index]))
                prelude_start = index + 1
    return found


def rules(body: str) -> dict[str, dict[str, str]]:
    """Selector (as written, spaces folded) -> its declarations, of the plain rules of `body` (two rules of one selector
    merged, the later winning, as the browser takes them)."""
    out: dict[str, dict[str, str]] = {}
    for selector, declarations in blocks(body):
        out.setdefault(selector, {}).update({name.strip(): value.strip() for name, _, value in
                                             (part.partition(":") for part in declarations.split(";") if ":" in part)})
    return out


@pytest.fixture(scope="module")
def sheet():
    return blocks((CSS / "glass.css").read_text(encoding="utf-8"))


def test_every_page_links_the_glass_last():
    for template in ("base.html", "editor.html"):
        page = re.sub(r"<noscript>.*?</noscript>", "", (TEMPLATES / template).read_text(), flags=re.DOTALL)
        links = re.findall(r"<link rel=\"stylesheet\" href=\"\{\{ asset\('/static/css/([^']+)'\) \}\}\">", page)
        # motion (plan 54) and still after the glass, linked by look_sheets with their media (_look.html, 7. 12.)
        assert links[-1] == "glass.css" and "look_sheets(" in page.split("glass.css", 1)[1], (template, links)


def test_the_aurora_lies_under_every_page(sheet):
    plain = rules("".join(f"{prelude}{{{body}}}" for prelude, body in sheet if not prelude.startswith("@")))
    # the plate and the lights apart (the review of plan 50): a browser without color-mix() drops the lights only
    assert plain["body"]["background-color"] == "var(--bg)" and plain["body"]["background-image"] == "var(--aurora)"
    assert "var(--bg)" not in (CSS / "tokens.css").read_text(encoding="utf-8").split("--aurora:")[1].split(";")[0]


def test_glass_only_where_the_browser_blurs(sheet):
    """backdrop-filter and the glass tokens appear only inside the @supports block, and each glass rule sets both
    spellings of the filter (Safari still wants -webkit-)."""
    outside = "".join(body for prelude, body in sheet if prelude != SUPPORTS)
    assert "backdrop-filter: var" not in outside and "var(--glass-" not in outside.replace("var(--glass-shine)", "")
    [inside] = [body for prelude, body in sheet if prelude == SUPPORTS]
    glass = {selector: found for selector, found in rules(inside).items() if found.get("backdrop-filter", "none") != "none"}
    assert len(glass) >= 3  # the side panel, the cards, what floats
    for selector, found in glass.items():
        assert found["backdrop-filter"] == found["-webkit-backdrop-filter"] == "var(--glass-blur)", selector
        assert found["background"].startswith("var(--glass-"), selector


def test_less_transparency_or_more_contrast_gets_the_opaque_plates(sheet):
    [inside] = [body for prelude, body in sheet if prelude == SUPPORTS]
    [fallback] = [body for prelude, body in sheet if prelude == FALLBACK]
    glass = [selector for selector, found in rules(inside).items() if found.get("backdrop-filter", "none") != "none"]
    opaque = rules(fallback)
    assert opaque["body"]["background-image"] == "none"
    for selector in glass:
        assert selector in opaque, selector
        assert opaque[selector]["backdrop-filter"] == opaque[selector]["-webkit-backdrop-filter"] == "none", selector
        assert opaque[selector]["background"] in OPAQUE, selector
        # more contrast asked: the edges of the plates are the plain lines again (the review of plan 50)
        edges = {value for name, value in opaque[selector].items() if name.startswith("border") and "color" in name}
        assert edges and edges <= {"var(--line)", "var(--line-strong)"}, selector


def test_each_workflow_of_the_list_is_a_card_of_its_own():
    """The owner, 5. 12. (plan 50): space between the workflows: the list is a column of cards with a gap, each row
    with its own edge and corners, and of glass as the cards are."""
    found = rules((CSS / "overview.css").read_text(encoding="utf-8"))
    assert found[".workflow-list"]["display"] == "flex" and found[".workflow-list"]["gap"] == "10px"
    assert "border" not in found[".workflow-list"] and "background" not in found[".workflow-list"]
    row = found[".workflow-row"]
    assert row["border"] == "1px solid var(--line)" and row["border-radius"] == "var(--radius-card)"
    [inside] = [body for prelude, body in blocks((CSS / "glass.css").read_text(encoding="utf-8")) if prelude == SUPPORTS]
    assert any(".workflow-row" in [part.strip() for part in selector.split(",")] for selector in rules(inside))


# --- the editor (plan 50, task 6) ------------------------------------------------------------------------------------
# Its own rules come in its bundle after glass.css, so the glass names the editor's page (.editor-page …): one class
# more than the editor's rule, whatever comes later.
EDITOR_GLASS = (".editor-page .editor-bar", ".editor-page .store", ".editor-page .step-toolbar",
                ".editor-page .edge-toolbar")
KINDS = ("trigger", "action", "logic", "data")


def test_the_editor_s_bars_and_windows_are_glass(sheet):
    [inside] = [body for prelude, body in sheet if prelude == SUPPORTS]
    glass = {part.strip() for selector, found in rules(inside).items() if "backdrop-filter" in found
             for part in selector.split(",")}
    assert set(EDITOR_GLASS) <= glass
    # the canvas lets the aurora through, where there is glass; the opaque canvas where there is none
    canvas = rules(inside)[".editor-page .editor-body, .editor-page .run-canvas"]
    assert canvas["background-color"] == "transparent"
    [fallback] = [body for prelude, body in sheet if prelude == FALLBACK]
    assert rules(fallback)[".editor-page .editor-body, .editor-page .run-canvas"]["background-color"] == "var(--canvas)"
    # Vue Flow paints its own canvas (#141414 in a dark colour scheme): its variable lets the aurora through too
    assert rules(inside)[".editor-page .vue-flow"]["--xy-background-color"] == "transparent"
    assert rules(fallback)[".editor-page .vue-flow"]["--xy-background-color"] == "var(--canvas)"


def test_a_step_s_window_is_no_glass(sheet):
    """The owner, 7. 12.: the aurora glowed through a step's window (under its data): the window is opaque, as a
    page's card, in both looks, with or without glass."""
    assert not [prelude for prelude, body in sheet if ".settings-window" in prelude + body]  # the glass leaves it alone
    editor = (Path(flowyard.__file__).resolve().parents[1] / "frontend" / "src" / "editor.css").read_text(encoding="utf-8")
    (window,) = re.findall(r"^\.settings-window \{([^}]*)\}", editor, flags=re.M)
    assert "background: var(--surface);" in window and "backdrop-filter" not in window


def test_steps_glow_in_their_kind_s_colour_and_are_never_blurred(sheet):
    """A flow of dozens of steps pans smoothly: no step carries a backdrop-filter. Each kind glows in its colour, at
    no specificity (:where), so a selected or marked step's ring (the editor's own rules) still wins."""
    for selector, found in rules("".join(body for prelude, body in sheet if prelude.startswith("@")) +
                                 "".join(f"{p}{{{b}}}" for p, b in sheet if not p.startswith("@"))).items():
        if ".step" in selector and "toolbar" not in selector:
            assert "backdrop-filter" not in found, selector
    plain = rules("".join(f"{prelude}{{{body}}}" for prelude, body in sheet if not prelude.startswith("@")))
    for kind in KINDS:  # a step on the canvas only: the data panel of a step's window is .step-data too (the owner, 7. 12.)
        assert plain[f":where(.step.step-{kind})"]["box-shadow"] == f"var(--glow-{kind})", kind
        assert f":where(.step-{kind})" not in plain, kind
    # translucent only where the browser mixes colours (else the step would lose its plate: the review of plan 50)
    [mixing] = [body for prelude, body in sheet if prelude == "@supports (color: color-mix(in srgb, red 50%, transparent))"]
    assert "color-mix(in srgb, var(--surface)" in rules(mixing)[".editor-page .step"]["background-color"]
    assert "background:" not in mixing  # the off step's stripes stay


def test_a_card_with_an_open_menu_lies_over_the_next_ones(sheet):
    """Found by the walk-through (plan 50): a pane of glass (backdrop-filter) is a layer of its own, so a menu that
    opens out of one card went under the next card, and a click on Move hit the next workflow. The card or row whose
    menu is open is lifted over its neighbours."""
    plain = rules("".join(f"{prelude}{{{body}}}" for prelude, body in sheet if not prelude.startswith("@")))
    lifted = plain[".card:has([aria-expanded=\"true\"]), .workflow-row:has([aria-expanded=\"true\"])"]
    assert lifted["position"] == "relative" and int(lifted["z-index"]) > 1


def test_the_editor_s_bar_lies_over_the_canvas(sheet):
    """Found by the walk-through too: the bar of glass is a layer of its own, so the Save menu dropping out of it went
    under the canvas (and the corner's buttons, z-index 4). With glass the bar lies over them."""
    [inside] = [body for prelude, body in sheet if prelude == SUPPORTS]
    found = rules(inside)
    bar, status = found[".editor-page .editor-bar"], found[".editor-page .editor-status:not(:empty)"]
    assert bar["position"] == status["position"] == "relative" and int(status["z-index"]) > 5
    # the Save menu drops over the strip of the status under the bar too (the walk-through: it hid Save to UAT)
    assert int(bar["z-index"]) > int(status["z-index"])
    # and over an open step's window, whose backdrop lies in the page's layer (the review of plan 50, I-1)
    app = (Path(flowyard.__file__).resolve().parents[1] / "frontend" / "src" / "editor.css").read_text(encoding="utf-8")
    backdrop = re.search(r"\.settings-backdrop \{[^}]*z-index: (\d+)", app)
    assert backdrop and int(bar["z-index"]) > int(backdrop.group(1))


def test_the_page_s_own_small_text_is_lighter_and_the_panel_floats(sheet):
    """The owner, 5. 12. (the design): the side panel floats, a rounded pane apart from the page's edges, on a wide
    screen; the page's own small text (on the lights, not in a card) is --text-page, light enough over them."""
    [inside] = [body for prelude, body in sheet if prelude == SUPPORTS]
    found = rules(inside)
    small = found[".page-head .subtitle, .list-count, .pager-status, .pager-size-label"]
    assert small["color"] == "var(--text-page)"
    [wide] = [body for prelude, body in blocks(inside) if prelude == "@media (min-width: 861px)"]
    panel = rules(wide)[".sidebar"]
    assert panel["border-radius"].startswith("calc(var(--radius-card)") and panel["top"] == "16px"
    current = found[".side-link[aria-current=\"page\"]"]
    assert current["background"] == "var(--nav-current)" and "var(--nav-current-glow)" in current["box-shadow"]
