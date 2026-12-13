# SPDX-License-Identifier: AGPL-3.0-or-later
"""The minors of the review of plan 50 (the look Aurora), fixed in plan 52."""
from __future__ import annotations

from pathlib import Path

import flowyard
from flowyard.web import overview
from flowyard.web.settings.updates import waiting_page
from tests.test_glass import CSS, SUPPORTS, blocks, rules
from tests.test_contrast import read_tokens, TOKENS

STATIC = Path(flowyard.__file__).resolve().parent / "static"


def test_the_outage_page_s_original_stays_see_through():
    """The English original under a translated outage page is a dashed, see-through card, not a pane of glass."""
    [inside] = [body for prelude, body in blocks((CSS / "glass.css").read_text(encoding="utf-8")) if prelude == SUPPORTS]
    found = rules(inside)[".card.outage-source"]
    assert found["background"] == "transparent" and found["backdrop-filter"] == found["-webkit-backdrop-filter"] == "none"


def test_the_size_s_cookie_is_secure_where_the_others_are(client, owner, monkeypatch):
    import dataclasses

    from tests._world import sign_in
    sign_in(client, owner[0])
    monkeypatch.setattr(client.app.state, "settings", dataclasses.replace(client.app.state.settings, cookie_secure=True))
    # with secure cookies the session's cookie is the host's only (web/base.py cookie_name)
    client.cookies.set("__Host-flowyard_session", client.cookies.get("flowyard_session"))
    answer = client.get("/?per=25")
    [cookie] = [value for name, value in answer.headers.multi_items() if name == "set-cookie"
                and value.startswith(overview.SIZE_COOKIE)]
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie


def test_the_mark_and_the_restart_page_wear_the_aurora():
    tokens = read_tokens(TOKENS)["dark"]
    svg = (STATIC / "favicon.svg").read_text(encoding="utf-8")
    assert f'fill="{tokens["bg"]}"' in svg and f'stroke="{tokens["primary"]}"' in svg
    page = waiting_page("Restarting", "A moment", "/").body.decode()
    assert "#18171B" not in page and "#ECEAF0" not in page
    assert tokens["bg"] in page and tokens["text"] in page


def test_a_menu_lifts_its_card_where_the_browser_has_no_has():
    """Firefox ESR 115 blurs but has no :has(): app.js marks the row or card of an open menu, the sheet lifts it."""
    plain = rules("".join(f"{prelude}{{{body}}}" for prelude, body in
                          blocks((CSS / "glass.css").read_text(encoding="utf-8")) if not prelude.startswith("@")))
    lifted = plain[".card.has-open-menu, .workflow-row.has-open-menu"]
    assert lifted["position"] == "relative" and int(lifted["z-index"]) > 1
    script = (STATIC / "js" / "app.js").read_text(encoding="utf-8")
    assert "liftFor(button, true)" in script and "liftFor(button, false)" in script  # on opening, on closing
