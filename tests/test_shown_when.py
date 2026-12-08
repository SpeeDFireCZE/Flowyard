# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 70: a field's shown_when may be a list of conditions, the field shown when any holds (the step Jira's key of
an issue serves issues, comments and attachments); the server decides as the editor does (definitions._shown)."""
from __future__ import annotations

from flowyard import definitions
from flowyard.nodes.base import NodeType


class Asking(NodeType):
    type = "asking"
    label = "Asking"
    description = ""
    params = [{"name": "what", "label": "What", "kind": "choice", "choices": ["issue", "comment", "user"],
               "default": "issue"},
              {"name": "issue_operation", "label": "Operation", "kind": "choice", "choices": ["get", "search"],
               "default": "get"}]


WHEN = [{"what": ["issue"], "issue_operation": ["get"]}, {"what": ["comment"]}]


def test_a_list_of_conditions_shows_the_field_when_any_holds():
    assert definitions._shown(Asking, {"what": "issue", "issue_operation": "get"}, WHEN)
    assert not definitions._shown(Asking, {"what": "issue", "issue_operation": "search"}, WHEN)
    assert definitions._shown(Asking, {"what": "comment", "issue_operation": "search"}, WHEN)
    assert not definitions._shown(Asking, {"what": "user"}, WHEN)
    assert definitions._shown(Asking, {"what": "issue"}, {})  # no condition: shown
