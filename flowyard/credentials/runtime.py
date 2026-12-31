# SPDX-License-Identifier: AGPL-3.0-or-later
"""A credential in a run (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 3). A step gets the
values of the run's environment (a UAT run its UAT values, the production ones only with the explicit
exception), when the person the run acts for (runs/calls.acts_for) may use the credential; a credential
that person does not see, or that is gone, is "not there". The values a run used are masked in what it
keeps (mask)."""
from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import projects
from ..engine import StepFailed
from ..i18n_keys import N_
from ..masking import MASK, Beginning, cut, hider
from ..models import Credential, Execution, Project
from ..net import client as http
from ..net.hosts import host_allowed, host_of
from ..secret_box import SecretBox
from . import access, kinds

NOT_THERE = N_("The credential is not there.")
NO_UAT_VALUES = N_("“{name}” has no values for UAT.")
NOT_FOR_THIS_WORKFLOW = N_("“{name}” is not for this workflow.")
NO_VALUES = N_("“{name}” has no values for production.")
# A refused host says the environment and its hosts (the owner, 30. 11.: the list did not look required)
NOT_ITS_HOST = {"production": N_("The credential “{name}” may not go to {host}: its hosts for production are {hosts}."),
                "uat": N_("The credential “{name}” may not go to {host}: its hosts for UAT are {hosts}.")}
NO_HOSTS = {"production": N_("The credential “{name}” has no hosts for production: fill in where its values may go, "
                             "such as {host}."),
            "uat": N_("The credential “{name}” has no hosts for UAT: fill in where its values may go, such as {host}.")}
SHORTEST = 3  # a shorter value is no secret worth masking (masking it would garble every text)
MAX_SAID = 500  # of what a failure quotes


class Values(dict):
    """A credential's values for the run, with the hosts they may go to and the kind of credential."""

    def __init__(self, values: dict[str, str], hosts: list[str], kind: str, name: str, environment: str = "uat") -> None:
        super().__init__(values)
        self.hosts, self.kind, self.name = hosts, kind, name
        self.environment = environment  # whose values and hosts these are

    def check_host(self, address: Any) -> None:
        """StepFailed unless the values may go to the host of the address."""
        host = host_of(address)
        if not self.hosts:
            raise StepFailed(NO_HOSTS[self.environment], name=self.name, host=host or "api.example.com")
        if not host_allowed(host, self.hosts):
            raise StepFailed(NOT_ITS_HOST[self.environment], name=self.name, host=host or str(address or "-"),
                             hosts=", ".join(self.hosts))


def of_run(db: Session, box: SecretBox, run: Execution, credential_id: Any) -> Callable[[], Values]:
    """reader() for a step of a run."""
    from ..runs.calls import acts_for  # calls reads the runs; this module is read by the steps' runtime

    return reader(db, box, acts_for(db, run), run.environment, credential_id, run.workflow_id, for_run=True)


def reader(db: Session, box: SecretBox, person: Any, environment: str, credential_id: Any, workflow_id: int | None, *,
           for_run: bool = False, **more: Any) -> Callable[[], Values]:
    """What reads the values of a credential that `person` uses in `environment` (a run's, or the step Email received's
    looks as its version's author; plan 23); StepFailed, here or when it is called, as said above. Here everything the
    database knows is read; what it gives asks the vault, which may take its time, so the session ends first (audit of
    24. 12. 2026: a dozen that waited held every connection). `more`: secrets.values.reader's `patience`."""
    credential = projects.by_id(db, Credential, credential_id)
    if credential is None or person is None \
            or db.scalar(select(Project.deleted_at).where(Project.id == credential.project_id)) is not None \
            or not (access.run_may_use if for_run else access.may_use)(db, person, credential):
        raise StepFailed(NOT_THERE)  # for_run: a version's author, also turned off or a Standing (plan 82)
    if credential.workflow_id is not None and credential.workflow_id != workflow_id:  # one workflow's (plan 24)
        raise StepFailed(NOT_FOR_THIS_WORKFLOW, name=credential.name)
    environment = "production" if environment == "production" else "uat"
    from ..secrets import values as kept  # in Flowyard or in a vault (plan 24)

    if environment == "uat" and not kept.is_set(credential, "uat"):
        if not credential.uat_uses_production:
            raise StepFailed(NO_UAT_VALUES, name=credential.name)
        environment = "production"  # the exception of M22, chosen by one who manages it (audited)
    hosts = access.parse_hosts(credential.production_hosts if environment == "production" else credential.uat_hosts)
    kind, name, read = credential.type, credential.name, kept.reader(db, box, credential, environment, workflow_id, **more)

    def values() -> Values:
        found = read()
        if not any(found.values()):  # none at all (the instance's key forgotten) fails in words (review of plan 21)
            raise StepFailed(NO_UAT_VALUES if environment == "uat" else NO_VALUES, name=name)
        return Values(found, _hosts(kind, found, hosts), kind, name, environment)

    return values


