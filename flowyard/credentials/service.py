# SPDX-License-Identifier: AGPL-3.0-or-later
"""Credentials: list, read without values, create, change, delete, share (spec
2026-11-29-flowyard-credentials-design.md; plan 21, Task 2). Rights in access.py; values only through
store.py. Nothing here returns a value: view() says which values are set, by name."""
from __future__ import annotations

import ipaddress
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, projects, roles
from ..config import load_settings
from ..i18n_keys import N_
from ..models import (CREDENTIAL_ROLES, CREDENTIAL_TYPES, Credential, CredentialMember, Group, Project, SecretStore, User,
                      Workflow, WorkflowVersion, utcnow)
from ..models.credentials import MAX_CREDENTIAL_NAME, MAX_CREDENTIAL_NAME_KEY
from ..net.hosts import ascii_host
from ..projects import FieldProblem, Invalid, NotFound
from ..secret_box import SecretBox
from ..text_keys import fold
from ..secrets import placing
from ..secrets import values as kept_values
from ..secrets.base import StoreFailed
from . import access, places, service_values, store

# The values of each type, in the order its form asks for them.
FIELDS = {"header": ("name", "value"), "bearer": ("token",), "basic": ("user", "password"), "query": ("name", "value"),
          "secret": ("secret",),
          # services (plan 22): the host is one of their values, where they go
          "smtp": ("host", "port", "security", "user", "password", "from"),
          "ftp": ("host", "port", "security", "user", "password"),
          "ssh": ("host", "port", "user", "password", "private_key", "host_key"),
          "smb": ("host", "port", "share", "domain", "user", "password"),
          "postgres": ("host", "port", "database", "user", "password", "ssl"),
          "mysql": ("host", "port", "database", "user", "password", "ssl"),
          "imap": ("host", "port", "security", "user", "password"),  # the email trigger (plan 23)
          # chats (the owner, 3. 12.): a bot's token; a channel's webhook address (itself a secret)
          "telegram": ("token",), "discord": ("webhook_url",), "discord_bot": ("token",),  # reads a channel (plan 36)
          # Akamai's API client (plan 37), as its .edgerc gives it: the values go only to its host
          "akamai": ("host", "client_token", "client_secret", "access_token"),
          "jira_cloud": ("site", "email", "api_token"), "jira_dc": ("address", "token"),  # Jira's (plan 70)
          # ntfy (plan 30): its server (empty: https://ntfy.sh), the topic, a token for a server that wants one
          "ntfy": ("server", "topic", "token"),
          # the step AI (plan 32): a provider's API key; a gateway's address (LiteLLM, Bifrost) and its key, if any
          "anthropic": ("api_key",), "openai": ("api_key",), "gemini": ("api_key",),
          "ai_gateway": ("base_url", "api_key"),
          # a generic OAuth2 client (plan 45): its token goes to the hosts listed, as a bearer token's
          "oauth2": ("grant", "authorization_url", "token_url", "client_id", "client_secret", "scope")}
SENT = frozenset({"header", "bearer", "basic", "query", "oauth2"})  # sent to hosts: they need the hosts to be shared
SERVICES = frozenset({"smtp", "ftp", "ssh", "smb", "postgres", "mysql", "imap"})
# Values a kind may leave empty (a port: the service's own), and the choices of some fields with their default.
# (FTP without a user signs in as anonymous)
OPTIONAL = {"smtp": {"port", "user", "password"}, "ftp": {"port", "user", "password"},
            "ssh": {"port", "password", "private_key", "host_key"},
            "smb": {"port", "domain"}, "postgres": {"port", "password"}, "mysql": {"port", "password"}, "imap": {"port"},
            "ntfy": {"server", "token"}, "ai_gateway": {"api_key"},
            "oauth2": {"authorization_url", "scope"}}  # no authorization address for client credentials
CHOICES = {("smtp", "security"): ("starttls", "tls", "none"), ("ftp", "security"): ("none", "tls"),
           ("imap", "security"): ("tls", "starttls", "none"),
           # TLS in each database's own words: when the server offers it, always unchecked, always checked, never
           ("postgres", "ssl"): ("prefer", "require", "verify-full", "disable"),
           ("mysql", "ssl"): ("preferred", "required", "verify_identity", "disabled"),
           ("oauth2", "grant"): ("authorization_code", "client_credentials")}
