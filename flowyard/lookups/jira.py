# SPDX-License-Identifier: AGPL-3.0-or-later
"""Jira's projects, issue types, priorities and statuses (plan 67), Cloud's or Data Center's, as the step Jira names
them (a project by its key, the others by their names)."""
from __future__ import annotations

from typing import Any

from ..nodes.services.jira_api import JiraApi
from . import loader


def _named(values: Any, allowed: list[str], timeout: float, path: str) -> list[dict[str, str]]:
    """The names of Jira's list at `path` (after the API's address), once each, sorted."""
    api = JiraApi(values, timeout=timeout, allowed=allowed)
    found = api.read(f"{api.api}/{path}")
    names = sorted({str(one["name"]) for one in (found if isinstance(found, list) else [])
                    if isinstance(one, dict) and one.get("name")}, key=str.casefold)
    return [{"value": name, "label": name} for name in names]


@loader("jira", "project")
def projects(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    api = JiraApi(values, timeout=timeout, allowed=allowed)
    if api.cloud:  # Cloud gives pages, Data Center the whole list
        found = api.read(f"{api.api}/project/search", [("maxResults", "100")])
    else:
        found = api.read(f"{api.api}/project")
    listed = found.get("values") if isinstance(found, dict) else found
    return [{"value": str(one["key"]), "label": f"{one.get('name') or one['key']} ({one['key']})"}
            for one in (listed if isinstance(listed, list) else []) if isinstance(one, dict) and one.get("key")]


@loader("jira", "issue_type")
def issue_types(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    return _named(values, allowed, timeout, "issuetype")


@loader("jira", "priority")
def priorities(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    return _named(values, allowed, timeout, "priority")


@loader("jira", "status")
def statuses(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    return _named(values, allowed, timeout, "status")
