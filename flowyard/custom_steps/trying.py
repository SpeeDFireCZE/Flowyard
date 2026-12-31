# SPDX-License-Identifier: AGPL-3.0-or-later
"""Try a draft (plan 60, Task 3): one operation of a step being made runs once, now, on the server, as it would in a
run (custom_steps.runtime: the step's hosts on every hop, the instance's allowed internal hosts, the time limit, the
Code step's sandbox for scripts), with a credential the person may use (its UAT values; a workflow's own credential
never). No run is made and no file is kept; the answer is what each block sent and got (the credential's secrets
masked) and the items that would go out, or the error. The type is built from the draft and registered nowhere."""
from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from .. import audit, i18n, instance_settings
from ..credentials import oauth2
from ..credentials import runtime as credentials_runtime
from ..engine import StepFailed
from ..engine.items import to_data
from ..engine.walk import UNEXPECTED, RunContext, unexpected
from ..i18n_keys import N_
from ..models import User
from ..nodes.base import WRONG_KIND, StepContext
from ..projects import FieldProblem, Invalid
from ..secret_box import SecretBox
from . import format as step_format
from . import registry, runtime

TRY_SECONDS = 60  # at most, and never more than a run may take
NOT_AN_ITEM = N_("The item is a JSON object.")


def _values(db: Session, database: Any, box: SecretBox, actor: User, data: dict[str, Any], credential_id: int) -> Any:
    """The credential's UAT values for `actor`, or Invalid with the reason (another kind, a workflow's own, one not
    to be used). The session is let go before a vault or a provider is asked."""
    try:
        read = credentials_runtime.reader(db, box, actor, "uat", credential_id, None)
        db.commit()
        values = read()
        if values.kind != (data.get("credential") or {}).get("kind"):
            raise Invalid([FieldProblem("credential_id", WRONG_KIND, {"name": values.name})])
        if values.kind == "oauth2":  # its access token, as a run reads it (workers.credential)
            values["access_token"] = oauth2.access_token(database, box, credential_id, values)
    except StepFailed as refused:  # a failed renewal too (review of plan 60, M4: said, not a 500)
        raise Invalid([FieldProblem("credential_id", refused.message, refused.values)]) from None
    return values


def _context(db: Session, credential: Any, trace: list[Any], secrets: list[str]) -> RunContext:
    seconds = min(TRY_SECONDS, instance_settings.run_max_minutes(db) * 60)
    return RunContext(
        execution_id=0, workflow_id=0, workflow_name="", environment="uat", started_at=datetime.now(UTC),
        deadline=time.monotonic() + seconds, max_minutes=max(1, seconds // 60), cancelled=lambda: False,
        store_bytes=instance_settings.run_data_store_bytes(db), allowed_hosts=instance_settings.http_allowed_hosts(db),
        save_file=None, open_file=None, credential=credential,  # no block keeps a file (runtime._file, protocols)
        shared={"trace": trace, "trace_secrets": secrets})  # each value masked whole before it is cut


def _said(message: str, values: dict[str, Any], secrets: list[str]) -> str:
    """An error as a sentence. Its values are masked before they go into it: one that was cut still knows the whole of itself, the sentence does not."""
    return i18n.translate_with(message, None, **credentials_runtime.mask(values, secrets))


def _items(found: Any) -> list[Any]:
    if isinstance(found, list):
        return [one.get("json") if isinstance(one, dict) and "json" in one else one for one in found]
    return [found]


def try_operation(db: Session, database: Any, box: SecretBox, actor: User, data: Any, operation: str,
                  params: dict[str, Any], item: Any, credential_id: int | None) -> dict[str, Any]:
    """{"blocks": [what each block sent and got], "items": [...], "error": a sentence or None}; Invalid for a draft
    that is no step yet, an operation it does not have, an item that is no object or a credential refused."""
    checked = step_format.check(data)
    if operation not in {one["name"] for one in checked["operations"]}:
        raise Invalid([FieldProblem("operation", runtime.NO_OPERATION, {"name": str(operation)[:80]})])
    if not isinstance(item, dict):
        raise Invalid([FieldProblem("item", NOT_AN_ITEM)])
    step = registry.node_type(checked)
    values = _values(db, database, box, actor, checked, credential_id) if credential_id is not None else None
    secrets = credentials_runtime.secrets_of(values) if values is not None else []
    node = {"id": "try", "name": checked["name"], "type": step.type, "type_version": 1, "position": [0, 0],
            "params": {**{param["name"]: param.get("default") for param in step.params}, **(params or {}),
                       "operation": operation},
            "credentials": {"auth": credential_id} if credential_id is not None else {}, "settings": {}}
    trace: list[Any] = []
    ctx = StepContext(node=node, step=step, items=[{"json": item}], run=_context(db, lambda _id: values, trace, secrets),
                      steps={})
    db.commit()  # the operation may take a minute: nothing of the database is held
    error = None
    found: Any = []
    try:
        found = runtime.run_item(step, ctx, 0)
    except StepFailed as failed:
        error = _said(failed.message, failed.values, secrets)
    except Exception as broken:  # noqa: BLE001 - as in a run (walk.attempt): the page said "server error" of it
        error = _said(UNEXPECTED, {"detail": unexpected(broken)}, secrets)
    finally:
        ctx.close()
    for entry in trace:
        if entry["error"]:
            entry["error"] = _said(entry["error"]["message"], entry["error"]["values"], secrets)
    audit.record(db, "custom_step.tried", actor=actor, target_type="custom_step", target_id=None,
                 details={"id": checked["id"], "version": checked["version"], "operation": operation})
    return credentials_runtime.mask(to_data({"blocks": trace, "items": [] if error else _items(found), "error": error}),
                                    secrets)