UNTRIMMED = ("password", "private_key", "secret", "token", "value", "api_token")  # as typed; an API key has no spaces


class _Clear:
    """A value to remove on edit (review of plan 22): left empty, a field keeps its value."""

    def __repr__(self) -> str:
        return "CLEAR"


CLEAR = _Clear()
_LABEL = re.compile(r"(?!-)[a-z0-9_-]{1,63}(?<!-)\Z")
MAX_VALUE = 10_000

NAME_MISSING = N_("A name has 1 to 100 characters.")
NAME_TAKEN = N_("Another credential of the project has this name.")
UNKNOWN_TYPE = N_("This kind of credential is unknown.")
REQUIRED = N_("Fill this in.")
VALUE_TOO_LONG = N_("A value has at most 10 000 characters.")
BAD_CHOICE = N_("This value does not fit here.")
BAD_PORT = N_("A port is a number from 1 to 65535.")
SSH_NEEDS_A_SECRET = N_("A password or a private key.")
BAD_HOST = N_("A host is a name such as db.example.com or an address such as 10.0.0.5.")
CHOOSE_WORKFLOW = N_("Choose its workflow, or tick For the whole project.")
NO_SUCH_STORE = N_("Choose Flowyard or a connection.")
OTHER_WORKFLOW = N_("This credential belongs to another workflow.")
KEEP = object()  # update(store_id=KEEP): where its values are kept stays
NOT_ITS_WORKFLOW = N_("Choose a workflow of its project that you may edit.")
BAD_HOSTS = N_("One host a line: a name such as api.example.com or *.example.com.")
# The kinds sent to a list of hosts (a service's host is a value): without one their values go nowhere (30. 11.)
HOST_KINDS = ("header", "bearer", "basic", "query", "oauth2")
HOSTS_REQUIRED = N_("Fill in the hosts it may go to: without them its values go nowhere.")
SHARE_NEEDS_HOSTS = N_("Sharing needs the hosts its values may go to.")
UNKNOWN_ROLE = N_("This role is unknown.")
MAY_NOT_MANAGE = N_("You may not change this credential. Ask its project's owner.")
MAY_NOT_CREATE = N_("An editor of the project makes its credentials.")
NAME_TEXTS = (NAME_MISSING, NAME_MISSING, NAME_MISSING)


def list_visible(db: Session, viewer: Any) -> list[Credential]:
    return list(db.scalars(select(Credential).where(access.visible_condition(viewer))
                           .order_by(Credential.name_key, Credential.id)))


def get_visible(db: Session, viewer: Any, credential_id: Any) -> Credential:
    found = db.get(Credential, credential_id) if isinstance(credential_id, int) and projects.known_id(credential_id) else None
    if found is None or not access.may_read(db, viewer, found) \
            or db.scalar(select(Project.deleted_at).where(Project.id == found.project_id)) is not None:
        raise NotFound()
    return found


def project_label(db: Session, viewer: Any, project_id: int) -> str:
    """The name of a credential's project for one who sees it; "" for one it is only shared with (the name
    of a team project is its members'; review of plan 21)."""
    try:
        return projects.label(projects.get_visible(db, viewer, project_id), viewer)
    except NotFound:
        return ""


def view(db: Session, box: SecretBox, viewer: Any, credential: Credential) -> dict[str, Any]:
    """What a reader sees: never a value. Which values are set, by name, for one who may use or manage it."""
    usable = access.may_use(db, viewer, credential)
    manages = access.may_manage(db, viewer, credential)
    maker = db.get(User, credential.created_by) if credential.created_by is not None else None
    return {"id": credential.id, "name": credential.name, "type": credential.type, "project": credential.project_id,
            "production_hosts": access.parse_hosts(credential.production_hosts),
            "uat_hosts": access.parse_hosts(credential.uat_hosts),
            "uat_uses_production": credential.uat_uses_production,
            "set": {environment: kept_values.names(box, credential, environment)
                    for environment in ("production", "uat")} if usable or manages else None,
            "store": store_name(db, credential), "workflow": credential.workflow_id,
            "may_use": usable, "may_manage": manages, "created_by": maker.name if maker is not None else None}


