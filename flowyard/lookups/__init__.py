# SPDX-License-Identifier: AGPL-3.0-or-later
"""A field's choices loaded from the service (plan 67; the owner, 8. 12.): the mailbox's folders, the AI provider's
models, Akamai's contracts, groups and properties, the Discord bot's channels, Jira's projects, issue types, priorities
and statuses. A param says `"load": {"needs": [params]}`; its step's service module registers a loader here.

Who and with what (the spec's anti-goals): an editor of the workflow who may use the credential, of a kind the step's
slot takes, with its UAT values as Run reads them; the call through the guard with the administrator's allowed hosts
(never the credential's own host as allowed), within TIMEOUT; nothing stored; a failure said in words without a
secret (the loaders mask what they say)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from .. import instance_settings, nodes, roles, workflows
from ..credentials import access, runtime
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import Credential

TIMEOUT = 10.0
NOTHING_TO_LOAD = N_("This field loads nothing from a service.")
NOT_ITS_KIND = N_("The step takes no credential of this kind.")
CHOOSE_FIRST = N_("Choose {field_label} first.")  # the label translated (i18n: *_label)

Loader = Callable[[runtime.Values, dict[str, Any], list[str], float], list[dict[str, str]]]
LOADERS: dict[tuple[str, str], Loader] = {}


def loader(step_type: str, *params: str) -> Callable[[Loader], Loader]:
    """Register a function as the loader of these params of a step."""
    def register(function: Loader) -> Loader:
        for param in params:
            LOADERS[(step_type, param)] = function
        return function
    return register


def choices(db: Session, box: Any, user: Any, workflow_id: int, step_type: str, param_name: str, credential_id: Any,
            params: dict[str, Any]) -> list[dict[str, str]]:
    """[{value, label}] of the field. NotFound for one who does not see the workflow, Forbidden for one who may not
    edit it; StepFailed in words for anything else (a credential not theirs, a service that refuses)."""
    from . import ai, akamai, discord, jira, mail  # noqa: F401 - each registers its loaders

    workflow = workflows.get_visible(db, user, workflow_id)
    roles.require_workflow(db, user, workflow, "editor")
    step = nodes.REGISTRY.get(step_type)
    param = next((one for one in step.params if one["name"] == param_name and "load" in one), None) if step else None
    if param is None or (step_type, param_name) not in LOADERS:
        raise StepFailed(NOTHING_TO_LOAD)
    # one they may use, of a kind the step takes, before its values are read (a vault asked: review of plans 64-67)
    credential = db.get(Credential, credential_id) if isinstance(credential_id, int) and 0 < credential_id < 2**63 \
        else None
    if credential is None or not access.may_use(db, user, credential):
        raise StepFailed(runtime.NOT_THERE)
    if not any(credential.type in slot["types"] for slot in step.credential_slots):
        raise StepFailed(NOT_ITS_KIND)
    values = runtime.values_for(db, box, user, "uat", credential_id, workflow.id)  # as Run reads it, or refused
    labels = {one["name"]: one["label"] for one in step.params}
    for needed in param["load"].get("needs", []):
        if not str(params.get(needed) or "").strip():
            raise StepFailed(CHOOSE_FIRST, field_label=labels.get(needed, needed))
    allowed = instance_settings.http_allowed_hosts(db)
    return LOADERS[(step_type, param_name)](values, params, allowed, TIMEOUT)
