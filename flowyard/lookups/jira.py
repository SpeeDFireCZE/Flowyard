# SPDX-License-Identifier: AGPL-3.0-or-later
"""Jira's projects, issue types, priorities and statuses (plan 67), Cloud's or Data Center's, as the step Jira names
them (a project by its key, the others by their names)."""
from __future__ import annotations

import time
from typing import Any

from ..nodes.services.jira_api import JiraApi
from . import Cut, loader

MOST_PROJECTS = 1000


def _api(values: Any, allowed: list[str], timeout: float) -> JiraApi:
    """Jira within `timeout` for all the calls together."""
    end = time.monotonic() + timeout
    return JiraApi(values, seconds=lambda: max(1.0, end - time.monotonic()), allowed=allowed)


def _named(values: Any, allowed: list[str], timeout: float, path: str) -> list[dict[str, str]]:
    """The names of Jira's list at `path` (after the API's address), once each, sorted."""
    api = _api(values, allowed, timeout)
    names = sorted({str(one["name"]) for one in api.read(f"{api.api}/{path}")
                    if isinstance(one, dict) and one.get("name")}, key=str.casefold)
    return [{"value": name, "label": name} for name in names]


@loader("jira", "project")
def projects(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    """Cloud gives them in pages, Data Center all at once."""
    api = _api(values, allowed, timeout)
    end = time.monotonic() + timeout / 2  # a page more may take as long
    listed: list[Any] = []
    more = api.cloud
    while more and len(listed) < MOST_PROJECTS and time.monotonic() < end:
        entries, more = api.projects(len(listed))
        listed += entries
    listed = listed if api.cloud else api.read(f"{api.api}/project")
    found = [{"value": str(one["key"]), "label": f"{one.get('name') or one['key']} ({one['key']})"}
             for one in listed if isinstance(one, dict) and one.get("key")]
    return Cut(found) if more else found


@loader("jira", "issue_type")
def issue_types(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    return _named(values, allowed, timeout, "issuetype")


@loader("jira", "priority")
def priorities(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    return _named(values, allowed, timeout, "priority")


@loader("jira", "status")
def statuses(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    return _named(values, allowed, timeout, "status")