def store_name(db: Session, credential: Credential) -> str | None:
    """Where its values are kept: a connection's name, None for Flowyard."""
    found = db.get(SecretStore, credential.store_id) if credential.store_id is not None else None
    return found.name if found is not None else None


def box_of(db: Session) -> SecretBox:
    """The instance's box of secrets, for what deletes without a request (the trash): from the settings."""
    return SecretBox([load_settings().encryption_key])


def _hosts(field: str, text: str | None, problems: list[FieldProblem]) -> str:
    try:
        return "\n".join(access.parse_hosts(text or ""))
    except ValueError:
        problems.append(FieldProblem(field, BAD_HOSTS))
        return ""


def _hosts_needed(kind: str, hosts: str, uat_hosts: str, uat_has_values: bool, problems: list[FieldProblem]) -> None:
    """A kind sent to hosts needs them for production, and for UAT when it has values of its own."""
    if kind not in HOST_KINDS:
        return
    if not hosts:
        problems.append(FieldProblem("production_hosts", HOSTS_REQUIRED))
    if uat_has_values and not uat_hosts:
        problems.append(FieldProblem("uat_hosts", HOSTS_REQUIRED))


def _hosts_of_update(credential: Credential, production_hosts: str | None, uat_hosts: str | None, uat_has: bool,
                     problems: list[FieldProblem]) -> tuple[str, str]:
    """The hosts after an update (None: kept), and whether they are needed (_hosts_needed)."""
    hosts = _hosts("production_hosts", production_hosts, problems) if production_hosts is not None \
        else credential.production_hosts
    uat_list = _hosts("uat_hosts", uat_hosts, problems) if uat_hosts is not None else credential.uat_hosts
    if not any(problem.field in ("production_hosts", "uat_hosts") for problem in problems):
        _hosts_needed(credential.type, hosts, uat_list, uat_has, problems)
    return hosts, uat_list


def service_host(text: str) -> str | None:
    """A service's host as it is kept (review of plan 22): an IP address (IPv6 without brackets) or a name (in
    ASCII, lower case; an underscore as Windows names have); None when it is neither (a port, a path, a scheme)."""
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        pass
    name = ascii_host(text)
    if name is None or len(name) > 253 or not all(_LABEL.match(label) for label in name.split(".")):
        return None
    return name


def _values(field: str, kind: str, given: dict[str, Any] | None, before: dict[str, str] | None,
            problems: list[FieldProblem], *, required: bool) -> dict[str, str] | None:
    """The values of one environment: a field left empty keeps its value before, CLEAR removes it; None for none
    at all."""
    if given is None:
        return before
    found: dict[str, str] = {}
    # begun: whole (a choice alone, which a list always sends, is no beginning)
    required = required or any(isinstance(value, str) and value for name, value in given.items()
                               if (kind, name) not in CHOICES)
    for name in FIELDS.get(kind, ()):
        value = given.get(name)
        cleared = value is CLEAR
        # a chat's token or webhook address is a value of the service's, copied with a stray space or line at times
        # (review of 3. 12., 11)
        trimmed = name not in UNTRIMMED or (kind, name) in service_values.CHECKED
        value = value if isinstance(value, str) else ""
        value = value.strip() if trimmed else value
        if len(value) > MAX_VALUE:
            problems.append(FieldProblem(f"{field}.{name}", VALUE_TOO_LONG))
        choices = CHOICES.get((kind, name))
        if choices:
            value = value.lower()
        if value and name == "host" and kind in SERVICES:
            host = service_host(value)
            if host is None:
                problems.append(FieldProblem(f"{field}.{name}", BAD_HOST))
            value = host or value
        kept = value or ("" if cleared else (before or {}).get(name, "")) or (choices[0] if choices and required else "")
        if not kept and required and name not in OPTIONAL.get(kind, ()):
            problems.append(FieldProblem(f"{field}.{name}", REQUIRED))
        if kept and choices and kept not in choices:
            problems.append(FieldProblem(f"{field}.{name}", BAD_CHOICE))
        if kept and name == "port" and not (kept.isdigit() and 1 <= int(kept) <= 65535):
            problems.append(FieldProblem(f"{field}.{name}", BAD_PORT))
        if kept and value and not service_values.fits(kind, name, kept):
            problems.append(FieldProblem(f"{field}.{name}", service_values.CHECKED[(kind, name)]))
        found[name] = kept
    if kind == "ssh" and required and not (found.get("password") or found.get("private_key")):
        problems.append(FieldProblem(f"{field}.password", SSH_NEEDS_A_SECRET))
    return found if any(found.values()) or required else before


