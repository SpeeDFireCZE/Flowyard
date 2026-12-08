# SPDX-License-Identifier: AGPL-3.0-or-later
"""Akamai's contracts, a contract's groups and their properties (plan 67), from Property Manager's API, signed with
EdgeGrid as the step signs its calls."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from ..net import client as http
from ..nodes.services import akamai as step
from ..nodes.services import edgegrid
from . import loader
from .fetch import get_json


def _papi(values: Any, path: str, allowed: list[str], timeout: float) -> Any:
    host = str(values.get("host") or "").strip().lower()
    url = http.as_sent(f"{step.SCHEME}://{host}{path}")
    signed = edgegrid.authorization(method="GET", url=url, body=b"", client_token=str(values.get("client_token") or ""),
                                    client_secret=str(values.get("client_secret") or ""),
                                    access_token=str(values.get("access_token") or ""),
                                    timestamp=edgegrid.timestamp(datetime.now(UTC)), nonce=str(uuid.uuid4()))
    found = get_json(url, values, allowed, timeout, "Akamai",
                     [("Authorization", signed), ("PAPI-Use-Prefixes", "true")])
    return found if isinstance(found, dict) else {}


def _items(found: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return [one for one in ((found.get(key) or {}).get("items") or []) if isinstance(one, dict)]


@loader("akamai", "contract_id")
def contracts(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    return [{"value": one["contractId"], "label": f"{one['contractId']} ({one.get('contractTypeName') or '–'})"}
            for one in _items(_papi(values, "/papi/v1/contracts", allowed, timeout), "contracts")
            if one.get("contractId")]


@loader("akamai", "group_id")
def groups(values: Any, params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    contract = str(params.get("contract_id") or "").strip()
    return [{"value": one["groupId"], "label": f"{one.get('groupName') or '–'} ({one['groupId']})"}
            for one in _items(_papi(values, "/papi/v1/groups", allowed, timeout), "groups")
            if one.get("groupId") and contract in (one.get("contractIds") or [])]


@loader("akamai", "property_id")
def properties(values: Any, params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    query = urlencode({"contractId": str(params.get("contract_id") or "").strip(),
                       "groupId": str(params.get("group_id") or "").strip()})
    return [{"value": one["propertyId"], "label": f"{one.get('propertyName') or '–'} ({one['propertyId']})"}
            for one in _items(_papi(values, f"/papi/v1/properties?{query}", allowed, timeout), "properties")
            if one.get("propertyId")]
