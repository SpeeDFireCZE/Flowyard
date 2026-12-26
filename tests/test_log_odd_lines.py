# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a target does with the lines (review of 26. 12. 2026): one it never takes holds no other and is left out, counted and
named; a target that is away, however it says so, loses nothing; and no redirect is taken for a yes."""
from __future__ import annotations

import json
import re

import pytest

from flowyard import audit, logship
from flowyard.logship import feed as feeds, targets
from flowyard.net.client import Answer
from flowyard.notifications.channels import ChannelFailed
from tests._logs import Target, feed, kept, record
from tests.fakes.http import Handler, serving


def words(documents):
    """Which of the lines word-00, word-01, … are among them."""
    return [int(word) for one in documents for word in re.findall(r"word-(\d\d)", one["message"])]


@pytest.fixture(params=["app", "audit"])
def log(request, client):
    """The application log, whose lines wait in memory, and the audit, whose rows do: what sends, and what says a line."""
    def begun(send, **chosen):
        made = feed(client, request.param, send, **chosen)
        if request.param == "audit":
            made.start()
        return made

    def say(made, *numbers):
        for number in numbers:
            if request.param == "app":
                made.handler.emit(record(f"word-{number:02}"))
            else:
                with client.app.state.database.session() as db:
                    audit.record(db, "user.logout", details={"via": f"word-{number:02}"})

    return begun, say


class Webhook(Target):
    """Takes a batch whole or not at all: 500 where one of the `odd` lines is in it, and to everything while it is `down`."""

    def __init__(self, *odd, down=False):
        super().__init__()
        self.odd, self.down, self.taken = set(odd), down, []

    def __call__(self, method, url, **given):
        super().__call__(method, url, **given)
        if self.down or self.odd & set(words(self.documents())):
            return Answer(500, {}, "Internal Server Error")
        self.taken += words(self.documents())
        return Answer(200, {}, "")


class Index(Webhook):
    """Answers for each line of a _bulk: 500 for the odd ones, `down` (a code) for every one."""

    def __call__(self, method, url, **given):
        Target.__call__(self, method, url, **given)
        codes = [self.down or (500 if number in self.odd else 201) for number in words(self.documents())]
        self.taken += [number for number, code in zip(words(self.documents()), codes, strict=True) if code == 201]
        return Answer(200, {}, json.dumps({"errors": max(codes) >= 300, "items": [{"index": {"status": code}} for code in codes]}))


def looks(client, made, most, done=lambda: False):
    """Looks until `done`, `most` of them; how long that would have taken."""
    waited = 0.0
    for _ in range(most):
        if done():
            break
        made.look()
        waited += made.pause or feeds.LOOK_EVERY
    return waited


def status(client, made):
    with client.app.state.database.session() as db:
        found = made.status(db)
    return found["waiting"], found["left_out"]


@pytest.mark.parametrize("odd", [(3,), (3, 4), (0, 9)])
def test_a_line_a_webhook_always_fails_with_holds_no_other(client, log, caplog, odd):
    """The batch halved to it, the pause grew, and nothing after it ever went: turned off and on, what waited was gone."""
    begun, say = log
    target = Webhook(*odd)
    made = begun(target, kind="json")
    say(made, *range(10))
    others = [number for number in range(10) if number not in odd]
    waited = looks(client, made, 60, lambda: set(target.taken) == set(others))
    assert sorted(target.taken) == others and waited < 1800
    for number in range(20, 40):  # its fault is known once the target takes others
        say(made, number)
        made.look()
    assert status(client, made) == (0, len(odd)) and sorted(target.taken) == [*others, *range(20, 40)]
    said = [one.getMessage() for one in caplog.records if "left out" in one.getMessage()]
    assert len(said) == len(odd) and all(f"word-{number:02}" in " ".join(said) for number in odd)


def test_many_such_lines_in_a_row_do_not_hold_the_others_for_days(client, log):
    """Each of them waited for as long as the first one."""
    begun, say = log
    target = Webhook(*range(3, 63))
    made = begun(target, kind="json")
    say(made, *range(66))
    waited = looks(client, made, 400, lambda: set(target.taken) == {0, 1, 2, 63, 64, 65})
    assert sorted(target.taken) == [0, 1, 2, 63, 64, 65] and waited < 600 and status(client, made) == (60, 0)
    target.odd = set()  # it was the target after all
    looks(client, made, 5)
    assert sorted(target.taken) == list(range(66)) and status(client, made) == (0, 0)


def test_the_last_of_the_application_log_goes_as_the_server_stops_also_when_it_was_set_aside(client):
    target = Webhook(down=True)
    made = feed(client, "app", target, kind="json")
    made.handler.emit(record("word-01"))
    looks(client, made, 10)
    assert made.aside
    target.down = False
    made.look(last=True)
    assert target.taken == [1]


def test_a_line_an_index_always_fails_with_holds_no_other(client, log):
    begun, say = log
    target = Index(3)
    made = begun(target, kind="bulk")
    say(made, *range(6))
    made.look()
    assert sorted(target.taken) == [0, 1, 2, 4, 5] and made.pause == 0 and status(client, made) == (1, 0)
    for number in range(20, 26):
        say(made, number)
        made.look()
    assert status(client, made) == (0, 1) and sorted(target.taken) == [0, 1, 2, 4, 5, *range(20, 26)]


@pytest.mark.parametrize(("kind", "down"), [("json", True), ("bulk", 503), ("bulk", 403), ("bulk", 404), ("bulk", 401)])
def test_a_target_that_is_away_loses_nothing_however_long(client, log, kind, down):
    """A webhook whose database is down says 500 to every line; an index that may not be written to for a while says 403 to
    each, and all that waited were counted as refused."""
    begun, say = log
    target = Webhook(down=True) if kind == "json" else Index(down=down)
    made = begun(target, kind=kind)
    say(made, *range(12))
    waited = looks(client, made, 120)
    assert waited > 6 * 3600 and status(client, made) == (12, 0) and target.taken == []
    target.down = False
    looks(client, made, 40, lambda: status(client, made)[0] == 0)
    assert sorted(target.taken) == list(range(12)) and status(client, made) == (0, 0)


def test_one_line_that_waits_alone_goes_once_the_target_is_back(client, log):
    begun, say = log
    target = Webhook(down=True)
    made = begun(target, kind="json")
    say(made, 1)
    looks(client, made, 20)
    assert status(client, made) == (1, 0) and made.pause == feeds.MOST_PAUSE
    target.down = False
    made.look()
    assert target.taken == [1] and status(client, made) == (0, 0) and made.aside == {}


def test_lines_set_aside_are_not_lost_with_the_server(client):
    """Those of the database: which were set aside is known in memory only."""
    target = Webhook(3)
    made = feed(client, "audit", target, kind="json")
    made.start()
    with client.app.state.database.session() as db:
        for number in range(6):
            audit.record(db, "user.logout", details={"via": f"word-{number:02}"})
    looks(client, made, 60, lambda: len(target.taken) == 5)
    again = kept(client, "audit", target)
    again.start()
    target.odd = set()
    looks(client, again, 10)
    assert sorted(target.taken) == [0, 1, 2, 3, 4, 5] and status(client, again) == (0, 0)


def test_only_so_many_are_set_aside(client, log, monkeypatch):
    monkeypatch.setattr(feeds, "MOST_ASIDE", 2)
    begun, say = log
    target = Webhook(down=True)
    made = begun(target, kind="json")
    say(made, *range(6))
    looks(client, made, 60)
    assert len(made.aside) == 2 and status(client, made) == (6, 0)


# --- redirects --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_a_redirect_is_no_yes(client, code):
    """301 to 303 made a GET without the lines of the POST, whose 200 (a sign-in page) read as if they had gone; and the
    token must not go along to another host."""
    seen = []

    class Moved(Handler):
        def do_POST(self):  # noqa: N802
            self.content()
            seen.append(("POST", self.path))
            self.answer(code, b"", **{"Location": "/web/in"})

        def do_GET(self):  # noqa: N802
            seen.append(("GET", self.path))
            self.answer(200, {})

    with serving(Moved) as host:
        typed = {"on": "1", "kind": "json", "url": f"http://{host}/in", "auth": "bearer", "secret": "s3cret-token"}
        with client.app.state.database.session() as db, pytest.raises(ChannelFailed) as failed:
            logship.test_and_save(db, client.app.state.secret_box, "audit", typed, actor=None, ip=None)
    assert seen == [("POST", "/in")] and "enter that address" in str(failed.value) and host in str(failed.value)
    with client.app.state.database.session() as db:
        assert not logship.load(db, "audit").on


def test_what_went_is_counted_line_by_line():
    codes = [{"index": {"status": code}} for code in (201, 429, 500, 400, 413, 403)]
    outcome = targets.post(logship.Shipping(url="http://logs.internal"), None, [{"message": str(at)} for at in range(6)],
                           send=Target([Answer(200, {}, json.dumps({"errors": True, "items": codes}))]))
    assert (list(outcome.again), list(outcome.odd), outcome.refused, outcome.went) == ([1, 2, 5], [2], 2, 1)
