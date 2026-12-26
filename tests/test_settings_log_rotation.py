# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log → Rotation (plan 88; the owner, 26. 12. 2026: every log at a size or after days, so many older ones kept,
downloaded in the browser): the same card at each of the three logs, Rotate now, and the older ones with their download."""
from __future__ import annotations

import itertools
import logging
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from flowyard import api_keys, applog, log_rotation, tasks
from flowyard.log_rotation import Asked, Rotation
from flowyard.models import ApiRequest, AuditEvent, LogFeed, User, utcnow
from flowyard.task_jobs import PARTS_FAILED
from flowyard.web.settings import log_rotation as pages
from tests._logs import choose
from tests._world import build, last_event, sign_in
from tests.test_forms import Page
from tests.test_log_rotation import FULL, LOGS, aside, choose_rotation, folder, left, rotate, rotations, write
from tests.test_settings_users import page_of, post, redirected, text_of

ALL = ("app", *LOGS)
WHEN = f"{utcnow() - timedelta(days=20):%Y-%m-%d}"  # past the API log's 15 days, not past the 30 a request waits for its target


@pytest.fixture
def world(client):
    """The usual people, and a log with a line for each of the three."""
    people, ids = build(client.app.state.database)
    logging.getLogger("flowyard.test").info("a line of the log m=%s", WHEN)
    with client.app.state.database.session() as db:
        db.query(AuditEvent).delete()
    for name in LOGS:
        write(client, name, WHEN)
    sign_in(client, people["owner"])
    yield client, people, ids
    applog.shutdown()


def address(name):
    return f"/settings?section=log&log_kind={name}"


def older(client, name):
    """(the name, the address of the download) of each older log on the page."""
    return [(link.attrs["aria-label"].removeprefix("Download "), link.attrs["href"])
            for link in page_of(client, address(name)).find("a") if link.inside(id="older-logs")]


def put_aside(client, people, name):
    assert rotate(client, name, utcnow(), Asked(people["owner"].id, None))


def chosen(client, name):
    with client.app.state.database.session() as db:
        return log_rotation.load(db, name)


def card(page):
    """What the card shows: the number, its unit and how many older ones stay."""
    [unit] = [one.attrs["value"] for one in page.find("option")
              if "selected" in one.attrs and one.inside("select", id="field-rotation-at-unit")]
    return [page.by_id("field-rotation-at").attrs.get("value", ""), unit, page.by_id("field-rotation-backups").attrs.get("value", "")]


@pytest.mark.parametrize("name", ALL)
def test_the_same_card_sets_each(world, name):
    """One row: a number, and MB or days beside it (the owner, 26. 12.)."""
    client, people, _ids = world
    page = page_of(client, address(name))
    assert card(page) == {"app": ["10", "mb", "5"], "api": ["15", "days", "1"], "audit": ["", "days", "12"]}[name]
    assert ("required" in page.by_id("field-rotation-at").attrs) == (name == "app") and "required" in page.by_id("field-rotation-backups").attrs
    unit = page.by_id("field-rotation-at-unit")
    assert unit.attrs["aria-label"] == "MB or days" and [one.text for one in page.find("option") if one.inside(id=unit.attrs["id"])] == ["MB", "days"]
    before = last_event(client.app.state.database)
    typed = {"at": "30", "unit": "mb" if name == "api" else "days", "backups": "3"}
    path = f"/settings/log/{name}/rotation"
    assert redirected(post(client, path, typed), f"{address(name)}&saved=log_rotation_saved#rotation")
    assert redirected(post(client, path, typed), f"{address(name)}&saved=nothing_changed#rotation")
    assert chosen(client, name) == Rotation(30, typed["unit"], 3) and card(page_of(client, address(name))) == list(typed.values())
    with client.app.state.database.session() as db:
        [event] = db.scalars(select(AuditEvent).where(AuditEvent.id > before))
        assert (event.action, event.actor_id, event.details["log"], set(event.details["changes"])) == \
            ("log.rotation_changed", people["owner"].id, name, {"rotates_at", "older_kept"})
    others = [one for one in ALL if one != name]
    assert [chosen(client, one) for one in others] == [log_rotation.DEFAULTS[one] for one in others]


def test_the_application_log_follows_at_once(world):
    client, _people, _ids = world
    handler = applog._handler
    post(client, "/settings/log/app/rotation", {"at": "25", "unit": "mb", "backups": "3"})
    assert (handler.maxBytes, handler.days, handler.backupCount) == (25 * 2**20, None, 3)
    post(client, "/settings/log/app/rotation", {"at": "7", "unit": "days", "backups": "3"})
    assert (handler.maxBytes, handler.days, handler.backupCount) == (100 * 2**20, 7, 3)  # a burst of lines never fills the disk


@pytest.mark.parametrize("name", LOGS)
def test_fewer_to_keep_delete_the_oldest_at_once(world, name):
    client, _people, _ids = world
    folder(client, name).mkdir(parents=True)
    for day in range(1, 5):
        (folder(client, name) / f"{name}-2026120{day}-000000.txt").write_text(f"m=2026-12-0{day}")
    choose_rotation(client, name)
    post(client, f"/settings/log/{name}/rotation", {"at": "", "unit": "days", "backups": "2"})
    assert aside(client, name) == [["2026-12-03"], ["2026-12-04"]] and left(client, name) == [WHEN]


@pytest.mark.parametrize("name", ALL)
def test_a_refused_card_says_why_at_its_log(world, name):
    client, _people, _ids = world
    for wrong, field, said in (({"at": "101"}, "at", "from 1 to 100"), ({"at": "366", "unit": "days"}, "at", "from 1 to 365"),
                               ({"backups": "101"}, "backups", "from 0 to 100"), ({"backups": ""}, "backups", "from 0 to 100")):
        typed = {"at": "33", "unit": "mb", "backups": "55", **wrong}
        answer = post(client, f"/settings/log/{name}/rotation", typed)
        page = Page(answer.text)
        assert answer.status_code == 422 and chosen(client, name) == log_rotation.DEFAULTS[name], wrong
        assert f"Enter a whole number {said}." in page.described_by(page.by_id(f"field-rotation-{field}")), wrong
        assert card(page) == list(typed.values())
        assert [link.attrs["href"] for link in page.find("a", cls="chip") if "aria-current" in link.attrs] == \
            ["/settings?section=log" if name == "app" else address(name)]


@pytest.mark.parametrize("name", ALL)
def test_rotate_now_puts_it_aside_to_be_downloaded(world, name):
    client, people, _ids = world
    assert older(client, name) == []
    answer = post(client, f"/settings/log/{name}/rotate")
    assert redirected(answer, f"{address(name)}&saved=log_rotated#rotation")
    page = page_of(client, answer.headers["location"])
    assert "The log was put aside, a new one began." in text_of(page.toasts()[0])
    [(file, link)] = older(client, name)
    assert re.fullmatch(r"flowyard\.log\.1" if name == "app" else rf"{name}-\d{{8}}-\d{{6}}\.txt", file)
    given = client.get(link)
    assert given.status_code == 200 and f"m={WHEN}" in given.text
    assert given.headers["content-disposition"] == f'attachment; filename="{file}"' and given.headers["content-type"].startswith("text/plain")
    [(who, _ip, details)] = rotations(client)
    assert who == people["owner"].email and details["log"] == name
    if name != "app":
        assert left(client, name) == []


@pytest.mark.parametrize("name", ALL)
def test_an_empty_log_is_not_put_in_the_place_of_the_oldest(world, name):
    client, _people, _ids = world
    post(client, f"/settings/log/{name}/rotate")
    if name == "app":  # nothing was written since
        applog._handler.stream.truncate(0)
    again = post(client, f"/settings/log/{name}/rotate")
    assert redirected(again, f"{address(name)}&saved=log_not_rotated#rotation")
    assert "Nothing was put aside" in text_of(page_of(client, again.headers["location"]).toasts()[0])
    assert len(older(client, name)) == 1 and len(rotations(client)) == 1


def test_what_waits_to_be_sent_on_stays_and_the_card_says_so(world):
    client, _people, _ids = world
    assert "still waits to be sent on" not in text_of(page_of(client, address("api")).by_id("rotation"))
    choose(client, "api", kind="json")
    with client.app.state.database.session() as db:
        db.add(LogFeed(name="api"))
    assert "What still waits to be sent on stays in it, for 30 days at most." in text_of(page_of(client, address("api")).by_id("rotation"))
    assert redirected(post(client, "/settings/log/api/rotate"), f"{address('api')}&saved=log_not_rotated#rotation")
    assert left(client, "api") == [WHEN]


def test_what_is_said_is_of_the_log_that_was_asked_for(world):
    """The API's log was due at the same moment: the audit, of which everything waited, was said to be put aside."""
    client, _people, _ids = world
    choose(client, "audit", kind="json")
    with client.app.state.database.session() as db:
        db.add(LogFeed(name="audit"))
    assert redirected(post(client, "/settings/log/audit/rotate"), f"{address('audit')}&saved=log_not_rotated#rotation")
    assert left(client, "api") == [] and left(client, "audit") == [WHEN]