def _name(db: Session, project_id: int, name: str, except_id: int | None, problems: list[FieldProblem]) -> str:
    name = (name or "").strip()
    found = projects.name_problems(name, max_length=MAX_CREDENTIAL_NAME, max_key_length=MAX_CREDENTIAL_NAME_KEY,
                                   texts=NAME_TEXTS)
    if not found and db.scalar(select(Credential.id).where(Credential.project_id == project_id,
                                                           Credential.name_key == fold(name),
                                                           Credential.id != (except_id or 0))) is not None:
        found = [FieldProblem("name", NAME_TAKEN)]
    problems += found
    return name


def _workflow(db: Session, actor: User, project_id: int, for_whole_project: bool, workflow_id: Any,
              problems: list[FieldProblem]) -> int | None:
    """The one workflow of a credential (plan 24, the checkbox For the whole project not ticked): of its
    project, one the person may edit; None for the whole project."""
    if for_whole_project:
        return None
    if workflow_id in (None, ""):
        problems.append(FieldProblem("workflow", CHOOSE_WORKFLOW))
        return None
    workflow = db.get(Workflow, workflow_id) if isinstance(workflow_id, int) and 0 < workflow_id < 2**63 else None
    try:
        allowed = workflow is not None and workflow.project_id == project_id and workflow.deleted_at is None
        if allowed:
            roles.require_workflow(db, actor, workflow, "editor")
    except (NotFound, roles.Forbidden):
        allowed = False
    if not allowed:
        problems.append(FieldProblem("workflow", NOT_ITS_WORKFLOW))
        return None
    return workflow.id


def create(db: Session, actor: User, box: SecretBox, *, project_id: int, name: str, type: str,
           production: dict[str, Any], uat: dict[str, Any] | None = None, production_hosts: str = "",
           uat_hosts: str = "", uat_uses_production: bool = False, for_whole_project: bool = True,
           workflow_id: Any = None, store_id: int | None = None, references: dict[str, dict[str, str]] | None = None,
           ip: str | None = None) -> Credential:
    """A credential; its values kept in Flowyard (`store_id` None) or in a connection to a vault, where a secret
    field may instead reference an existing secret (`references`: environment -> field -> ref; plan 24)."""
    project = projects.get_visible(db, actor, project_id)
    if not roles.at_least(roles.effective_role(db, actor, project), "editor"):
        raise roles.Forbidden(MAY_NOT_CREATE)
    problems: list[FieldProblem] = []
    name = _name(db, project.id, name, None, problems)
    workflow = _workflow(db, actor, project.id, for_whole_project, workflow_id, problems)
    if type not in CREDENTIAL_TYPES:
        problems.append(FieldProblem("type", UNKNOWN_TYPE))
    connection = _store(db, places.placed(db, actor, store_id), problems)
    references = {environment: chosen for environment, chosen in (references or {}).items() if chosen}
    values = _values("production", type, placing.with_marks(production, references.get("production")), None, problems,
                     required=True)
    uat_given = placing.with_marks(uat, references.get("uat")) if (uat or references.get("uat")) else None
    uat_values = _values("uat", type, uat_given, None, problems, required=False) if uat_given else None
    hosts, uat_list = _hosts("production_hosts", production_hosts, problems), _hosts("uat_hosts", uat_hosts, problems)
    _hosts_needed(type, hosts, uat_list, bool(uat_given), problems)
    if references and connection is None:
        problems.append(FieldProblem("store", placing.NO_STORE))
    elif references and not problems:
        placing.check_references(db, box, connection, project.id, workflow, references, problems, actor)
    if problems:
        raise Invalid(problems)
    now = utcnow()
    credential = Credential(project_id=project.id, name=name, name_key=fold(name), type=type, production_hosts=hosts,
                            uat_hosts=uat_list, uat_uses_production=bool(uat_uses_production), created_by=actor.id,
                            created_at=now, updated_at=now, workflow_id=workflow)
    db.add(credential)
    db.flush()  # its id names its own secrets in a vault
    written = _keep(db, box, credential, connection, {"production": values, "uat": uat_values}, references, {}, workflow)
    # its maker manages it (review of plan 21, I3: an editor could not rotate the token they made)
    db.add(CredentialMember(credential_id=credential.id, user_id=actor.id, role="owner", added_by=actor.id,
                            added_at=now))
    db.flush()
    audit.record(db, "credential.created", actor=actor, target_type="credential", target_id=credential.id,
                 details={"name": name, "type": type, "project": project.id, "maker_owns_it": True,
                          "workflow": workflow}, ip=ip)
    if written:
        audit.record(db, "credential.values_in_vault", actor=actor, target_type="credential", target_id=credential.id,
                     details={"store": connection.name, "names": written}, ip=ip)
    if credential.uat_uses_production:  # the explicit exception of M22, audited as when it is ticked later
        audit.record(db, "credential.uat_uses_production", actor=actor, target_type="credential",
                     target_id=credential.id, details={"on": True}, ip=ip)
    return credential


