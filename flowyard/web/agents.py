# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a browser is called, by the header it introduces itself with (plan 86: where one is signed in). Nearly every one
says it is some of the others too, so the order matters."""
from __future__ import annotations

from .. import i18n
from ..i18n_keys import N_

UNKNOWN = N_("Unknown browser")
ON = N_("{browser} on {system}")
BROWSERS = (("Edg", "Edge"), ("OPR/", "Opera"), ("Vivaldi/", "Vivaldi"), ("SamsungBrowser/", "Samsung Internet"), ("FxiOS/", "Firefox"),
            ("Firefox/", "Firefox"), ("CriOS/", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari"))
SYSTEMS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("CrOS", "ChromeOS"), ("Windows", "Windows"),
           ("Mac OS X", "macOS"), ("Linux", "Linux"))


def name_of(agent: str | None) -> str:
    """"Firefox on Linux"; the first word of what is no browser we know (curl)."""
    agent = agent or ""
    browser = next((name for mark, name in BROWSERS if mark in agent), None)
    if browser is None:
        browser = agent.split("/")[0].split(" ")[0][:40]
        if browser in ("", "Mozilla"):
            return i18n.translate(UNKNOWN)
    system = next((name for mark, name in SYSTEMS if mark in agent), None)
    return i18n.translate_with(ON, None, browser=browser, system=system) if system else browser
