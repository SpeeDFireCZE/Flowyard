# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Settings → API and My account say about what a key reads: the read areas, how a key's
selection of projects and workflows is told in a list (design of the key selection, K8), and the
ids a form ticked. Its own module, so that both pages import it without importing each other."""
from __future__ import annotations

from .. import i18n
from ..i18n_keys import N_
from .overview import number

NOTHING_LEFT = N_("nothing left of its selection")
# The short names of the read areas in the lists of keys; SCOPE_CHOICES are the cards of the dialogs.
SCOPE_NAMES = {"workflows:read": N_("workflows#area"), "executions:read": N_("runs#area"),
               "insights:read": N_("insights#area"), "projects:read": N_("projects#area"),
               "users:read": N_("users and groups#area"), "credentials:read": N_("credentials#area")}
SCOPE_CHOICES = (("workflows:read", N_("Workflows"), N_("The workflows of the team projects, what their steps do, and their tags.")),
                 ("executions:read", N_("Runs"), N_("The runs of the workflows, with the data and files that went through them.")),
                 ("insights:read", N_("Insights"), N_("The numbers of insights of the workflows of the team projects.")),
                 ("projects:read", N_("Projects"), N_("The team projects.")),
                 ("users:read", N_("Users and groups"), N_("Their names, for choosing members.")),
                 ("credentials:read", N_("Credentials"), N_("The names of the team projects' credentials, their kinds and hosts, never their values.")))


def selection_text(counts: tuple[int, int] | None) -> str:
    """" · 2 projects, 3 workflows" for a key limited to a selection (K8); "" for one that is not."""
    if counts is None:
        return ""
    parts = [i18n.translate_plural("{count} project", counts[0], None, count=counts[0])] if counts[0] else []
    parts += [i18n.translate_plural("{count} workflow", counts[1], None, count=counts[1])] if counts[1] else []
    return " · " + (", ".join(parts) if parts else i18n.translate(NOTHING_LEFT))


def chosen_ids(values: list[str]) -> list[int | str]:
    """The ids a form ticked: numbers where they are numbers (anything else stays, for the domain
    to refuse at its field)."""
    return [number(value) if number(value) is not None else value for value in values]


def chosen_rights(mode: str, scopes: list[str], projects: list[str], workflows: list[str],
                  everything: list[str] | None) -> tuple[list[str] | None, list[int | str], list[int | str]]:
    """The scopes and the selection a form chose (K1): `everything` with that card, whatever is ticked under the other."""
    if mode == "all":
        return everything, [], []
    return scopes, chosen_ids(projects), chosen_ids(workflows)