def _managed(db: Session, actor: User, credential_id: Any) -> Credential:
    credential = get_visible(db, actor, credential_id)
    if not access.may_manage(db, actor, credential):
        raise roles.Forbidden(MAY_NOT_MANAGE)
    return credential


def _store(db: Session, store_id: Any, problems: list[FieldProblem]) -> SecretStore | None:
    if store_id is None:
        return None
    found = db.get(SecretStore, store_id) if isinstance(store_id, int) and 0 < store_id < 2**63 else None
    if found is None:
        problems.append(FieldProblem("store", NO_SUCH_STORE))
    return found


def _keep(db: Session, box: SecretBox, credential: Credential, connection: SecretStore | None,
          values: dict[str, dict[str, Any] | None], references: dict[str, dict[str, str]],
          foreign: dict[str, dict[str, str]], workflow: int | None) -> list[str]:
    """The values of each environment kept where the credential keeps them now (None: none); a vault that fails
    undoes what it wrote and says so (Invalid). The refs of the own secrets written (for the audit)."""
    if connection is None:
        for environment, found in values.items():
            if found:
                store.put(db, box, credential, environment, found)
            else:
                store.delete(credential, environment)
        credential.store_id, credential.refs = None, None
        return []
    same_place = credential.store_id == connection.id
    mark = (placing.mark_of(credential) if same_place else None) or placing.new_mark()
    carried = placing.keys_for(db, credential.project_id, workflow)
    refs: dict[str, Any] = {}
    try:
        for environment, found in values.items():
            refs[environment] = placing.write(box, credential, connection, environment, found, references.get(environment)
                                              or {}, foreign.get(environment) or {}, carried, mark) if found else {}
            if not found:
                placing.remove_own(box, connection, mark, [environment])
    except StoreFailed as failed:
        try:
            if not same_place:  # a new place: nothing of it is left there
                placing.remove_own(box, connection, mark, ["production", "uat"])
        except StoreFailed:
            pass
        raise Invalid([FieldProblem("store", failed.message, failed.values)]) from None
    for environment in ("production", "uat"):
        store.delete(credential, environment)  # nothing of it stays in Flowyard
    credential.store_id = connection.id
    credential.refs = {"_mark": mark, **{key: value for key, value in refs.items() if value}}
    kept_values.forget(connection.id)  # a run reads what was just written, not a minute old memory
    return [f"{environment}:{ref['ref']}" for environment, found in refs.items() for ref in found.values() if ref.get("own")]


def _typed(given: dict[str, Any] | None) -> bool:
    """A form that changes a value: one typed, or one to remove."""
    return any(value is CLEAR or (isinstance(value, str) and value) for value in (given or {}).values())


