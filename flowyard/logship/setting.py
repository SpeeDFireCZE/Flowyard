# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log → Send the log on: what an admin chose for each of the three logs. A setting of its own each, its secret
kept encrypted; what the chosen target does not use is not kept."""
from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete

from .. import audit, instance_settings, mail
from ..i18n_keys import N_
from ..models import LogFeed
from ..net.hosts import is_web_address
from ..notifications import channels
from ..projects import FieldProblem, Invalid
from ..secret_box import SecretBoxError
from ..whole_numbers import whole

LOGS = {"app": "log.shipping", "api": "log.shipping.api", "audit": "log.shipping.audit"}  # each log and its setting
INDEXES = {"app": "flowyard", "api": "flowyard-api", "audit": "flowyard-audit"}
MACHINES = ("bulk", "json")  # they take each line as data, all the time; the others a message for people now and then
KINDS = {"bulk": N_("OpenSearch or Elasticsearch"), "json": N_("Webhook or Logstash (JSON)"), "email": N_("Email"),
         "telegram": "Telegram", "discord": "Discord", "ntfy": "ntfy"}
AUTHS = {"none": N_("None#signing in"), "basic": N_("User and password"), "apikey": N_("API key"),
         "bearer": N_("Token (Bearer)")}
EVERY = {15: N_("every 15 minutes"), 60: N_("every hour"), 1440: N_("once a day")}
LEVELS = ("INFO", "WARNING", "ERROR")
INDEX = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")

BAD_URL = N_("Enter an address that starts with https:// or http://.")
BAD_INDEX = N_("An index has small letters, digits, dots, - and _, at most 100 characters.")
NO_USER = N_("Enter the user.")
NO_SECRET = N_("Enter it: nothing is kept yet.")
NOT_SET = N_("{service} is not set in Settings → Notifications yet.")
IN_ITS_FIELDS = N_("Enter the user and the password in their own fields, not in the address.")


@dataclasses.dataclass(frozen=True)
class Shipping:
    on: bool = False
    kind: str = "bulk"
    level: str = "INFO"  # of the application log
    # for machines
    url: str = ""
    index: str = "flowyard"
    auth: str = "none"
    user: str = ""
    # for people
    addresses: str = ""  # of an e-mail; the other three go where Settings → Notifications sends
    every: int = 60  # minutes between two messages


def secret_key(name: str) -> str:
    return f"{LOGS[name]}.secret"


def kept_secret(db: Any, box: Any, name: str) -> str | None:
    """The secret of a log's target; None without one, or when this encryption key cannot read it: it is asked for again."""
    try:
        return instance_settings.get_secret(db, secret_key(name), box)
    except SecretBoxError:
        return None


def load(db: Any, name: str) -> Shipping:
    return instance_settings.stored(db, LOGS[name], Shipping(index=INDEXES[name]))


def _used(name: str, values: dict[str, str]) -> dict[str, Any]:
    """The fields of Shipping that the chosen target uses, as the form has them, and no other."""
    kind = values.get("kind") if values.get("kind") in KINDS else "bulk"
    used: dict[str, Any] = {"on": values.get("on") == "1", "kind": kind}
    if name == "app":
        used["level"] = values.get("level") if values.get("level") in LEVELS else "INFO"
    if kind in MACHINES:
        used["url"] = values.get("url", "").strip()
        if kind == "bulk":
            used["index"] = values.get("index", "").strip() or INDEXES[name]
        used["auth"] = values.get("auth") if values.get("auth") in AUTHS else "none"
        if used["auth"] == "basic":
            used["user"] = values.get("user", "").strip()[:200]
    else:
        if kind == "email":
            used["addresses"] = ", ".join(channels.addresses(values.get("addresses", "")) or [])
        minutes = whole(values.get("every"), 1, max(EVERY))
        used["every"] = minutes if minutes in EVERY else Shipping.every
    return used


def _problems(db: Any, box: Any, name: str, chosen: Shipping, values: dict[str, str], needed: bool) -> Iterator[FieldProblem]:
    """What does not hold; what is missing is a problem only when it is `needed`."""
    if chosen.kind in MACHINES:
        if (chosen.url or needed) and not (len(chosen.url) <= 500 and is_web_address(chosen.url)):
            yield FieldProblem("url", BAD_URL)
        elif "@" in urlsplit(chosen.url).netloc:  # it stands on the page and in the database as it is
            yield FieldProblem("url", IN_ITS_FIELDS)
        if not INDEX.fullmatch(chosen.index):
            yield FieldProblem("index", BAD_INDEX)
        if chosen.auth == "basic" and not chosen.user:
            yield FieldProblem("user", NO_USER)
        if chosen.auth != "none" and not values.get("secret"):  # nothing typed: the kept one is used
            before = load(db, name)
            if not kept_secret(db, box, name):
                yield FieldProblem("secret", NO_SECRET)
            elif (chosen.url, chosen.auth) != (before.url, before.auth):
                # the kept one is for the address and the way it was entered for (security audit of 12. 12.)
                yield FieldProblem("secret", instance_settings.SECRET_AGAIN)
    elif chosen.kind == "email":
        if not chosen.addresses and (needed or values.get("addresses", "").strip()):
            yield FieldProblem("addresses", channels.BAD_ADDRESSES)
        if needed and mail.config(db) is None:
            yield FieldProblem("kind", channels.NO_MAIL_SERVER)
    elif needed and not channels.is_set(db, chosen.kind):
        yield FieldProblem("kind", NOT_SET, {"service": KINDS[chosen.kind]})


def save(db: Any, box: Any, name: str, values: dict[str, str], *, actor: Any, ip: str | None, check: bool = False) -> Shipping:
    """What is kept now; Invalid with each field's problem. An empty secret keeps the one kept. What one switched off lacks is
    no problem, unless it is to `check`. The same again writes and records nothing."""
    used, before = _used(name, values), load(db, name)
    chosen = dataclasses.replace(Shipping(index=INDEXES[name]), **used)
    if problems := list(_problems(db, box, name, chosen, values, chosen.on or check)):
        raise Invalid(problems)
    secret = values.get("secret") if chosen.auth != "none" else None
    if chosen == before and not secret:
        return chosen
    instance_settings.set(db, LOGS[name], json.dumps(dataclasses.asdict(chosen)))
    if secret:
        instance_settings.set_secret(db, secret_key(name), secret, box)
    elif chosen.auth == "none":  # the kept one could never be used again: SECRET_AGAIN asks for it
        instance_settings.remove(db, secret_key(name))
    if chosen.on and not before.on:  # it is sent on from now
        db.execute(delete(LogFeed).where(LogFeed.name == name).execution_options(synchronize_session=False))
    if "url" in used:
        used["url"] = _without_its_path(chosen.url)
    audit.record(db, "log.shipping_changed", actor=actor, ip=ip,  # never the secret
                 details={"log": name, **used, **({"new_sign_in_value": True} if secret else {})})
    return chosen


def _without_its_path(url: str) -> str:
    """The address as the audit has it: the path or the query of a webhook may be its secret."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{'/…' if parts.path.strip('/') or parts.query else ''}" if url else ""