def test_the_question_says_what_becomes_of_the_lines(world):
    client, _people, _ids = world
    choose_rotation(client, "audit", backups=2)
    assert "of which the newest 2 are kept" in text_of(page_of(client, address("audit")).by_id("rotate-now"))
    choose_rotation(client, "audit", backups=0)
    page = page_of(client, address("audit"))
    assert "is deleted for good" in text_of(page.by_id("rotate-now"))
    assert [form.attrs["action"] for form in page.find("form") if form.inside(id="rotate-now") and "action" in form.attrs] == ["/settings/log/audit/rotate"]
    post(client, "/settings/log/audit/rotate")
    assert left(client, "audit") == [] and older(client, "audit") == []


def test_a_rotation_that_failed_says_so_and_leaves_the_log(world, monkeypatch):
    client, _people, _ids = world

    def full(_path, _lines):
        raise FULL

    monkeypatch.setattr(log_rotation, "_write", full)
    answer = post(client, "/settings/log/audit/rotate")
    assert answer.status_code == 422 and PARTS_FAILED.format(parts="api, audit") in answer.text  # the other one was due too
    assert left(client, "audit") == [WHEN]


def test_a_long_one_and_one_under_way(world, monkeypatch):
    client, _people, _ids = world
    monkeypatch.setattr(pages, "WAIT", 0.0)
    app = client.app.state
    assert tasks.claim(app.database, "log_rotation", "another", utcnow())
    assert redirected(post(client, "/settings/log/api/rotate"), f"{address('api')}&saved=task_busy#rotation")
    tasks.finish(app.database, "log_rotation", "another", "ok", "x", {"count": 0})
    monkeypatch.setattr(tasks, "_execute", lambda *_given: None)  # it goes on for longer than anybody waits
    assert redirected(post(client, "/settings/log/api/rotate"), f"{address('api')}&saved=log_rotation_started#rotation")