def update(db: Session, actor: User, box: SecretBox, credential_id: Any, *, name: str | None = None,
           production: dict[str, Any] | None = None, uat: dict[str, Any] | None = None, clear_uat: bool = False,
           production_hosts: str | None = None, uat_hosts: str | None = None, uat_uses_production: bool | None = None,
           for_whole_project: bool | None = None, workflow_id: Any = None, store_id: Any = KEEP,
           references: dict[str, dict[str, str]] | None = None, ip: str | None = None,
           by_admin: bool = False) -> Credential:
    """Change a credential; a value left empty stays as it was (nobody reads it back to send it again);
    `for_whole_project` None: its project or workflow as it was; `store_id` another place: its values move
    there (Flowyard's own; a referenced secret is chosen again), and what Flowyard made in the old place goes.
    A vault that does not answer stops only a change of values: a name, hosts or scope change go on. When the
    old place cannot be cleaned, `credential.left_in_vault` names it (the page says so)."""
    credential, store_id = places.target(db, actor, credential_id, store_id, by_admin)
    problems: list[FieldProblem] = []
    workflow = credential.workflow_id if for_whole_project is None else \
        _workflow(db, actor, credential.project_id, for_whole_project, workflow_id, problems)
    new_name = _name(db, credential.project_id, name, credential.id, problems) if name is not None else credential.name
    old = db.get(SecretStore, credential.store_id) if credential.store_id is not None else None
    connection = old if store_id is KEEP else _store(db, store_id, problems)
    moving = (connection.id if connection else None) != credential.store_id
    references = {environment: chosen for environment, chosen in (references or {}).items() if chosen}
    touched = moving or clear_uat or bool(references) or _typed(production) or _typed(uat)
    foreign = {} if moving else {environment: {field: str(ref.get("ref") or "")
                                               for field, ref in ((credential.refs or {}).get(environment) or {}).items()
                                               if not ref.get("own")} for environment in ("production", "uat")}
    values = uat_values = before_values = None
    if touched:  # the values change: Flowyard's own are read where they are (a vault must answer)
        try:
            kept = {environment: placing.current(box, credential, old, environment)[0]
                    for environment in ("production", "uat")}
        except StoreFailed as failed:
            if not moving:
                raise Invalid([FieldProblem("store", failed.message, failed.values)]) from None
            kept = {"production": {}, "uat": {}}  # out of a vault that does not answer: its values typed anew
        before_values = {environment: {**kept[environment], **{field: placing.MARK for field in
                                                                 foreign.get(environment, {})}}
                         for environment in ("production", "uat")}
        values = _values("production", credential.type, placing.with_marks(production, references.get("production")),
                         before_values["production"], problems, required=True)
        uat_values = None if clear_uat else _values(
            "uat", credential.type, placing.with_marks(uat, references.get("uat")) if (uat is not None or
                                                                                      references.get("uat")) else None,
            before_values["uat"] or None, problems, required=False)
    hosts, uat_list = _hosts_of_update(credential, production_hosts, uat_hosts,
                                       (not clear_uat and bool(uat_values)) if touched
                                       else kept_values.is_set(credential, "uat"), problems)
    if references and connection is None:
        problems.append(FieldProblem("store", placing.NO_STORE))
    elif connection is not None and not problems:
        # what is referenced, chosen now or kept, must carry the key the credential needs now (review of plan 24, I7)
        checking = {environment: {**({} if references.get(environment) else
                                     (foreign.get(environment, {}) if workflow != credential.workflow_id else {})),
                                  **references.get(environment, {})} for environment in ("production", "uat")}
        if any(checking.values()):
            placing.check_references(db, box, connection, credential.project_id, workflow, checking, problems,
                                     actor if any(references.values()) else None)
    if problems:
        raise Invalid(problems)
    changed = [key for key, before, after in (
        ("name", credential.name, new_name), ("production_hosts", credential.production_hosts, hosts),
        ("uat_hosts", credential.uat_hosts, uat_list), ("workflow", credential.workflow_id, workflow),
        ("store", credential.store_id, connection.id if connection else None)) if before != after]
    if touched:
        changed += [environment for environment, after in (("production", values), ("uat", uat_values or None))
                    if (before_values[environment] or None) != after]
    old_mark = placing.mark_of(credential)
    credential.name, credential.name_key = new_name, fold(new_name)
    credential.production_hosts, credential.uat_hosts = hosts, uat_list
    workflow_changed = workflow != credential.workflow_id
    credential.workflow_id = workflow
    written: list[str] = []
    if touched and ("production" in changed or "uat" in changed or moving):
        written = _keep(db, box, credential, connection, {"production": values, "uat": uat_values}, references,
                        foreign, workflow)
    elif workflow_changed and connection is not None:
        try:  # only its scope: its own secrets carry the new key
            placing.rekey(box, connection, old_mark, placing.keys_for(db, credential.project_id, workflow))
        except StoreFailed as failed:
            raise Invalid([FieldProblem("store", failed.message, failed.values)]) from None
    if written:
        audit.record(db, "credential.values_in_vault", actor=actor, target_type="credential", target_id=credential.id,
                     details={"store": connection.name, "names": written}, ip=ip)
    if moving and old is not None:
        try:
            gone = placing.remove_own(box, old, old_mark, ["production", "uat"])
            audit.record(db, "credential.vault_secrets_deleted", actor=actor, target_type="credential",
                         target_id=credential.id, details={"store": old.name, "names": gone}, ip=ip)
        except StoreFailed as failed:  # the new place holds it: what the old one keeps is said, not lost silently
            credential.left_in_vault = old.name
            audit.record(db, "credential.left_in_vault", actor=actor, target_type="credential", target_id=credential.id,
                         details={"store": old.name, "why": failed.message}, ip=ip)
    if uat_uses_production is not None and bool(uat_uses_production) != credential.uat_uses_production:
        credential.uat_uses_production = bool(uat_uses_production)
        # the explicit exception of M22: a UAT run then takes the production values
        audit.record(db, "credential.uat_uses_production", actor=actor, target_type="credential",
                     target_id=credential.id, details={"on": credential.uat_uses_production}, ip=ip)
    credential.updated_at = utcnow()
    db.flush()
    audit.record(db, "credential.updated", actor=actor, target_type="credential", target_id=credential.id,
                 details={"changed": sorted(changed)}, ip=ip)
    return credential


