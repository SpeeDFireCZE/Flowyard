# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 69 (the owner, 8. 12.): the editor's store in sections, one for each service, its triggers inside. Each step
says its section; the editor draws them folded."""
from __future__ import annotations

import re
from pathlib import Path

from flowyard import nodes
from flowyard.nodes import sections

ROOT = Path(__file__).resolve().parents[1]
FLOWYARD_S = ("trigger", "action", "logic", "data", "custom")


def test_every_step_has_a_known_section():
    described = {one["type"]: one for one in nodes.describe()}
    keys = [key for key, _label in sections.SECTIONS]
    assert keys[:4] == ["trigger", "action", "logic", "data"] and keys[-1] == "custom"
    assert all(one["section"] in keys for one in described.values())
    assert (described["discordTrigger"]["section"], described["discordSend"]["section"]) == ("discord", "discord")
    assert (described["telegramTrigger"]["section"], described["telegramSend"]["section"]) == ("telegram", "telegram")
    assert (described["emailTrigger"]["section"], described["sendEmail"]["section"]) == ("email", "email")
    assert described["postgres"]["section"] == described["mysql"]["section"] == "databases"
    assert {described[one]["section"] for one in ("ssh", "ftp", "smb")} == {"servers"}
    assert (described["akamai"]["section"], described["ai"]["section"]) == ("akamai", "ai")
    assert described["manualTrigger"]["section"] == "trigger" and described["set"]["section"] == "data"
    order = {name: described[name]["section_order"] for name in ("ssh", "set", "manualTrigger")}
    assert order["ssh"] > order["set"] > order["manualTrigger"]
    assert described["discordTrigger"]["section_label"] == "Discord"


def test_a_custom_step_goes_to_custom_steps_whatever_its_group():  # Review Focus 4
    class Fake:
        type = "custom:x@1"
        group = "trigger"
        section = "discord"

    assert sections.section_of(Fake, custom=True) == "custom"


def test_a_section_nobody_knows_falls_back_to_the_group():
    class Odd:
        type = "odd"
        group = "logic"
        section = "nowhere"

    assert sections.section_of(Odd, custom=False) == "logic"


def _without_their_tile(keys: list[str], icons: str, css: str, tokens: str) -> list[str]:
    """The services among `keys` missing their own drawing (SECTION_ICONS), their tile's rule or a colour of either
    theme."""
    start = icons.index("const SECTION_ICONS")
    drawn = icons[start:icons.index("};", start)]
    return [key for key in keys if not re.search(rf"\b{key}:", drawn) or f".svc-{key} {{" not in css
            or tokens.count(f"--svc-{key}-fg:") != 2 or tokens.count(f"--svc-{key}-bg:") != 2]


def test_each_service_has_its_drawing_tile_and_colours():
    """Plan 72 (the code-simplifier's note): a new service's section without its own drawing, tile rule or colours
    would quietly get a neutral tile and the action's arrow."""
    icons = (ROOT / "frontend/src/canvas/stepIcons.js").read_text(encoding="utf-8")
    css = (ROOT / "frontend/src/editor.css").read_text(encoding="utf-8")
    tokens = (ROOT / "flowyard/static/css/tokens.css").read_text(encoding="utf-8")
    services = [key for key, _label in sections.SECTIONS if key not in FLOWYARD_S]
    assert services and _without_their_tile(services, icons, css, tokens) == []
    assert _without_their_tile(["zulip"], icons, css, tokens) == ["zulip"]  # the check catches one missing
