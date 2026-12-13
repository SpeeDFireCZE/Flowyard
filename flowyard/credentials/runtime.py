# SPDX-License-Identifier: AGPL-3.0-or-later
"""A credential in a run (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 3). A step gets the
values of the run's environment (a UAT run its UAT values, the production ones only with the explicit
exception), when the person the run acts for (runs/calls.acts_for) may use the credential; a credential
that person does not see, or that is gone, is "not there". The values a run used are masked in what it
keeps (mask)."""
from __future__ import annotations

import base64
import json
from urllib.parse import quote, quote_plus, urlsplit
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import Credential, Execution, Project
from ..secret_box import SecretBox
from . import access

NOT_THERE = N_("The credential is not there.")
NO_UAT_VALUES = N_("“{name}” has no values for UAT.")
NOT_FOR_THIS_WORKFLOW = N_("“{name}” is not for this workflow.")
NO_VALUES = N_("“{name}” has no values for production.")
WRONG_KIND = N_("“{name}” is no credential of a kind this step takes.")
MASK = "••••"
SERVICE_KINDS = frozenset({"smtp", "ftp", "ssh", "smb", "postgres", "mysql", "imap"})
JIRA_ADDRESS = {"jira_cloud": "site", "jira_dc": "address"}  # the value that says where Jira is (plan 70)
SECRET_FIELDS = ("token", "password", "value", "secret", "private_key",  # never the name of a header or a user
                 "webhook_url", "api_key",  # a Discord webhook's address holds its secret (the owner, 3. 12.)
                 "client_secret", "access_token", "client_token",  # Akamai's EdgeGrid (plan 37)
                 "api_token")  # Jira Cloud's (plan 70)
# The hosts a chat's values go to: the service's own, never a list of the credential (the owner, 3. 12.)
FIXED_HOSTS = {"telegram": ["api.telegram.org"], "discord": ["discord.com", "discordapp.com"],
               "discord_bot": ["discord.com", "discordapp.com"],  # plan 36
               # the step AI (plan 32): a provider's key goes to the provider only
               "anthropic": ["api.anthropic.com"], "openai": ["api.openai.com"],
               "gemini": ["generativelanguage.googleapis.com"]}
NTFY_SERVER = "https://ntfy.sh"  # an ntfy credential without a server (plan 30)
SHORTEST = 3  # a shorter value is no secret worth masking (masking it would garble every text)


class Values(dict):
    """A credential's values for the run, with the hosts they may go to and the kind of credential."""

    def __init__(self, values: dict[str, str], hosts: list[str], kind: str, name: str, environment: str = "uat") -> None:
        super().__init__(values)
        self.hosts, self.kind, self.name = hosts, kind, name
        self.environment = environment  # whose values and hosts these are: a refused host says so (30. 11.)


def resolve(db: Session, box: SecretBox, run: Execution, credential_id: Any) -> Values:
    from ..runs.calls import acts_for  # calls reads the runs; this module is read by the steps' runtime

    return values_for(db, box, acts_for(db, run), run.environment, credential_id, run.workflow_id, for_run=True)


def values_for(db: Session, box: SecretBox, person: Any, environment: str, credential_id: Any,
               workflow_id: int | None, *, for_run: bool = False) -> Values:
    """The values of a credential that `person` uses in `environment` (a run's, or the step Email received's
    looks as its version's author; plan 23); StepFailed as resolve says."""
    credential = db.get(Credential, credential_id) if isinstance(credential_id, int) and 0 < credential_id < 2**63 else None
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
    hosts = credential.production_hosts if environment == "production" else credential.uat_hosts
    found = kept.values(db, box, credential, environment, workflow_id)
    if credential.type in FIXED_HOSTS:
        listed = list(FIXED_HOSTS[credential.type])
    elif credential.type == "ntfy":  # its server's host (plan 30)
        listed = [urlsplit((found.get("server") or NTFY_SERVER).rstrip("/")).hostname or ""]
    elif credential.type == "akamai":  # its own host, *.akamaiapis.net (plan 37)
        listed = [str(found.get("host") or "").strip().lower()]
    elif credential.type == "ai_gateway":  # its address's host (plan 32)
        listed = [urlsplit(found.get("base_url") or "").hostname or ""]
    elif credential.type in JIRA_ADDRESS:  # the site's or the address's host (plan 70)
        listed = [urlsplit(found.get(JIRA_ADDRESS[credential.type]) or "").hostname or ""]
    elif credential.type in SERVICE_KINDS:  # a service's host is one of its values, where they go (plan 22), as
        listed = [found["host"]] if found.get("host") else []  # written: a list of hosts takes no IPv6 or "_"
    else:
        listed = access.parse_hosts(hosts)
    values = Values(found, listed, credential.type, credential.name, environment)
    check_values(values, environment)
    return values


def check_values(values: Values, environment: str) -> None:
    """Values a step can use: none at all (the instance's key forgotten) fails in words (review of plan 21)."""
    if not any(values.values()):
        raise StepFailed(NO_UAT_VALUES if environment == "uat" else NO_VALUES, name=values.name)


def secrets_of(values: Values) -> list[str]:
    """The values to mask, and the forms they travel in (review of plan 21): escaped in JSON, encoded in an
    address, Basic auth's base64."""
    found: list[str] = []
    plain = [value for name, value in values.items() if name in SECRET_FIELDS and len(value) >= SHORTEST]
    if values.kind == "basic" and values.get("password"):
        plain.append(base64.b64encode(f"{values.get('user', '')}:{values['password']}".encode()).decode())
    if values.kind == "jira_cloud" and values.get("api_token"):  # Basic auth of the e-mail and the token (plan 70)
        plain.append(base64.b64encode(f"{values.get('email', '')}:{values['api_token']}".encode()).decode())
    for value in plain:
        for form in (value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], quote(value, safe=""),
                     quote_plus(value)):
            if len(form) >= SHORTEST and form not in found:
                found.append(form)
    return found


def mask(value: Any, secrets: list[str]) -> Any:
    """`value` (JSON) with every secret in its texts replaced by ••••."""
    if not secrets:
        return value
    if isinstance(value, str):
        for secret in sorted(secrets, key=len, reverse=True):  # the longest first: "abc" never leaves "def"
            if secret in value:
                value = value.replace(secret, MASK)
        return value
    if isinstance(value, (list, tuple)):  # a tuple too (a header's (name, value), plan 60): as JSON, a list
        return [mask(one, secrets) for one in value]
    if isinstance(value, dict):
        return {mask(key, secrets) if isinstance(key, str) else key: mask(one, secrets) for key, one in value.items()}
    return value
