# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sections of the editor's store (plan 69; the owner, 8. 12.): the four groups of the built-in steps, then one
section for each service (its triggers inside), then the custom steps. A step says its section (NodeType.section);
one that says none, or one nobody knows, stays in its group's."""
from __future__ import annotations

from typing import Any

from ..i18n_keys import N_

SECTIONS: tuple[tuple[str, str], ...] = (
    ("trigger", N_("Triggers")), ("action", N_("Actions")), ("logic", N_("Logic")), ("data", N_("Data")),
    ("jira", N_("Jira")), ("akamai", N_("Akamai")), ("discord", N_("Discord")), ("telegram", N_("Telegram")),
    ("email", N_("Email#a section of the store")), ("ai", N_("AI")), ("databases", N_("Databases")),
    ("servers", N_("Servers")),
    ("custom", N_("Custom steps")),
)
ORDER = {key: number for number, (key, _label) in enumerate(SECTIONS)}
LABELS = dict(SECTIONS)


def section_of(step: Any, *, custom: bool) -> str:
    """The section a step is listed in."""
    if custom:
        return "custom"
    section = getattr(step, "section", None)
    return section if section in ORDER else step.group