def _hosts(kind: str, values: dict[str, str], listed: list[str]) -> list[str]:
    """Where the values may go: the credential's list, or for a kind of one service, that service's own host."""
    if kind in kinds.FIXED_HOSTS:
        return list(kinds.FIXED_HOSTS[kind])
    if kind in kinds.SERVICE_KINDS:  # one of its values, where they go (plan 22), as written: a list takes no IPv6 or "_"
        return [values["host"]] if values.get("host") else []
    if kind == "akamai":  # *.akamaiapis.net (plan 37)
        return [str(values.get("host") or "").strip().lower()]
    address = {"ntfy": values.get("server") or kinds.NTFY_SERVER, "ai_gateway": values.get("base_url"),
               **{jira: values.get(field) for jira, field in kinds.JIRA_ADDRESS.items()}}
    return [host_of(address[kind])] if kind in address else listed


def secrets_of(values: Values) -> list[str]:
    """The values to mask (masking.py finds each in the forms it travels in; review of plan 21), also in Basic auth's base64,
    and without the white space around them, as a header carries one."""
    plain = [value for name, value in values.items() if name in kinds.SECRET_FIELDS and len(value) >= SHORTEST]
    if values.kind == "basic" and values.get("password"):
        plain.append(base64.b64encode(f"{values.get('user', '')}:{values['password']}".encode()).decode())
    if values.kind == "jira_cloud" and values.get("api_token"):  # Basic auth of the e-mail and the token (plan 70)
        plain.append(base64.b64encode(f"{values.get('email', '')}:{values['api_token']}".encode()).decode())
    if values.kind == "discord":  # the end of a webhook's address is its key, also when only it is repeated
        plain.append(str(values.get("webhook_url") or "").split("?")[0].rstrip("/").rsplit("/", 1)[-1])
    return list(dict.fromkeys(one for value in plain for one in (value, value.strip()) if len(one) >= SHORTEST))


def _masker(secrets: list[str], numbers: bool = False) -> Callable[[Any], Any]:
    """What mask() does, for many values."""
    hide = hider(secrets)

    def masked(one: Any) -> Any:
        if isinstance(one, Beginning):
            return one.hidden(hide)
        if isinstance(one, str):
            return hide(one)
        if isinstance(one, (list, tuple)):  # a tuple too (a header's (name, value), plan 60): as JSON, a list
            return [masked(inner) for inner in one]
        if isinstance(one, dict):
            return {hide(key) if isinstance(key, str) else key: masked(inner) for key, inner in one.items()}
        if numbers and isinstance(one, (int, float)) and not isinstance(one, bool) and str(one) in secrets:
            return MASK
        return one

    return masked if secrets else lambda one: one


def mask(value: Any, secrets: list[str], *, numbers: bool = False) -> Any:
    """`value` (JSON) with every secret in its texts replaced by •••• (masking.py); `numbers`: also a number that is one (a
    service answered a PIN as a number; audit of 24. 12.), for data only: a size or a status is no secret."""
    return _masker(secrets, numbers)(value)


def request_failed(failed: http.RequestFailed, secrets: list[str]) -> StepFailed:
    """What a call that failed says, without its secrets: hidden before anything is cut, a part of one is not found."""
    said = {name: cut(one, MAX_SAID) if isinstance(one, str) else one for name, one in mask(failed.values, secrets).items()}
    return StepFailed(http.MESSAGES[failed.kind], **said)


def mask_items(items: list[Any], secrets: list[str]) -> list[Any]:
    """The items of a run as they are kept: no secret in their data nor in their files' names."""
    data, rest = _masker(secrets, numbers=True), _masker(secrets)
    return [{key: (data if key == "json" else rest)(one[key]) for key in one} for one in items] if secrets else items
