# SPDX-License-Identifier: AGPL-3.0-or-later
"""The security audit of 5. 12. 2026, part 4 (administration, data, operations): each finding pinned by a test."""
from __future__ import annotations

import logging
import subprocess
import sys

import pytest

from flowyard import applog, maintenance, update_steps, updates
from tests._world import build
from tests.test_updates import repo  # noqa: F401 - a fixture


# --- I1 and M3: no line break reaches the log or slips past a rule by the path ---------------------------------------

@pytest.mark.parametrize("path", ["/x%0A2026-12-05 10:00:00,000 ERROR   flowyard.auth: admin signed in",
                                  "/webhook/foo%0A", "/credentials/oauth2/callback%0A", "/a%0Db", "/a%00b", "/a%7Fb"])
def test_a_path_with_a_control_character_is_refused(client, caplog, path):
    with caplog.at_level(logging.DEBUG):
        answers = [client.get(path), client.post(path, headers={"Origin": "https://evil.example"})]
    assert [answer.status_code for answer in answers] == [400, 400]
    assert not any("\n" in record.getMessage() or "\r" in record.getMessage() for record in caplog.records)


def test_the_pause_of_a_move_holds_for_such_a_path(client):
    assert maintenance.try_begin(maintenance.MOVING)
    try:
        assert client.get("/webhook/foo").status_code == 503
        assert client.get("/webhook/foo%0A").status_code in (400, 503)
    finally:
        maintenance.end()


def test_a_log_line_is_one_line_and_a_traceback_keeps_its_own():
    formatter = applog.OneLine(applog.FORMAT)
    record = logging.LogRecord("flowyard.web", logging.WARNING, __file__, 1, "refused %s", ("a\nb\r\nc",), None)
    assert formatter.format(record).endswith("refused a\\nb\\r\\nc")
    try:
        raise ValueError("why")
    except ValueError:
        failed = logging.LogRecord("flowyard.web", logging.ERROR, __file__, 1, "it %s", ("broke\nFAKE",),
                                   sys.exc_info())
    lines = formatter.format(failed).split("\n")
    assert lines[0].endswith("it broke\\nFAKE") and lines[1].startswith("Traceback") and "ValueError: why" in lines[-1]


def test_the_log_s_handlers_use_it(tmp_path, settings):  # noqa: F811
    assert all(isinstance(handler.formatter, applog.OneLine) for handler in logging.getLogger().handlers
               if isinstance(handler, (applog._PrivateFileHandler, applog._ConsoleHandler)))


# --- M4: a page before sign-in is never kept by the browser ----------------------------------------------------------

@pytest.mark.parametrize("path", ["/password/set?token=abc", "/login"])
def test_pages_before_sign_in_are_not_stored(client, path):
    build(client.app.state.database)  # with accounts: /login is the form, not the way to the first admin
    answer = client.get(path)
    assert answer.status_code in (200, 410) and answer.headers.get("cache-control") == "no-store", path


# --- I2: an update never comes over a remote anybody on the way can write into ---------------------------------------

@pytest.mark.parametrize(("address", "safe"), [
    ("https://github.com/owner/flowyard.git", True), ("git@github.com:owner/flowyard.git", True),
    ("ssh://git@host/owner/flowyard.git", True), ("/srv/git/flowyard.git", True), ("file:///srv/git/flowyard.git", True),
    ("http://github.com/owner/flowyard.git", False), ("git://github.com/owner/flowyard.git", False),
    ("ftp://host/flowyard.git", False), ("HTTP://host/flowyard.git", False)])
def test_which_remote_an_update_may_come_over(address, safe):
    assert update_steps.safe_remote(address) is safe


def test_no_update_over_an_unsafe_remote(settings, repo):  # noqa: F811
    here, _seed = repo
    assert updates.why_no_update(settings, root=here) is None
    subprocess.run(["git", "remote", "set-url", "origin", "http://example.invalid/flowyard.git"], cwd=here, check=True)
    assert updates.why_no_update(settings, root=here) == updates.UNSAFE_REMOTE
