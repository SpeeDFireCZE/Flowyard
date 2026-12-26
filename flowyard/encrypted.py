# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every place where a value encrypted with the instance's key (secret_box) is kept, once: a changed key is held back
while any of them holds one, forgetting the key writes `forgotten` there (instance_settings), and the log hides the
secrets among them (applog). tests/test_instance_settings.py finds a column that is missing here."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, inspect, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from .models import Approval, Credential, JiraWebhook, OAuthToken, OidcProvider, SecretStore, Setting, WebhookToken


@dataclass(frozen=True)
class Place:
    columns: tuple[InstrumentedAttribute[Any], ...]  # of one table
    forgotten: dict[str, Any] | None  # what its rows hold once the key is forgotten; None: they go
    secret: bool = True  # False: data of a run rather than a secret, nothing for the log to hide

    @property
    def model(self) -> type:
        return self.columns[0].class_

    @property
    def rows(self) -> ColumnElement[bool]:
        if self.model is Setting:
            return Setting.is_secret.is_(True)
        return or_(*(column.is_not(None) for column in self.columns))


PLACES = (
    Place((Setting.value,), None),  # the secret ones
    # a provider stays, turned off, until an admin enters its client secret again
    Place((OidcProvider.client_secret,), {"client_secret": None, "enabled": False}),
    # a credential stays without its values (plan 21): somebody who manages it enters them again
    Place((Credential.production_values, Credential.uat_values), {"production_values": None, "uat_values": None}),
    Place((OAuthToken.access_token, OAuthToken.refresh_token), None),  # connected again with the values
    # a connection to a vault stays without how it signs in (plan 24): an admin enters it again
    Place((SecretStore.secret,), {"secret": None}),
    # a Webhook's tokens go (plan 28): its calls get 401 until its window makes new ones
    Place((WebhookToken.token_encrypted,), None),
    # Jira Cloud's signature is asked for again once the webhook is registered with the new token (plan 70)
    Place((JiraWebhook.signing_secret,), {"signing_secret": None, "signature_seen": False}),
    # what a waiting run resumes from (plan 35): it says so when it wakes (runs.workers.WAITED_IN_VAIN)
    Place((Approval.snapshot,), {"snapshot": None}, secret=False),
)


def present(db: Session) -> list[Place]:
    """The places the database has: the values are also counted before migrations, when a table or a column that a
    later one makes is not there yet and holds nothing."""
    tables = inspect(db.connection())
    return [place for place in PLACES if tables.has_table(name := place.model.__tablename__)
            and {column.key for column in place.columns} <= {column["name"] for column in tables.get_columns(name)}]


def secrets_of(db: Session, box: Any) -> list[str]:
    """Every stored secret that can be read; one that cannot (of another key, damaged) leaves the others."""
    from .credentials.kinds import SECRET_FIELDS
    from .secrets.connections import SECRET_FIELDS as SIGN_IN_FIELDS

    fields = {*SECRET_FIELDS, *SIGN_IN_FIELDS, "t"}  # t: an OAuth2 access token, kept with what it was got with
    found = []
    for place in PLACES:
        if not place.secret:
            continue
        for kept in (value for row in db.execute(select(*place.columns).where(place.rows)) for value in row if value):
            try:
                text = box.decrypt(kept)
            except Exception:  # noqa: BLE001 - see above
                continue
            try:
                values = json.loads(text)
            except ValueError:
                values = None
            found += [value for name, value in values.items() if name in fields and isinstance(value, str)] \
                if isinstance(values, dict) else [text]
    return found