def delete(db: Session, actor: User, credential_id: Any, *, box: SecretBox | None = None,
           even_if_vault_fails: bool = False, ip: str | None = None) -> None:
    """Delete it, and the secrets Flowyard made for it in a vault (one it only references stays); the versions
    that name it keep the id (never given again), and their steps fail at run. A vault that fails: it stays,
    unless `even_if_vault_fails` (its secrets there are said in the audit)."""
    from .cleanup import forget, vacate

    credential = _managed(db, actor, credential_id)
    vacate(db, actor, box or box_of(db), credential, ip, strict=not even_if_vault_fails)
    forget(db, actor, credential, ip)


def named_by(db: Session, credential_id: int) -> int:
    """How many workflows name the credential in a version that runs or is edited: the newest, the UAT and
    the production one (what the page says before Delete; review of plan 21, I2)."""
    newest = select(WorkflowVersion.workflow_id, func.max(WorkflowVersion.number).label("number")) \
        .group_by(WorkflowVersion.workflow_id).subquery()
    live = set(db.scalars(select(WorkflowVersion.id).join(
        newest, (newest.c.workflow_id == WorkflowVersion.workflow_id) & (newest.c.number == WorkflowVersion.number))))
    for uat, production in db.execute(select(Workflow.uat_version_id, Workflow.production_version_id)
                                      .where(Workflow.deleted_at.is_(None))):
        live |= {one for one in (uat, production) if one is not None}
    naming = set()
    for workflow_id, content in db.execute(select(WorkflowVersion.workflow_id, WorkflowVersion.definition)
                                           .where(WorkflowVersion.id.in_(sorted(live)))):
        if any(credential_id in (node.get("credentials") or {}).values() for node in (content or {}).get("nodes", [])):
            naming.add(workflow_id)
    return len(naming)


