# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Log → API log (design of admins and the API log, A1-A4; shaped after Jellyscope's
Settings → Log, same author): every request made with a key, the newest first, 25 a page, filtered
by the user, the key and the IP address, and downloaded as text. It moved here from Settings → API (whose key menu
item Usage now leads here).

The people and keys are those of tests/test_settings_api.py: Grafana (service, everything),
Backup (service, workflows and runs), Olivia's, Mia's and Otto's own keys."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from flowyard import api_keys, api_log
from flowyard.models import ApiKey, User
from tests._world import sign_in
from tests.test_forms import Page
from tests.test_settings_api import build_api_world
from tests.test_settings_users import page_of, text_of

API_LOG = "/settings?section=log&log_kind=api"


@pytest.fixture
def world(client):
    return build_api_world(client)


def fill_log(database, ids, count: int = 26) -> None:
    start = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    with database.session() as db:
        grafana, backup = db.get(ApiKey, ids["key-grafana"]), db.get(ApiKey, ids["key-backup"])
        for number in range(count):
            api_log.record(db, grafana, at=start + timedelta(minutes=number), method="GET",
                           path=f"/api/v1/workflows/{number}", status=200, client_ip="10.0.0.5", duration_ms=12)
        api_log.record(db, backup, at=start - timedelta(days=1), method="POST", path="/api/v1/workflows", status=403,
                       client_ip="10.0.0.9", duration_ms=3)
        mia = db.get(ApiKey, ids["key-mia"])
        api_log.record(db, mia, at=start - timedelta(days=2), method="GET", path="/api/v1/projects", status=200,
                       client_ip="192.168.1.20", duration_ms=8)


def log_rows(page: Page) -> list[str]:
    return [text_of(row) for row in page.find("tr", cls="log-row")]


def api_log_page(client, person, query: str = "") -> Page:
    sign_in(client, person)
    return page_of(client, API_LOG + query)


def test_an_address_nobody_would_type_answers_all_the_same(client, world):
    people, _ids = world
    api_log_page(client, people["admin"])
    assert client.get(f"{API_LOG}&log_ip=%00").status_code == 200 and client.get("/settings/log/api/download?log_ip=%00").status_code == 200


def test_the_tab_offers_the_three_logs(client, world):
    people, _ids = world
    page = api_log_page(client, people["admin"])
    links = {a.attrs.get("href"): a.attrs.get("aria-current") for a in page.find("a", cls="chip")}
    assert links == {"/settings?section=log": None, API_LOG: "page", f"{API_LOG[:-3]}audit": None}
    application = page_of(client, "/settings?section=log")
    assert {a.attrs.get("href"): a.attrs.get("aria-current") for a in application.find("a", cls="chip")} == \
        {"/settings?section=log": "page", API_LOG: None, f"{API_LOG[:-3]}audit": None}


def test_the_api_log_shows_the_newest_requests_by_page(client, world):
    people, ids = world
    fill_log(client.app.state.database, ids)
    page = api_log_page(client, people["owner"])
    rows = log_rows(page)
    assert len(rows) == 25
    assert "GET /api/v1/workflows/25" in rows[0] and "Grafana" in rows[0] and "200" in rows[0]
    assert "10.0.0.5" in rows[0] and "12 ms" in rows[0] and "2026-11-20 08:25:00" in rows[0]
    assert "Page 1 of 2" in text_of(page.by_id("api-log"))
    assert [a.attrs.get("href") for a in page.find("a", rel="next")] == [API_LOG + "&log_page=2#api-log"]
    second = log_rows(page_of(client, API_LOG + "&log_page=2"))
    assert len(second) == 3 and "POST /api/v1/workflows" in second[1] and "403" in second[1]
    assert "Mia" in second[2] and "Mia's script" in second[2]