def test_the_older_ones_are_listed_and_only_they_are_given(world):
    client, people, _ids = world
    for name in LOGS:
        choose_rotation(client, name)
        put_aside(client, people, name)
        write(client, name, "2026-12-02")
        put_aside(client, people, name)
        files = older(client, name)
        assert [file for file, _link in files] == sorted((path.name for path in folder(client, name).iterdir()), reverse=True) and len(files) == 2
        assert f"logs/{name}" in text_of(page_of(client, address(name)).by_id("older-logs"))
        assert "m=2026-12-02" in client.get(files[0][1]).text and f"m={WHEN}" in client.get(files[1][1]).text
        for asked in (f"log={name}&file=flowyard.log", f"log={name}&file=../flowyard.log", f"log={name}&file=", f"log={name}",
                      f"log=nothing&file={files[0][0]}", f"file={files[0][0]}", f"log=app&file={files[0][0]}"):
            assert client.get(f"/settings/log/download?{asked}").status_code == 404, asked
    assert client.get("/settings/log/download?file=flowyard.log").status_code == 200  # as before


def test_an_older_log_is_masked_with_what_is_a_secret_now(world):
    client, people, _ids = world
    put_aside(client, people, "audit")
    [path] = folder(client, "audit").iterdir()
    path.write_text(f"password=Hidden1 {client.app.state.settings.secret_key}\n")
    assert client.get(older(client, "audit")[0][1]).text == "password=*** ***\n"


