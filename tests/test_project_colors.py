# SPDX-License-Identifier: AGPL-3.0-or-later
"""The colours of projects: any #rrggbb (flowyard.project_colors), a colour of its own for a new
project, far from the hues of the others, and the style sheet that draws them in both themes
(flowyard.web.project_colors, GET /project-colors.css). The contrast of the derived colours is
checked in tests/test_contrast.py."""
from __future__ import annotations

import itertools
import re
from html import unescape

import pytest

from flowyard import project_colors, projects
from flowyard.models import User
from flowyard.web import project_colors as web_colors
from tests._world import build, sign_in


def hue_distance(first: float, second: float) -> float:
    """How far apart two hues are on the circle (0-180 degrees)."""
    distance = abs(first - second) % 360
    return min(distance, 360 - distance)


def smallest_distance(colors: list[str]) -> float:
    hues = [project_colors.hue(color) for color in colors]
    assert None not in hues, colors
    return min(hue_distance(first, second) for first, second in itertools.combinations(hues, 2))


# --- what a colour may be -----------------------------------------------------------------------

@pytest.mark.parametrize(("value", "stored"), [
    ("#7db2ff", "#7db2ff"), ("#7DB2FF", "#7db2ff"), ("#AbC", "#aabbcc"), ("#000", "#000000"),
    (" #f0c25e ", "#f0c25e"),
])
def test_a_colour_is_hex_in_any_case_stored_as_six_lowercase_digits(value, stored):
    assert project_colors.normalize(value) == stored


@pytest.mark.parametrize("value", [
    "", "grey", "blue", "7db2ff", "#7db2f", "#7db2ff0", "#7db2ff00", "#12", "#ggg", "#7db2fg", "# 7db2ff",
    "#７db2ff", "rgb(0, 0, 0)", "#7db2ff;", "#7db2ff\n#000000",
])
def test_anything_else_is_no_colour(value):
    assert project_colors.normalize(value) is None


def test_the_hue_of_a_colour_is_perceptual_and_none_for_a_grey():
    """The hue of OKLCH: the eye sees equal steps of it as equal, unlike those of HSL, where the
    greens take a third of the circle."""
    assert round(project_colors.hue("#ff0000")) == 29
    assert round(project_colors.hue("#00ff00")) == 142
    assert round(project_colors.hue("#0000ff")) == 264
    assert round(project_colors.hue("#7db2ff")) == 258
    # Greys have no hue worth keeping apart: the personal projects' colour is one.
    assert project_colors.hue(project_colors.PERSONAL) is None
    assert project_colors.hue("#808080") is None


# --- a colour of its own ------------------------------------------------------------------------

def test_the_next_hue_is_in_the_middle_of_the_largest_gap():
    assert project_colors.next_hue([]) == project_colors.FIRST_HUE
    assert project_colors.next_hue([215.0]) == 35.0
    assert project_colors.next_hue([10.0, 100.0]) == 235.0
    # Equal gaps: the first one going round from 0.
    assert project_colors.next_hue([0.0, 90.0, 180.0, 270.0]) == 45.0
    assert project_colors.next_hue([350.0, 20.0]) == 185.0


def test_the_suggestion_keeps_away_from_the_hues_of_the_given_colours_and_ignores_greys():
    suggested = project_colors.suggest(["#7db2ff", project_colors.PERSONAL, "not a colour"])
    assert project_colors.normalize(suggested) == suggested
    assert hue_distance(project_colors.hue(suggested), project_colors.hue("#7db2ff")) > 179


def test_twelve_suggestions_in_a_row_all_differ_by_at_least_20_degrees():
    colors: list[str] = []
    for _ in range(12):
        colors.append(project_colors.suggest(colors))
    assert len(set(colors)) == 12
    assert smallest_distance(colors) >= 20


def test_suggestions_share_their_lightness_and_strength():
    """Only the hue changes, so no suggestion stands out or fades next to the others (OKLCH
    lightness and chroma; a hue the screen cannot show that strongly gets a little less)."""
    colors: list[str] = []
    for _ in range(24):
        colors.append(project_colors.suggest(colors))
    for color in colors:
        lightness, chroma, _hue = project_colors.oklch(color)
        assert lightness == pytest.approx(project_colors.SUGGESTED_LIGHTNESS, abs=0.01), color
        assert project_colors.SUGGESTED_CHROMA - 0.03 < chroma < project_colors.SUGGESTED_CHROMA + 0.01, color


# --- drawing a colour in both themes ------------------------------------------------------------

# The six named colours before migration 0006, as the dark theme draws them: the square (-fg) kept as picked, the
# tile (-bg) the colour at 16 % over --surface (since plan 50 the Aurora's surface, so other tiles than before).
NAMED = {"yellow": ("#f0c25e", "#383740"), "blue": ("#7db2ff", "#26345a"), "violet": ("#c2a2ff", "#31315a"),
         "green": ("#5fd0ae", "#21394d"), "red": ("#f07a7a", "#382b44")}


@pytest.mark.parametrize("name", sorted(NAMED))
def test_the_dark_theme_draws_the_named_colours_as_before(name):
    square, tile = NAMED[name]
    assert web_colors.derive(square)["dark"] == (square, tile)


def test_a_colour_too_dark_for_the_dark_theme_gets_lighter_and_keeps_its_hue():
    navy = "#1a237e"
    dark_square, _tile = web_colors.derive(navy)["dark"]
    light_square, _tile = web_colors.derive(navy)["light"]
    assert dark_square != navy and light_square == navy  # dark enough already for white
    assert sum(project_colors.channels(dark_square)) > sum(project_colors.channels(navy))
    assert hue_distance(project_colors.hue(dark_square), project_colors.hue(navy)) < 2


