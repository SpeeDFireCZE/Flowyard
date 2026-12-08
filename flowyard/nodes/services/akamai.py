# SPDX-License-Identifier: AGPL-3.0-or-later
"""Akamai (plan 37; spec 2026-12-04 Akamai and Code, A; the owner, 4. 12.): a call of Akamai's OPEN APIs signed with
EdgeGrid (nodes/services/edgegrid.py) through an Akamai EdgeGrid credential, whose values go only to its own host
(*.akamaiapis.net). Three actions: any API call; Fast Purge of URLs, CP codes or cache tags; an activation's state
(PAPI). One call for each item, through HTTP Request's client, guard, time limit and caps; the item goes on with
`akamai`: the answer's status and body. A refusal says Akamai's own words, never a secret."""
from __future__ import annotations

import io
import json
import re
import uuid
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from ...credentials.runtime import mask, secrets_of
from ...engine import StepFailed
from ...i18n_keys import N_
from ...net import client as http
from ..base import NodeType, StepContext
from ..steps import REQUEST_MESSAGES, _timeout
from . import edgegrid

SCHEME = "https"  # the tests point it at a server of their own over http
ACTIONS = {"call": N_("API call"), "purge": N_("Fast Purge"), "activation": N_("Activation state")}
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
ANSWERS = {"body": N_("Its status and body"), "with_headers": N_("With its headers too")}
PATHS = ["/papi/v1/contracts", "/papi/v1/groups", "/papi/v1/properties?contractId=&groupId=",
         "/papi/v1/properties/{propertyId}/activations", "/ccu/v3/invalidate/url/production", "/config-dns/v2/zones",
         "/identity-management/v3/api-clients/self/credentials"]
OTHER_HOST = N_("Give the path only, such as /papi/v1/groups: the address is the credential's.")
ADDRESSED = ("http://", "https://")  # a path typed with an address before it (plan 71)
WHAT = {"url": N_("URLs"), "cpcode": N_("CP codes"), "tag": N_("Cache tags")}
HOW = {"invalidate": N_("Invalidate"), "delete": N_("Delete")}
NETWORKS = {"production": N_("Production"), "staging": N_("Staging")}
REFUSED = N_("Akamai refused it: {detail}")
NOT_ITS_HOST = N_("The credential “{name}” goes only to its own Akamai host.")
NO_OBJECTS = N_("List what to purge, one a line.")
BAD_CP_CODE = N_("A CP code is a number.")
BAD_PATH = N_("A path starts with /, such as /papi/v1/groups.")
NO_PROPERTY = N_("Fill in the property's ID.")
BAD_ACTIVATION = N_("An activation's ID has letters, digits, _ and -, such as atv_123456.")
ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
DIGITS = re.compile(r"[0-9]{1,20}")


