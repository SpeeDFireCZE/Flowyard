# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 65: a field that names a field (or a file) of the item's data says so, for the window to offer the names the
step's input has."""
from __future__ import annotations

from flowyard import nodes

EXPECTED = {
    ("summarize", "group_by"): ("field", True),
    ("splitOut", "field"): ("list", False), ("merge", "field"): ("field", False),
    ("aggregate", "fields"): ("field", True), ("removeDuplicates", "fields"): ("field", True),
    ("compare", "keys"): ("field", True), ("compare", "fields"): ("field", True),
    ("html", "field"): ("field", False), ("markdown", "field"): ("field", False), ("xml", "field"): ("field", False),
    ("toFile", "field"): ("field", False), ("fromFile", "file"): ("file", False),
    ("compression", "files"): ("file", True), ("sendEmail", "attachments"): ("file", True),
    ("httpRequest", "send_file"): ("file", False), ("ftp", "file"): ("file", False), ("smb", "file"): ("file", False),
    ("jira", "file"): ("file", False),
}
# The columns of rows that name one (plan 66: Sort's and Summarize's rows took version 1's fixed boxes)
EXPECTED_COLUMNS = {("sort", "order", "field"): "field", ("summarize", "sums", "field"): "field"}


def test_the_fields_that_name_a_field_of_the_input_say_so():
    described = {step["type"]: {param["name"]: param for param in step["params"]} for step in nodes.describe()}
    found = {key: (described[key[0]][key[1]].get("from_input"), bool(described[key[0]][key[1]].get("several")))
             for key in EXPECTED}
    assert found == EXPECTED


def test_no_other_field_says_so():
    said = {(step["type"], param["name"]) for step in nodes.describe() for param in step["params"]
            if param.get("from_input")}
    assert said == set(EXPECTED)


def test_the_columns_of_rows_that_name_a_field_of_the_input_say_so():
    said = {(step["type"], param["name"], column["name"]): column["from_input"] for step in nodes.describe()
            for param in step["params"] for column in param.get("columns", []) if column.get("from_input")}
    assert said == EXPECTED_COLUMNS