def test_the_light_theme_darkens_a_light_colour():
    square, tile = web_colors.derive("#f0c25e")["light"]
    assert sum(project_colors.channels(square)) < sum(project_colors.channels("#f0c25e"))
    assert sum(project_colors.channels(tile)) > sum(project_colors.channels(square))
    assert hue_distance(project_colors.hue(square), project_colors.hue("#f0c25e")) < 2


def test_the_class_of_a_colour():
    assert web_colors.class_name("#7DB2FF") == "pc-7db2ff"
    assert web_colors.class_name("#abc") == "pc-aabbcc"
    assert web_colors.class_name("grey") == ""  # no class: the grey default of .swatch and .tile


def test_the_style_sheet_has_one_rule_per_colour_and_theme():
    css = web_colors.stylesheet(["#7db2ff", "#7DB2FF", "#abc", "not a colour"])
    rules = [line for line in css.splitlines() if line]
    dark_blue, light_blue = web_colors.derive("#7db2ff")["dark"], web_colors.derive("#7db2ff")["light"]
    assert rules[:2] == [f".pc-7db2ff {{ --pc-fg: {dark_blue[0]}; --pc-bg: {dark_blue[1]}; }}",
                         f'[data-theme="light"] .pc-7db2ff {{ --pc-fg: {light_blue[0]}; --pc-bg: {light_blue[1]}; }}']
    assert [rule.split(" {")[0] for rule in rules] == [".pc-7db2ff", '[data-theme="light"] .pc-7db2ff', ".pc-aabbcc",
                                                       '[data-theme="light"] .pc-aabbcc']
    assert web_colors.stylesheet([]) == ""


def test_the_version_of_the_style_sheet_follows_its_content():
    first = web_colors.href(["#7db2ff", "#f0c25e"])
    assert first == web_colors.href(["#f0c25e", "#7db2ff", "#7DB2FF"])
    assert first != web_colors.href(["#7db2ff"])
    assert first.startswith("/project-colors.css?v=")


# --- the style sheet of the pages ---------------------------------------------------------------

LINK = re.compile(r'<link rel="stylesheet" href="(/project-colors\.css\?[^"]*)">')
LONG_CACHE = "private, max-age=31536000, immutable"


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:  # a team project of Olivia's alone: Mia does not see it
        ids["secret"] = projects.create_team(db, db.get(User, people["owner"].id), name="Secret", color="#123456",
                                             description="").id
    return people, ids


def sheet_of(html: str) -> str:
    """The address of the colours' style sheet a page links in its head."""
    head = html.split("</head>", 1)[0]
    found = LINK.findall(head)
    assert len(found) == 1, found
    return unescape(found[0])


def test_a_page_links_the_colours_its_user_sees_and_nothing_more(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    href = sheet_of(client.get("/").text)
    assert href == web_colors.href(["#a39fad", "#7db2ff"])  # her personal project and Finance
    response = client.get(href)
    assert (response.status_code, response.headers["content-type"]) == (200, "text/css; charset=utf-8")
    assert response.headers["cache-control"] == LONG_CACHE
    assert response.text == web_colors.stylesheet(["#a39fad", "#7db2ff"])
    # Only colours: no name, no id, nothing of Secret.
    assert "pc-123456" not in response.text and "Finance" not in response.text and "/projects" not in response.text
    sign_in(client, people["owner"])
    href = sheet_of(client.get("/projects").text)
    assert "pc-123456" in client.get(href).text


def test_every_signed_in_page_links_it_and_a_public_one_does_not(client, world):
    people, ids = world
    sign_in(client, people["admin"])
    for path in ("/", "/projects", f"/projects/{ids['finance']}", f"/workflows/{ids['Invoices']}", "/account",
                 "/settings", "/no-such-page"):
        assert sheet_of(client.get(path).text).startswith("/project-colors.css?v="), path
    client.cookies.clear()
    assert not LINK.search(client.get("/login").text)


def test_a_changed_colour_changes_the_address(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    before = sheet_of(client.get("/").text)
    with client.app.state.database.session() as db:
        projects.update(db, db.get(User, people["owner"].id), ids["finance"], name="Finance", color="#00aa55",
                        description="Money")
    after = sheet_of(client.get("/").text)
    assert after != before and "pc-00aa55" in client.get(after).text


def test_an_outdated_address_gets_the_colours_of_now_but_is_not_kept(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    response = client.get("/project-colors.css?v=0000000000000000")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.text == web_colors.stylesheet(["#a39fad", "#7db2ff"])
    assert client.get("/project-colors.css").headers["cache-control"] == "no-store"


@pytest.mark.parametrize(("value", "color"), [("ff8800", "#ff8800"), ("FF8800", "#ff8800"), ("f80", "#ff8800")])
def test_the_preview_asks_for_one_colour(client, world, value, color):
    people, _ids = world
    sign_in(client, people["mia"])
    response = client.get(f"/project-colors.css?c={value}")
    assert response.status_code == 200 and response.text == web_colors.stylesheet([color])
    assert response.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("value", ["", "zz", "#ff8800", "ff88001", "ff8800;}"])
def test_the_preview_of_what_is_no_colour_is_not_found(client, world, value):
    people, _ids = world
    sign_in(client, people["mia"])
    assert client.get("/project-colors.css", params={"c": value}).status_code == 404


def test_without_sign_in_there_are_no_colours(client, owner):
    for path in ("/project-colors.css?v=0", "/project-colors.css?c=ff8800"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"].startswith("/login?next="), path