class Akamai(NodeType):
    type = "akamai"
    section = "akamai"
    label = N_("Akamai")
    description = N_("Calls Akamai's API with an EdgeGrid credential: Fast Purge, an activation's state, or any call.")
    group = "action"
    credential_slots = [{"name": "edgegrid", "label": N_("Akamai EdgeGrid"), "types": ["akamai"]}]
    params = [
        {"name": "action", "label": N_("Action"), "kind": "choice", "choices": list(ACTIONS), "choice_labels": ACTIONS,
         "default": "purge"},
        {"name": "purge_what", "label": N_("Purge by"), "kind": "choice", "choices": list(WHAT), "choice_labels": WHAT,
         "default": "url", "shown_when": {"action": ["purge"]}},
        {"name": "purge_how", "label": N_("How"), "kind": "choice", "choices": list(HOW), "choice_labels": HOW,
         "default": "invalidate", "shown_when": {"action": ["purge"]},
         "hint": N_("Invalidate marks them stale (the edge asks the origin again); Delete removes them.")},
        {"name": "network", "label": N_("Network"), "kind": "choice", "choices": list(NETWORKS),
         "choice_labels": NETWORKS, "default": "production", "shown_when": {"action": ["purge"]}},
        {"name": "objects", "label": N_("What to purge"), "kind": "text", "default": "", "lines": 4,
         "shown_when": {"action": ["purge"]}, "hint": N_("One a line, or separated by commas; {{ }} allowed.")},
        {"name": "method", "label": N_("Method"), "kind": "choice", "choices": METHODS, "default": "GET",
         "shown_when": {"action": ["call"]}},
        # the credential's address shown before it, common paths offered (plan 71; the owner, 8. 12.)
        {"name": "path", "label": N_("Path"), "kind": "text", "default": "", "shown_when": {"action": ["call"]},
         "hint": N_("Of Akamai's API, such as /papi/v1/groups."), "address_of": "edgegrid", "suggestions": PATHS},
        {"name": "query", "label": N_("Query parameters"), "kind": "pairs", "default": [],
         "shown_when": {"action": ["call"]}},
        {"name": "body", "label": N_("Body (JSON)"), "kind": "json", "default": None, "shown_when": {"action": ["call"]}},
        # the answer's headers too, when asked (plan 71; the owner, 8. 12.)
        {"name": "answer", "label": N_("Answer"), "kind": "choice", "choices": list(ANSWERS), "choice_labels": ANSWERS,
         "default": "body", "shown_when": {"action": ["call"]}},
        {"name": "property_id", "load": {"needs": ["contract_id", "group_id"]},  # loaded (plan 67)
         "label": N_("Property ID"), "kind": "text", "default": "",
         "shown_when": {"action": ["activation"]}, "hint": N_("Such as prp_123456.")},
        {"name": "activation_id", "label": N_("Activation ID"), "kind": "text", "default": "",
         "shown_when": {"action": ["activation"]}, "hint": N_("Empty: the property's activations.")},
        {"name": "contract_id", "load": {}, "label": N_("Contract ID"), "kind": "text", "default": "",
         "shown_when": {"action": ["activation"]}},
        {"name": "group_id", "load": {"needs": ["contract_id"]}, "label": N_("Group ID"), "kind": "text", "default": "",
         "shown_when": {"action": ["activation"]}},
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "default": 30},
    ]

    @staticmethod
    def run_item(ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("edgegrid")
        host = str(values.get("host") or "").strip().lower()
        if host.split(":")[0] not in [one.lower() for one in values.hosts]:
            raise StepFailed(NOT_ITS_HOST, name=values.name)
        method, path, body = _request(ctx, index, host)
        # signed as it is sent: httpx removes dot segments and quotes what needs it (review of plan 37)
        url = http.as_sent(f"{SCHEME}://{host}{path}")
        content = json.dumps(body).encode() if body is not None else b""
        headers = [("Authorization", edgegrid.authorization(
            method=method, url=url, body=content, client_token=str(values.get("client_token") or ""),
            client_secret=str(values.get("client_secret") or ""), access_token=str(values.get("access_token") or ""),
            timestamp=edgegrid.timestamp(ctx.run.clock()), nonce=str(uuid.uuid4())))]
        if body is not None:
            headers.append(("Content-Type", "application/json"))
        if path.startswith("/papi/"):  # Property Manager's IDs with their prefixes (prp_, ctr_, grp_; plan 71)
            headers.append(("PAPI-Use-Prefixes", "true"))
        secrets = secrets_of(values)
        try:
            answer = http.send(method, url, params=[], headers=headers,
                               content=io.BytesIO(content) if body is not None else None,
                               timeout=_timeout(ctx.param("timeout_seconds", index), ctx.run.deadline),
                               allowed=ctx.run.allowed_hosts, form="auto", to_file=ctx.run.save_file,
                               secret_headers=("Authorization",))
        except http.RequestFailed as failed:
            raise StepFailed(REQUEST_MESSAGES[failed.kind], **mask(failed.values, secrets)) from None
        if answer.status >= 400:
            found = answer.body if isinstance(answer.body, dict) else {}
            detail = found.get("detail") or found.get("title") or f"HTTP {answer.status}"
            raise StepFailed(REFUSED, detail=mask(str(detail), secrets)[:500])
        said = {"status": answer.status, "body": answer.body}
        if ctx.param("answer", index) == "with_headers":
            said["headers"] = dict(answer.headers)  # lower-case names, without set-cookie (net.client)
        made = {**item, "json": {**item.get("json", {}), "akamai": said}}
        if answer.file is not None:  # an answer neither JSON nor text: a file of the run, as HTTP Request's (review)
            made["binary"] = {**(item.get("binary") or {}), "file": answer.file.to_json()}
        return [made]


def _objects(ctx: StepContext, index: int, what: str) -> list[Any]:
    """What to purge: one a line (a list from an expression as it is); CP codes may also be separated by commas (a URL
    or a tag may hold one; review of plan 37)."""
    given = ctx.param("objects", index)
    lines = [str(one) for one in given] if isinstance(given, list) else str(given or "").splitlines()
    found = [part.strip() for line in lines for part in (line.split(",") if what == "cpcode" else [line])]
    found = [one for one in found if one]
    if not found:
        raise StepFailed(NO_OBJECTS)
    if what == "cpcode":
        if not all(DIGITS.fullmatch(one) for one in found):
            raise StepFailed(BAD_CP_CODE)
        return [int(one) for one in found]
    return found


def _choice(ctx: StepContext, name: str, index: int, choices: Any, default: str) -> str:
    """The param's value if it is one of the choices, else the default."""
    value = ctx.param(name, index)
    return value if value in choices else default


def _request(ctx: StepContext, index: int, host: str) -> tuple[str, str, Any]:
    """(method, path with its query, body or None) of the item's call; a path typed with the credential's address
    (`host`) is taken as its path, another address refused (plan 71)."""
    action = ctx.param("action", index) or "purge"
    if action == "purge":
        what = _choice(ctx, "purge_what", index, WHAT, "url")
        how = _choice(ctx, "purge_how", index, HOW, "invalidate")
        network = _choice(ctx, "network", index, NETWORKS, "production")
        return "POST", f"/ccu/v3/{how}/{what}/{network}", {"objects": _objects(ctx, index, what)}
    if action == "activation":
        prop = str(ctx.param("property_id", index) or "").strip()
        if not ID.fullmatch(prop):
            raise StepFailed(NO_PROPERTY)
        activation = str(ctx.param("activation_id", index) or "").strip()
        if activation and not ID.fullmatch(activation):
            raise StepFailed(BAD_ACTIVATION)
        query = [(name, str(ctx.param(key, index) or "").strip()) for name, key in
                 (("contractId", "contract_id"), ("groupId", "group_id"))]
        query = [(name, value) for name, value in query if value]
        path = f"/papi/v1/properties/{quote(prop)}/activations" + (f"/{quote(activation)}" if activation else "")
        return "GET", path + (f"?{urlencode(query)}" if query else ""), None
    method = _choice(ctx, "method", index, METHODS, "GET")
    path = str(ctx.param("path", index) or "").strip()
    if path.lower().startswith(ADDRESSED):
        parts = urlsplit(path)
        if parts.netloc.lower() != host:
            raise StepFailed(OTHER_HOST)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    if not path.startswith("/"):
        raise StepFailed(BAD_PATH)
    pairs = [(str(row.get("name") or ""), str(row.get("value") or "")) for row in ctx.param("query", index) or []
             if isinstance(row, dict) and row.get("name")]
    if pairs:
        path += ("&" if "?" in path else "?") + urlencode(pairs)
    body = ctx.param("body", index) if method in ("POST", "PUT", "PATCH") else None
    return method, path, body


def problems(params: dict[str, Any]) -> list[tuple[str, str]]:
    """(param, sentence) of what the chosen action misses (flowyard.definitions)."""
    action = params.get("action") or "purge"
    if action == "purge" and not str(params.get("objects") or "").strip():
        return [("objects", NO_OBJECTS)]
    if action == "call" and not str(params.get("path") or "").strip().lower().startswith(("/", "{{", *ADDRESSED)):
        return [("path", BAD_PATH)]
    if action == "activation" and not str(params.get("property_id") or "").strip():
        return [("property_id", NO_PROPERTY)]
    return []


STEPS: tuple[type[NodeType], ...] = (Akamai,)