def members(db: Session, viewer: Any, credential_id: Any) -> list[CredentialMember]:
    credential = get_visible(db, viewer, credential_id)
    rows = db.scalars(select(CredentialMember).where(CredentialMember.credential_id == credential.id)
                      .order_by(CredentialMember.id))
    # without its maker's own grant once that counts no more (audit of 5. 12., access I2)
    return [row for row in rows if not access.lapsed(db, credential, row.user_id, row.added_by)]


def share(db: Session, actor: User, credential_id: Any, *, user_id: int | None = None, group_id: int | None = None,
          role: str, ip: str | None = None) -> CredentialMember:
    """Share it with a user or a group (exactly one): user (use it without seeing it) or owner (manage it)."""
    credential = _managed(db, actor, credential_id)
    problems: list[FieldProblem] = []
    if role not in CREDENTIAL_ROLES:
        problems.append(FieldProblem("role", UNKNOWN_ROLE))
    if credential.type in SENT and not access.parse_hosts(credential.production_hosts):
        problems.append(FieldProblem(None, SHARE_NEEDS_HOSTS))
    if user_id is not None:
        target = db.get(User, user_id)
    else:
        target = db.get(Group, group_id) if group_id is not None else None
    if target is None or (user_id is None) == (group_id is None):
        raise NotFound()
    if problems:
        raise Invalid(problems)
    row = db.scalar(select(CredentialMember).where(CredentialMember.credential_id == credential.id,
                                                   CredentialMember.user_id == user_id if user_id is not None
                                                   else CredentialMember.group_id == group_id))
    if row is None:
        row = CredentialMember(credential_id=credential.id, user_id=user_id, group_id=group_id, role=role,
                               added_by=actor.id, added_at=utcnow())
        db.add(row)
    elif user_id is not None and user_id != actor.id:
        row.added_by = actor.id  # given by somebody else now: no longer only its maker's own (access.lapsed)
    row.role = role
    db.flush()
    audit.record(db, "credential.shared", actor=actor, target_type="credential", target_id=credential.id,
                 details={"user": user_id, "group": group_id, "role": role,
                          "to_themselves": user_id == actor.id}, ip=ip)
    return row


def unshare(db: Session, actor: User, credential_id: Any, member_id: Any, *, ip: str | None = None) -> None:
    credential = _managed(db, actor, credential_id)
    row = db.get(CredentialMember, member_id) if isinstance(member_id, int) else None
    if row is None or row.credential_id != credential.id:
        raise NotFound()
    audit.record(db, "credential.unshared", actor=actor, target_type="credential", target_id=credential.id,
                 details={"user": row.user_id, "group": row.group_id}, ip=ip)
    db.delete(row)
    db.flush()


MAY_NOT_USE = N_("You may not use this credential.")
NOT_FOR_YOU = N_("Runs of this version act for you, and you may not use this credential: this step will fail.")


def _named(definition: Any) -> dict[tuple[str, str], Any]:
    return {(node.get("id"), slot): chosen for node in (definition or {}).get("nodes", [])
            for slot, chosen in (node.get("credentials") or {}).items() if chosen is not None}


def saved_problems(db: Session, actor: User, definition: Any, before: Any,
                   workflow_id: int | None = None) -> tuple[list[Any], list[Any]]:
    """A save's problems with credentials (review of plan 21, C1, I4): a credential a step names anew must
    be one the saver may use (an id of somebody else's, put in by a co-editor, would act for whoever runs
    it); one kept that the saver may not use is a warning (the version's runs act for its author)."""
    from ..definitions import Problem

    errors, warnings = [], []
    kept = _named(before)
    for (node_id, slot), chosen in _named(definition).items():
        credential = db.get(Credential, chosen) if isinstance(chosen, int) and projects.known_id(chosen) else None
        was_kept = kept.get((node_id, slot)) == chosen
        if credential is not None and credential.workflow_id is not None and workflow_id is not None \
                and credential.workflow_id != workflow_id:  # another workflow's (plan 24): its runs would fail
            (warnings if was_kept else errors).append(Problem(node_id, slot, OTHER_WORKFLOW))
            continue
        if credential is not None and access.may_use(db, actor, credential):
            continue
        (warnings if was_kept else errors).append(Problem(node_id, slot, NOT_FOR_YOU if was_kept else MAY_NOT_USE))
    return errors, warnings
