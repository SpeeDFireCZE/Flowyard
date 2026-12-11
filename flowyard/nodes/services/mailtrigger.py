# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step Email received (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23, Task 3): a workflow
starts for each mail that arrives in the folder of its mailbox (runs/mailboxes.py looks, as the scheduler
does); a run by hand gives a sample mail."""
from __future__ import annotations

from typing import Any

from ...i18n_keys import N_
from .. import only_when
from ..base import NodeType

AFTER = ["read", "leave", "move"]


class EmailTrigger(NodeType):
    type = "emailTrigger"
    section = "email"
    label = N_("Email received")
    description = N_("Starts the workflow for each email that arrives in a mailbox.")
    group = "trigger"
    inputs = ()
    credential_slots = [{"name": "mailbox", "label": N_("Mailbox"), "types": ["imap"]}]
    params = [
        {"name": "folder", "label": N_("Folder"), "kind": "text", "default": "INBOX", "required": True,
         "load": {}},  # the mailbox's folders, loaded (plan 67)
        {"name": "every", "label": N_("Look every (minutes)"), "kind": "number", "default": 5,
         "hint": N_("1 to 1440 minutes. Only mail that arrives after its first look at the mailbox runs.")},
        {"name": "after", "label": N_("Then the email"), "kind": "choice", "choices": AFTER,
         "choice_labels": {"read": N_("Is marked as read"), "leave": N_("Is left as it is"),
                           "move": N_("Is moved to a folder")}, "default": "read"},
        {"name": "move_to", "label": N_("Move to"), "kind": "text", "default": "", "hint": N_("A folder, e.g. Done."),
         "load": {},
         "shown_when": {"after": ["move"]}},
        {"name": "attachments", "label": N_("Attachments as files"), "kind": "switch", "default": True},
        *only_when.params_of("emailTrigger"),  # plan 76: a mail that does not fit is left as it is
        # Run in UAT too: at the step, saved with the version (plan 28b; the owner, 30. 11.)
        {"name": "uat_too", "label": N_("Run in UAT too"), "kind": "switch", "default": False,
         "hint": N_("Production runs it always while it is on; UAT only with this.")},
    ]

    @classmethod
    def sample_items(cls, node: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"json": {"from": {"name": "", "address": ""}, "to": [], "cc": [], "reply_to": [], "subject": "",
                          "date": "", "message_id": "", "text": "", "html": "", "attachments": []}}]


STEPS: tuple[type[NodeType], ...] = (EmailTrigger,)
