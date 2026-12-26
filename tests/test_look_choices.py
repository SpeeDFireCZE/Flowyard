# SPDX-License-Identifier: AGPL-3.0-or-later
"""Calmer colours and an account's own motion and background (the owner, 7. 12.: "three colours that collide"; "a user
cannot turn the animations off or on"). The page's lights are two neighbouring hues, blue and violet, never the colour
of an action (teal) nor one near the colour of an error (magenta); lively on the sign-in and the overview, calm on the
pages one works in, or as the account chose. Motion as the system asks, or on, or off, as the account chose: the sheet
of motion and the sheet that stills everything are linked with the media that fits the choice."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import select

from flowyard import preferences
from flowyard.models import AuditEvent, User
from tests._world import build, sign_in
from tests.test_contrast import LIGHT, read_tokens, read_variables
from tests.test_settings_users import post

ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / "flowyard" / "static" / "css"
TOKENS = CSS / "tokens.css"
SYSTEM_MOTION = "(prefers-reduced-motion: no-preference)"
SYSTEM_STILL = "(prefers-reduced-motion: reduce)"


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def _hue(hex_colour: str) -> float:
    r, g, b = (int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5))
    high, low = max(r, g, b), min(r, g, b)
    if high == low:
        return 0.0
    if high == r:
        hue = (g - b) / (high - low) % 6
    elif high == g:
        hue = (b - r) / (high - low) + 2
    else:
        hue = (r - g) / (high - low) + 4
    return hue * 60


def _apart(a: float, b: float) -> float:
    return min(abs(a - b), 360 - abs(a - b))


# --- the colours -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("theme", ["dark", "light"])
def test_the_lights_are_two_neighbouring_hues_apart_from_action_and_error(theme):
    variables, tokens = read_variables(TOKENS)[theme], read_tokens(TOKENS)[theme]
    for backdrop in ("aurora", "aurora-calm"):
        lights = {name for name, _percent in LIGHT.findall(variables[backdrop])}
        assert lights == {"aurora-1", "aurora-2"}, (theme, backdrop, lights)
    hues = [_hue(tokens[name]) for name in ("aurora-1", "aurora-2")]
    assert _apart(*hues) <= 60  # neighbours on the wheel: blue and violet
    for hue in hues:
        assert _apart(hue, _hue(tokens["danger"])) >= 60
        if theme == "dark":  # the light theme's primary is ink, no hue to collide with
            assert _apart(hue, _hue(tokens["primary"])) >= 60
    assert "aurora-3" not in tokens and "aurora-4" not in tokens


def test_the_dark_lights_are_calmer_and_the_calm_backdrop_calmer_still():
    variables = read_variables(TOKENS)["dark"]
    lively = {name: float(percent) for name, percent in LIGHT.findall(variables["aurora"])}
    calm = {name: float(percent) for name, percent in LIGHT.findall(variables["aurora-calm"])}
    assert max(lively.values()) <= 50 and min(lively.values()) >= 30  # was 70 % violet: still there, not loud
    assert all(calm[name] <= lively[name] / 2 for name in lively)


def test_the_calm_backdrop_is_drawn_by_the_page_s_mark():
    glass = (CSS / "glass.css").read_text(encoding="utf-8")
    assert re.search(r'html\[data-backdrop="calm"\] body \{[^}]*background-image: var\(--aurora-calm\)', glass)


# --- the background of a page ----------------------------------------------------------------------------------------

def _backdrop(html: str) -> str:
    return re.search(r'<html[^>]* data-backdrop="(\w+)"', html).group(1)


def test_lively_where_one_arrives_calm_where_one_works(client, world):
    assert _backdrop(client.get("/login").text) == "lively"
    people, _ids = world
    sign_in(client, people["mia"])
    assert _backdrop(client.get("/").text) == "lively"
    assert _backdrop(client.get("/account").text) == "calm"
    assert _backdrop(client.get("/insights").text) == "calm"


def test_an_account_chooses_its_background_everywhere(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    assert post(client, "/account/backdrop", {"backdrop": "calm"}, page="/account").headers["location"] == \
        "/account?saved=backdrop"
    assert _backdrop(client.get("/").text) == "calm"
    post(client, "/account/backdrop", {"backdrop": "lively"}, page="/account")
    assert _backdrop(client.get("/insights").text) == "lively"
    post(client, "/account/backdrop", {"backdrop": "default"}, page="/account")
    assert _backdrop(client.get("/insights").text) == "calm"
    assert post(client, "/account/backdrop", {"backdrop": "loud"}, page="/account").status_code == 422


# --- motion ----------------------------------------------------------------------------------------------------------

def _sheets(html: str) -> dict[str, str | None]:
    """motion.css and still.css as the page links them: their media, None for all, absent when not linked."""
    found = {}
    for tag in re.findall(r"<link [^>]*>", re.sub(r"<noscript>.*?</noscript>", "", html, flags=re.DOTALL)):
        name = re.search(r"/static/css/(motion|still)\.css", tag)
        if name:
            media = re.search(r' media="([^"]*)"', tag)
            found[name.group(1)] = media.group(1) if media else None
    return found


def test_motion_as_the_system_asks_unless_the_account_chose(client, world):
    assert _sheets(client.get("/login").text) == {"motion": SYSTEM_MOTION, "still": SYSTEM_STILL}
    people, _ids = world
    sign_in(client, people["mia"])
    assert _sheets(client.get("/").text) == {"motion": SYSTEM_MOTION, "still": SYSTEM_STILL}
    assert post(client, "/account/motion", {"motion": "off"}, page="/account").headers["location"] == \
        "/account?saved=motion"
    page = client.get("/").text
    assert _sheets(page) == {"still": None} and 'data-motion="off"' in page
    post(client, "/account/motion", {"motion": "on"}, page="/account")
    page = client.get("/insights").text
    assert _sheets(page) == {"motion": None} and 'data-motion="on"' in page
    post(client, "/account/motion", {"motion": "default"}, page="/account")
    assert _sheets(client.get("/").text) == {"motion": SYSTEM_MOTION, "still": SYSTEM_STILL}
    assert post(client, "/account/motion", {"motion": "fast"}, page="/account").status_code == 422


def test_the_editor_follows_the_same_choices():
    editor = (ROOT / "flowyard" / "templates" / "editor.html").read_text(encoding="utf-8")
    base = (ROOT / "flowyard" / "templates" / "base.html").read_text(encoding="utf-8")
    for page in (editor, base):
        assert "look_sheets(" in page and "look_attributes(" in page


def test_the_still_sheet_stops_every_movement_and_app_css_no_longer_does():
    still = (CSS / "still.css").read_text(encoding="utf-8")
    assert "transition-duration: 0s !important" in still and "animation-duration: 0.01ms !important" in still
    assert "@media" not in still  # its media is the link's
    assert "prefers-reduced-motion" not in (CSS / "app.css").read_text(encoding="utf-8")
    motion = (CSS / "motion.css").read_text(encoding="utf-8")
    assert "@media" not in motion


def test_the_choices_are_kept_and_recorded(client, world):
    people, _ids = world
    database = client.app.state.database
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        assert preferences.own(db, mia)["motion"] is None and preferences.own(db, mia)["backdrop"] is None
        preferences.choose(db, mia, "motion", "off", ip="10.0.0.2")
        preferences.choose(db, mia, "backdrop", "calm", ip="10.0.0.2")
        preferences.choose(db, mia, "backdrop", "calm", ip="10.0.0.2")  # the same again: nothing written
        db.commit()
        assert preferences.own(db, mia)["motion"] == "off" and preferences.own(db, mia)["backdrop"] == "calm"
        # target_id is a text column: compared as text (PostgreSQL has no text = integer)
        kinds = db.scalars(select(AuditEvent.action).where(AuditEvent.target_id == str(mia.id))).all()
        assert kinds.count("user.motion_changed") == 1 and kinds.count("user.backdrop_changed") == 1
        with pytest.raises(ValueError):
            preferences.choose(db, mia, "motion", "fast", ip=None)
