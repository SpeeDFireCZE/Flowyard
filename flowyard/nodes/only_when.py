# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only the messages that fit (plan 76; the owner, 11. 12. 2026): the triggers Email received, Telegram and Discord
take rows {field, operator, value} (IF's conditions, at most MOST) and All of them or Any of them; a message that does
not fit starts no run. No rows: every message, as before. A condition that cannot be read (a regular expression that
fails, an order of values that cannot be compared) is said in the log and does not fit."""
from __future__ import annotations

import logging
from typing import Any

from ..engine import StepFailed
from ..i18n_keys import N_
from .steps import OPERATOR_LABELS, OPERATORS, compare

log = logging.getLogger("flowyard.runs")
MOST = 10
FIELDS = {
    "emailTrigger": {"subject": N_("Subject"), "from": N_("From#a message's sender"), "to": N_("To#a mail's recipients"),
                     "text": N_("Text")},
    "telegramTrigger": {"text": N_("Text"), "from": N_("From#a message's sender"), "chat": N_("Chat")},
    "discordTrigger": {"text": N_("Text"), "author": N_("Author")},
}


def params_of(kind: str) -> list[dict[str, Any]]:
    """The trigger's Only when and its All or Any."""
    fields = FIELDS[kind]
    return [
        {"name": "only_when", "label": N_("Only when"), "kind": "rows", "max": MOST, "default": [],
         "columns": [{"name": "field", "label": N_("Field"), "kind": "choice", "choices": list(fields),
                      "choice_labels": fields},
                     {"name": "operator", "label": N_("Condition"), "kind": "choice", "choices": OPERATORS,
                      "choice_labels": OPERATOR_LABELS},
                     {"name": "value", "label": N_("Value"), "kind": "text"}],
         "hint": N_("A message that does not fit starts no run; none: every message.")},
        {"name": "only_combine", "label": N_("Fits when"), "kind": "choice", "choices": ["all", "any"],
         "choice_labels": {"all": N_("All of them hold"), "any": N_("Any of them holds")}, "default": "all"},
    ]


def fits(params: Any, values: dict[str, str]) -> bool:
    """Whether a message of these `values` (field: text) fits the trigger's Only when."""
    rows = [row for row in (params.get("only_when") if isinstance(params, dict) else None) or []
            if isinstance(row, dict)]
    if not rows:
        return True
    found = []
    for row in rows:
        try:
            found.append(compare(row.get("operator") or "equals", values.get(str(row.get("field")), ""),
                                 row.get("value")))
        except StepFailed as failed:
            log.warning("a condition of Only when cannot be read: %s", failed.message)
            found.append(False)
    return any(found) if params.get("only_combine") == "any" else all(found)


def _person(name: Any, address: Any) -> str:
    name, address = str(name or "").strip(), str(address or "").strip()
    return f"{name} <{address}>" if name and address else name or address


def mail_values(fields: dict[str, Any]) -> dict[str, str]:
    """A mail's fields as Only when reads them: the sender and the recipients as Name <address>."""
    sender = fields.get("from") if isinstance(fields.get("from"), dict) else {}
    to = [_person(one.get("name"), one.get("address")) for one in fields.get("to") or [] if isinstance(one, dict)]
    return {"subject": str(fields.get("subject") or ""), "from": _person(sender.get("name"), sender.get("address")),
            "to": ", ".join(to), "text": str(fields.get("text") or "")}


def chat_values(kind: str, item: dict[str, Any]) -> dict[str, str]:
    """A chat message as Only when reads it: Telegram's sender as Name (@username), its chat by its title."""
    if kind == "telegram":
        sender = item.get("from") or {}
        name = str(sender.get("name") or "").strip()
        username = f"@{sender['username']}" if sender.get("username") else ""
        return {"text": str(item.get("text") or ""),
                "from": f"{name} ({username})" if name and username else name or username,
                "chat": str((item.get("chat") or {}).get("title") or "")}
    return {"text": str(item.get("text") or ""), "author": str((item.get("author") or {}).get("name") or "")}