def test_the_api_log_filters_by_key_user_and_address(client, world):
    people, ids = world
    database = client.app.state.database
    fill_log(database, ids)
    page = api_log_page(client, people["admin"], f"&log_key={ids['key-backup']}")
    assert len(log_rows(page)) == 1 and "Backup" in log_rows(page)[0]
    form = page.by_id("log-key").inside("form")
    assert form.attrs.get("method") == "get" and form.attrs.get("action") == "/settings#api-log"
    mia = [row for row in log_rows(page_of(client, API_LOG + f"&log_user={people['mia'].id}"))]
    assert len(mia) == 1 and "Mia's script" in mia[0]
    service = log_rows(page_of(client, API_LOG + "&log_user=service&log_page=2"))
    assert all("Mia" not in row for row in service) and len(service) == 2
    by_address = log_rows(page_of(client, API_LOG + "&log_ip=192.168."))
    assert len(by_address) == 1 and "192.168.1.20" in by_address[0]
    assert len(log_rows(page_of(client, API_LOG + "&log_ip=10.0.0.9"))) == 1
    for query in ("&log_key=nonsense", "&log_key=", "&log_page=x", "&log_page=" + "9" * 5000, "&log_user=nobody",
                  "&log_user=" + "9" * 5000, "&log_ip=" + "1" * 500):
        assert page_of(client, API_LOG + query) is not None, query
    with database.session() as db:
        api_keys.revoke(db, db.get(User, people["owner"].id), ids["key-backup"])
    rows = log_rows(page_of(client, API_LOG + "&log_page=2"))
    assert "Backup" in rows[1] and "(revoked)" in rows[1]


def test_an_address_with_signs_of_its_own_stays_whole_in_the_links(client, world):
    """An IPv6 zone (%eth0) or an & typed into the filter was cut or read as another field by the next page's link."""
    people, ids = world
    typed = "fe80::1%eth0&log_key=9"
    with client.app.state.database.session() as db:
        grafana = db.get(ApiKey, ids["key-grafana"])
        for number in range(26):
            api_log.record(db, grafana, at=datetime(2026, 11, 20, 8, number, tzinfo=UTC), method="GET", path="/api/v1/me",
                           status=200, client_ip=typed, duration_ms=1)
    sign_in(client, people["admin"])
    page = Page(client.get("/settings", params={"section": "log", "log_kind": "api", "log_ip": typed}).text)
    links = [a.attrs["href"] for a in page.find("a") if "log_ip=" in a.attrs.get("href", "")]
    assert len(links) >= 2  # the next page and the download
    for link in links:
        asked = parse_qs(urlsplit(link).query)
        assert asked["log_ip"] == [typed] and "log_key" not in asked


def test_without_requests_the_api_log_says_so(client, world):
    people, ids = world
    assert "This log has no request yet." in text_of(api_log_page(client, people["owner"]).by_id("api-log"))
    page = page_of(client, API_LOG + f"&log_key={ids['key-grafana']}")
    assert "This log has no request with this key." in text_of(page.by_id("api-log"))


def test_the_download_has_every_matching_request(client, world):
    people, ids = world
    fill_log(client.app.state.database, ids)
    sign_in(client, people["admin"])
    response = client.get("/settings/log/api/download?log_user=service")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; charset=utf-8")
    assert 'attachment; filename="api-log.txt"' in response.headers["content-disposition"]
    lines = response.text.strip().splitlines()
    assert lines[0].split("\t")[:3] == ["time (UTC)", "status", "method"]
    assert len(lines) == 1 + 27 and "/api/v1/workflows/25" in lines[1]
    assert all("Mia" not in line for line in lines)


def test_members_see_no_api_log(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    assert client.get(API_LOG).status_code == 403
    assert client.get("/settings/log/api/download").status_code == 403


def test_settings_api_points_its_keys_here(client, world):
    people, ids = world
    sign_in(client, people["owner"])
    page = page_of(client, "/settings?section=api")
    assert page.by_id("usage") is None
    hrefs = [a.attrs.get("href") for a in page.find("a") if "log_key" in (a.attrs.get("href") or "")]
    assert f"/settings?section=log&log_kind=api&log_key={ids['key-grafana']}#api-log" in hrefs


@pytest.mark.parametrize("query", ["&log_key=1", "&log_user=service", "&log_ip=10."])
def test_the_filters_stay_chosen(client, world, query):
    people, _ids = world
    page = api_log_page(client, people["owner"], query)
    name, value = query[1:].split("=")
    field = page.find(None, name=name)[0]
    chosen = field.attrs.get("value") if field.tag == "input" else \
        [o.attrs.get("value") for o in page.find("option") if field in o.parents and "selected" in o.attrs][0]
    assert chosen == value
