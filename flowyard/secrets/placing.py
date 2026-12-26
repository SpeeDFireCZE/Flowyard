# SPDX-License-Identifier: AGPL-3.0-or-later
"""The secrets a credential names in a vault (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 3), its
`refs` in the database: for each environment and field the secret there and whether it is the credential's own (typed in
its form, made by Flowyard, keyed for its project or its one workflow) or one the vault already had, which it only
references: a secret field only, and only a secret that carries the key of its project or workflow. Another credential's
own secret carries that key too, and is never referenced: an editor, who may use that credential only on its hosts, had
its value sent to a host of their own (audit of 24. 12. 2026).

The credential's own secrets of an environment carry a mark made at random for them (refs["_mark"]), so two connections
to one vault, or two instances, never take each other's (review of plan 24, I2)."""
from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy.orm import Session

from ..credentials.kinds import SECRET_FIELDS
from ..i18n_keys import N_
from ..models import CREDENTIAL_ENVIRONMENTS, Project, Workflow
from ..projects import FieldProblem
from . import keys
from .base import MARK, Client, StoreFailed

NOT_ITS_SECRET = N_("That secret does not carry the key of this project or workflow.")
ANOTHERS = N_("Flowyard made that secret for a credential. Use that credential, or choose a secret of your own in the vault.")
ONLY_SECRETS = N_("Only a secret value comes from a vault.")

Refs = dict[str, Any]


def new_mark() -> str:
    return secrets.token_hex(6)


def mark_of(refs: Refs | None, environment: str) -> str | None:
    """The mark of the credential's own secrets of the environment (None: it has none); refs written by 1.2.2 and
    before have one for both."""
    found = (refs or {}).get("_mark") or {}
    found = str((found.get(environment) if isinstance(found, dict) else found) or "")
    return found if MARK.fullmatch(found) else None


def _named(refs: Refs | None, environment: str, own: bool) -> dict[str, str]:
    return {field: str(ref.get("ref") or "") for field, ref in ((refs or {}).get(environment) or {}).items()
            if bool(ref.get("own")) is own}


def own(refs: Refs | None, environment: str) -> dict[str, str]:
    """field -> how the credential names its own secret there."""
    return _named(refs, environment, True)


def foreign(refs: Refs | None, environment: str) -> dict[str, str]:
    """field -> the secret the vault already had that the credential takes."""
    return _named(refs, environment, False)


def names(refs: Refs | None, environments: Any = CREDENTIAL_ENVIRONMENTS) -> list[str]:
    """The credential's own secrets as the audit names them."""
    return [f"{environment}:{ref}" for environment in environments for ref in own(refs, environment).values()]


def keys_for(db: Session, project_id: int, workflow_id: int | None) -> set[str]:
    """The key the credential's own secrets carry: its one workflow's, or its project's."""
    owner = db.get(Workflow, workflow_id) if workflow_id is not None else db.get(Project, project_id)
    return {keys.key_of(db, owner)}


def check(client: Client, references: dict[str, dict[str, str]], allowed: set[str], problems: list[FieldProblem]) -> None:
    """Each reference (environment -> field -> secret) a secret field's, of a secret that carries one of the keys and that
    Flowyard did not make; StoreFailed when the vault does not say."""
    for environment, chosen in references.items():
        for field, ref in chosen.items():
            wrong = None
            if field not in SECRET_FIELDS:
                wrong = ONLY_SECRETS
            else:
                try:
                    found = client.read(environment, ref)
                    wrong = ANOTHERS if found.own else None if found.keys & allowed else NOT_ITS_SECRET
                except StoreFailed as failed:
                    if not failed.denied:
                        raise
                    wrong = NOT_ITS_SECRET
            if wrong:
                problems.append(FieldProblem(f"{environment}.{field}", wrong))