def test_only_an_admin_and_only_a_log_there_is(world):
    client, people, _ids = world
    paths, typed = ("/settings/log/{}/rotation", "/settings/log/{}/rotate"), {"at": "10", "unit": "days", "backups": "1"}
    for path in paths:
        assert post(client, path.format("nothing"), typed).status_code == 404
        assert client.post(path.format("audit"), data=typed).status_code == 403  # without the token of the form
    put_aside(client, people, "audit")
    link = older(client, "audit")[0][1]
    sign_in(client, people["mia"])
    before = last_event(client.app.state.database)
    for path, name in itertools.product(paths, ALL):
        assert post(client, path.format(name), typed, page="/account").status_code == 403, path.format(name)
    assert client.get(link).status_code == 403 and last_event(client.app.state.database) == before


def test_the_page_says_how_much_there_is_and_who_looks_at_it(world):
    client, _people, _ids = world
    page = page_of(client, address("api"))
    card = text_of(page.by_id("rotation"))
    with client.app.state.database.session() as db:
        size = log_rotation.size(db, "api")
    assert "1 request" in text_of(page.by_id("api-log")) and size > 60
    assert f"The task Rotate the logs (Settings → Tasks and backups) looks whether it is time; the log has about {size} B now." in card
    assert "Rotate the logs" not in text_of(page_of(client, address("app")).by_id("rotation"))  # it does it by itself
    with client.app.state.database.session() as db:
        db.query(ApiRequest).delete()
        tasks.save_schedule(db, "log_rotation", {"on": "", "every": "hours", "hours": "1", "at": "00:00"}, actor=None, ip=None)
    page = page_of(client, address("api"))
    assert "0 requests" in text_of(page.by_id("api-log"))
    assert "The task Rotate the logs is off (Settings → Tasks and backups): only Rotate now puts the log aside. It has about 0 B now." in \
        text_of(page.by_id("rotation"))


def test_a_filter_that_finds_nothing_points_at_the_older_logs(world):
    """After a rotation the page said of a key that is used all day: This key has made no request yet."""
    client, people, _ids = world
    with client.app.state.database.session() as db:
        key = api_keys.create_service(db, db.get(User, people["owner"].id), name="Grafana", scopes=["*"])[0].id
    asked = (("api", f"&log_key={key}", "This log has no request with this key."), ("api", "", "This log has no request yet."),
             ("api", "&log_ip=203.", "Nothing matches the filter."), ("audit", "&log_ip=203.", "Nothing matches the filter."))
    with client.app.state.database.session() as db:
        db.query(ApiRequest).delete()
    for name, query, said in asked:
        text = text_of(page_of(client, address(name) + query).by_id(f"{name}-log"))
        assert said in text and "older logs" not in text, query
    write(client, "api", WHEN)
    for name in LOGS:
        put_aside(client, people, name)
    for name, query, said in asked:
        assert f"{said} The older logs below may have more." in text_of(page_of(client, address(name) + query).by_id(f"{name}-log")), query


def test_a_file_that_cannot_be_renamed_is_said(world, monkeypatch):
    client, _people, _ids = world

    def refused(_handler):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(type(applog._handler), "doRollover", refused)
    answer = post(client, "/settings/log/app/rotate")
    assert answer.status_code == 422 and "The log could not be put aside: Permission denied" in answer.text and rotations(client) == []


def test_the_audit_s_card_says_what_never_goes_there(world):
    client, _people, _ids = world
    page = page_of(client, address("audit"))
    assert "(at its size once a day at most)" in page.described_by(page.by_id("field-rotation-at"))
    assert "Refused sign-ins stay for 90 days, everything else until the log rotates." in text_of(page.by_id("audit-log"))
    page = page_of(client, address("api"))
    assert "once a day" not in page.described_by(page.by_id("field-rotation-at"))
