# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log (design of the log and updates, L2, L3, D2, D4, D6): the end of the chosen log
with its level filter, the masked download, the older logs, the rotation and where else to look.
Owners and admins only; members get 403 on the page and the download.

The people are those of tests/test_settings_users.py: Olivia (owner), Adam (admin), Mia (member)."""
from __future__ import annotations

import pytest

from flowyard import applog, instance_settings
from flowyard.models import AuditEvent
from flowyard.secret_box import SecretBox
from tests._world import last_event, sign_in
from tests.test_settings_users import build_settings_world, page_of, post, redirected, text_of

LINES = ("2026-11-27 10:00:00,000 INFO    flowyard.web: Flowyard is up\n"
         "2026-11-27 10:00:01,000 ERROR   flowyard.auth: bind failed, password=Hunter22 refused\n"
         "2026-11-27 10:00:02,000 WARNING flowyard.auth: the directory answered slowly (Stored-Bind-Secret)\n")


@pytest.fixture
def world(client, settings):
    database = client.app.state.database
    people, _ids = build_settings_world(database)
    box = SecretBox([settings.encryption_key])
    with database.session() as db:
        instance_settings.set_secret(db, "ldap.bind_password", "Stored-Bind-Secret", box)
        db.commit()
    path = applog.log_dir(settings) / applog.OWN_NAME
    path.write_text(LINES, encoding="utf-8")
    (path.parent / "flowyard.log.1").write_text("2026-11-26 09:00:00,000 INFO    flowyard: older\n")
    yield people, path
    applog.shutdown()


def log_page(client, person, query: str = ""):
    sign_in(client, person)
    return page_of(client, f"/settings?section=log{query}")


def lines_of(page) -> list[str]:
    return [text_of(line) for line in page.find(cls="log-line")]


def chosen(page, name: str) -> str:
    return [option.attrs["value"] for option in page.find("option")
            if "selected" in option.attrs and option.inside("select", name=name)][0]


@pytest.mark.parametrize("who", ["owner", "admin"])
def test_owners_and_admins_read_the_end_of_the_log(client, world, who):
    people, _path = world
    page = log_page(client, people[who])
    lines = lines_of(page)
    assert lines[0].endswith("Flowyard is up")
    assert len(lines) == 3
    assert "error" in page.find(cls="log-line")[1].classes()


def test_a_member_gets_no_log(client, world):
    people, _path = world
    sign_in(client, people["mia"])
    assert client.get("/settings?section=log").status_code == 403
    assert client.get("/settings/log/download?file=flowyard.log").status_code == 403


def test_the_tab_is_offered(client, world):
    people, _path = world
    page = log_page(client, people["owner"])
    assert [text_of(tab) for tab in page.find("a", href="/settings?section=log") if "chip" not in tab.classes()] == ["Log"]


def test_secrets_never_reach_the_page(client, world):
    people, _path = world
    sign_in(client, people["owner"])
    text = client.get("/settings?section=log").text
    assert "Hunter22" not in text and "Stored-Bind-Secret" not in text
    assert "password=***" in text


def test_the_download_is_whole_and_masked(client, world):
    people, _path = world
    sign_in(client, people["admin"])
    response = client.get("/settings/log/download?file=flowyard.log")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; charset=utf-8")
    assert 'attachment; filename="flowyard.log"' in response.headers["content-disposition"]
    assert "no-store" in response.headers["cache-control"]
    assert "Hunter22" not in response.text and "Stored-Bind-Secret" not in response.text
    assert response.text.count("\n") == 3


def test_an_older_log_can_be_downloaded(client, world):
    people, _path = world
    page = log_page(client, people["owner"])
    assert page.find("a", href="/settings/log/download?file=flowyard.log.1")
    assert "older" in client.get("/settings/log/download?file=flowyard.log.1").text


@pytest.mark.parametrize("name", ["../../env", "..%5C..%5Cenv", "/etc/passwd", "flowyard.log.x", "", "logs.db",
                                  "flowyard.log.1/../flowyard.log"])
def test_only_logs_of_the_folder_are_downloaded(client, world, name):
    people, _path = world
    sign_in(client, people["owner"])
    assert client.get(f"/settings/log/download?file={name}").status_code == 404


def test_the_level_and_the_number_of_lines(client, world):
    people, _path = world
    page = log_page(client, people["owner"], "&log_level=WARNING&log_lines=100")
    lines = lines_of(page)
    assert len(lines) == 1 and lines[0].endswith("answered slowly (***)")
    assert chosen(page, "log_lines") == "100"


@pytest.mark.parametrize("query", ["&log_lines=7", "&log_lines=abc", "&log_level=LOUD", "&log_file=../../env",
                                   "&log_lines=99999999999999999999"])
def test_nonsense_in_the_address_shows_the_defaults(client, world, query):
    people, _path = world
    page = log_page(client, people["owner"], query)
    assert len(lines_of(page)) == 3
    assert chosen(page, "log_lines") == "200"


def test_nothing_at_the_level(client, world, settings):
    people, path = world
    path.write_text("2026-11-27 10:00:00,000 INFO    flowyard: fine\n")
    page = log_page(client, people["owner"], "&log_level=ERROR")
    assert "Nothing at this level in the last lines." in text_of(page.find("main")[0])


def test_an_empty_file(client, world):
    people, path = world
    path.write_text("")
    assert "The file is still empty." in text_of(log_page(client, people["owner"]).find("main")[0])


def test_an_empty_folder(client, world, settings):
    people, path = world
    applog.shutdown()
    for file in path.parent.iterdir():
        file.unlink()
    page = log_page(client, people["owner"])
    assert "The log folder is still empty. The file appears when Flowyard starts." in text_of(page.find("main")[0])


def test_the_page_points_at_the_api_log_and_the_console(client, world):
    people, _path = world
    page = log_page(client, people["owner"])
    assert page.find("a", href="/settings?section=log&log_kind=api")
    assert any("journalctl" in text_of(code) for code in page.find("code"))


def test_saving_the_rotation(client, world):
    people, _path = world
    sign_in(client, people["admin"])
    before = last_event(client.app.state.database)
    response = post(client, "/settings/log/rotation", {"max_mb": "25", "backups": "3"})
    assert redirected(response, "/settings?section=log&saved=log_rotation_saved")
    handler = applog.current_handler()
    assert (handler.maxBytes, handler.backupCount) == (25 * 1024 * 1024, 3)
    with client.app.state.database.session() as db:
        assert (instance_settings.log_max_mb(db), instance_settings.log_backups(db)) == (25, 3)
        event = db.query(AuditEvent).filter(AuditEvent.id > before).one()
        assert event.action == "settings.changed"
    assert redirected(post(client, "/settings/log/rotation", {"max_mb": "25", "backups": "3"}),
                      "/settings?section=log&saved=nothing_changed")


@pytest.mark.parametrize(("data", "field"), [({"max_mb": "0", "backups": "3"}, "max_mb"),
                                             ({"max_mb": "101", "backups": "3"}, "max_mb"),
                                             ({"max_mb": "10", "backups": "51"}, "backups"),
                                             ({"max_mb": "ten", "backups": "3"}, "max_mb")])
def test_the_rotation_refuses_numbers_out_of_range(client, world, data, field):
    people, _path = world
    sign_in(client, people["owner"])
    response = post(client, "/settings/log/rotation", data)
    assert response.status_code == 422
    assert f'id="field-{field}-error"' in response.text


def test_the_rotation_needs_the_form_token(client, world):
    people, _path = world
    sign_in(client, people["owner"])
    assert client.post("/settings/log/rotation", data={"max_mb": "20", "backups": "2"}).status_code == 403


def test_a_member_cannot_change_the_rotation(client, world):
    people, _path = world
    sign_in(client, people["mia"])
    assert post(client, "/settings/log/rotation", {"max_mb": "20", "backups": "2"}, page="/account").status_code == 403


def test_a_rotation_while_the_page_reads_is_no_error(client, world, monkeypatch):
    people, _path = world

    def gone(*args, **kwargs):
        raise FileNotFoundError("rotated away")

    monkeypatch.setattr(applog, "read_lines", gone)
    page = log_page(client, people["owner"])
    assert "The file is still empty." in text_of(page.find("main")[0])
