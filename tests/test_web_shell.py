# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web application shell: security headers, API guard, errors, language, health."""
import pytest

from flowyard import i18n, instance_settings
from flowyard.models import User
from flowyard.web import status
from tests.conftest import sign_in_cookie

CSP = ("default-src 'self'; object-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
HSTS = "max-age=31536000"
API = {"X-Flowyard": "1"}


def test_security_headers_on_html_and_json(client):
    for response in (client.get("/healthz"), client.get("/no-such-page")):
        assert response.headers["content-security-policy"] == CSP
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "same-origin"
        assert response.headers["x-frame-options"] == "DENY"


def test_every_answer_has_permissions_policy_and_object_src(client):
    answers = (client.get("/healthz"), client.get("/no-such-page"), client.get("/"),
               client.get("/static/css/app.css"), client.post("/api/v1/nothing", json={}))
    assert [response.status_code for response in answers] == [200, 404, 303, 200, 403]
    for response in answers:
        assert response.headers["permissions-policy"] == PERMISSIONS_POLICY
        assert response.headers["content-security-policy"].startswith("default-src 'self'; object-src 'none'; ")


def test_hsts_only_over_https(make_client):
    assert make_client(base_url="https://testserver").get("/healthz").headers["strict-transport-security"] == HSTS
    assert "strict-transport-security" not in make_client().get("/healthz").headers
    forwarded = {"X-Forwarded-Proto": "https"}
    trusted = make_client(address="10.0.0.5", trusted_proxies=("10.0.0.0/8",))
    assert trusted.get("/healthz", headers=forwarded).headers["strict-transport-security"] == HSTS
    stranger = make_client(address="192.0.2.9", trusted_proxies=("10.0.0.0/8",))
    assert "strict-transport-security" not in stranger.get("/healthz", headers=forwarded).headers


def test_signed_in_pages_are_not_cached(client, owner):
    login_page = client.get("/login")
    assert login_page.status_code == 200
    # a form before sign-in is not kept either since the audit of 5. 12. (the password link's page holds its token)
    assert login_page.headers.get("cache-control") == "no-store"
    sign_in_cookie(client, owner[0].id)
    account = client.get("/account")
    assert account.status_code == 200 and account.headers["cache-control"] == "no-store"
    style = client.get("/static/css/app.css")
    assert style.status_code == 200
    assert "no-store" not in style.headers.get("cache-control", "")


def test_no_public_api_docs(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_body_limit_413(client):
    response = client.post("/api/v1/nothing", content=b"x" * (2 * 1024 * 1024 + 1),
                           headers={**API, "Content-Type": "application/json"})
    assert response.status_code == 413


def test_api_write_requires_flowyard_header(client):
    assert client.post("/api/v1/nothing", json={}).json() == {"error": "forbidden"}
    assert client.post("/api/v1/nothing", json={}, headers=API).status_code == 404  # guard passed


def test_api_write_requires_json(client):
    response = client.post("/api/v1/nothing", content=b"a=1", headers={**API, "Content-Type": "text/plain"})
    assert response.status_code == 415


def test_write_rejects_foreign_origin(client):
    evil = {**API, "Origin": "https://evil.example"}
    assert client.post("/api/v1/nothing", json={}, headers=evil).status_code == 403
    assert client.post("/login", data={}, headers={"Origin": "https://evil.example"}).status_code == 403
    same = {**API, "Origin": "http://testserver"}
    assert client.post("/api/v1/nothing", json={}, headers=same).status_code == 404


def test_write_behind_trusted_proxy(make_client):
    headers = {**API, "X-Forwarded-Proto": "https", "X-Forwarded-Host": "flow.example.com",
               "Origin": "https://flow.example.com"}
    trusted = make_client(address="10.0.0.5", trusted_proxies=("10.0.0.0/8",))
    assert trusted.post("/api/v1/nothing", json={}, headers=headers).status_code == 404
    stranger = make_client(address="192.0.2.9", trusted_proxies=("10.0.0.0/8",))
    assert stranger.post("/api/v1/nothing", json={}, headers=headers).status_code == 403


def test_public_url_origin_accepted(make_client):
    client = make_client(public_origin="https://flow.example.com")
    headers = {**API, "Origin": "https://flow.example.com"}
    assert client.post("/api/v1/nothing", json={}, headers=headers).status_code == 404


def test_404_html_vs_json(client):
    page = client.get("/no-such-page")
    assert page.status_code == 404 and page.headers["content-type"].startswith("text/html")
    assert i18n.translate("Page not found", "en") in page.text
    api = client.get("/api/v1/no-such-thing")
    assert (api.status_code, api.json()) == (404, {"error": "not_found"})


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok", "database": "ok", "started": status.STARTED_AT}


def test_healthz_reports_database_down(client, monkeypatch):
    def broken():
        raise RuntimeError("database down")

    monkeypatch.setattr(client.app.state.database, "session", broken)
    response = client.get("/healthz")
    assert (response.status_code, response.json()) == (503, {"status": "error", "database": "error",
                                                             "started": status.STARTED_AT})


def _set_default_language(client, code):
    with client.app.state.database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, code)


def _set_user_language(client, user_id, code):
    with client.app.state.database.session() as session:
        session.get(User, user_id).language = code


@pytest.mark.parametrize(("instance", "personal", "expected"), [
    ("en", "cs", "cs"), ("cs", None, "cs"), ("cs", "en", "en"), (None, None, "en"),
])
def test_language_resolution_order(client, owner, instance, personal, expected):
    if instance:
        _set_default_language(client, instance)
    _set_user_language(client, owner[0].id, personal)
    sign_in_cookie(client, owner[0].id)
    page = client.get("/no-such-page")
    assert f'<html lang="{expected}"' in page.text
    assert i18n.translate("Page not found", expected) in page.text


def test_anonymous_page_uses_instance_default(client):
    _set_default_language(client, "cs")
    assert '<html lang="cs"' in client.get("/no-such-page").text


def test_garbage_forwarded_for_is_not_believed(make_client):
    client = make_client(address="10.0.0.5", trusted_proxies=("10.0.0.0/8",))
    seen = {}

    from fastapi import Request

    def peek(request: Request):
        from flowyard.web.base import client_ip

        seen["ip"] = client_ip(request)
        return {}

    client.app.add_api_route("/api/v1/peek", peek)
    client.get("/api/v1/peek", headers={"X-Forwarded-For": "x" * 100 + ", 203.0.113.7"})
    assert seen["ip"] == "203.0.113.7"
    client.get("/api/v1/peek", headers={"X-Forwarded-For": "203.0.113.7, not-an-address"})
    assert seen["ip"] == "10.0.0.5"  # the chain breaks at garbage: keep the proxy's own address


def _boom():
    raise RuntimeError("unexpected")


def test_server_error_page_has_headers_and_language(client):
    with client.app.state.database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
    client.app.add_api_route("/boom", _boom)
    client.app.add_api_route("/api/v1/boom", _boom)
    page = client.get("/boom")
    assert page.status_code == 500
    assert page.headers["content-security-policy"] == CSP
    assert i18n.translate("Something went wrong", "cs") in page.text
    api = client.get("/api/v1/boom")
    assert (api.status_code, api.json()) == (500, {"error": "server_error"})


def test_foreign_origin_on_a_page_form_explains_and_logs(client, caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="flowyard.web"):
        response = client.post("/login", data={}, headers={"Origin": "https://flow.example.com"})
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    assert "FLOWYARD_PUBLIC_URL" in response.text
    assert "https://flow.example.com" in caplog.text and "testserver" in caplog.text


def test_app_refuses_a_different_encryption_key_while_a_secret_is_stored(make_client):
    from cryptography.fernet import Fernet

    first = make_client()
    with first.app.state.database.session() as session:
        instance_settings.set_secret(session, "smtp_password", "hunter2-long", first.app.state.secret_box)
    with pytest.raises(instance_settings.EncryptionKeyChanged):
        make_client(encryption_key=Fernet.generate_key().decode())


def test_app_checks_the_encryption_key_before_migrating(make_client, monkeypatch):
    from cryptography.fernet import Fernet

    from flowyard import dbmigrate

    first = make_client()
    with first.app.state.database.session() as session:
        instance_settings.set_secret(session, "smtp_password", "hunter2-long", first.app.state.secret_box)
    migrations = []
    real = dbmigrate.upgrade_to_head
    # the migration as the app asks for it (a database at the head is then left as it is: the owner, 7. 12.)
    monkeypatch.setattr(dbmigrate, "upgrade_to_head", lambda url: migrations.append("head") or real(url))
    with pytest.raises(instance_settings.EncryptionKeyChanged):
        make_client(encryption_key=Fernet.generate_key().decode())
    assert migrations == []
    make_client()  # the right key: checked, then migrated
    assert migrations == ["head"]


def test_app_adopts_a_different_encryption_key_when_nothing_is_encrypted(make_client):
    from cryptography.fernet import Fernet

    from flowyard.secret_box import SecretBox

    make_client()
    new_key = Fernet.generate_key().decode()
    second = make_client(encryption_key=new_key)
    with second.app.state.database.session() as session:
        recorded = instance_settings.get(session, instance_settings.ENCRYPTION_KEY_ID_KEY)
    assert recorded == SecretBox.key_id(new_key)
    assert second.get("/healthz").status_code == 200


def test_the_middleware_s_error_pages_are_drawn_off_the_event_loop(client, owner, monkeypatch):
    """Left from the overview plan: the guard's 403 page and the session middleware's 500 page drew
    the side panel, with its database reads, inside the event loop - every other request waited."""
    import asyncio

    from flowyard.web import base

    drawn = []
    real = base.render

    def render(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            drawn.append("event loop")
        except RuntimeError:
            drawn.append("thread")
        return real(*args, **kwargs)

    monkeypatch.setattr(base, "render", render)
    sign_in_cookie(client, owner[0].id)
    assert client.post("/account/language", data={}, headers={"Origin": "https://evil.example"}).status_code == 403
    client.app.add_api_route("/boom", _boom)
    assert client.get("/boom").status_code == 500
    assert drawn == ["thread", "thread"]


@pytest.mark.parametrize("path", ["/static/css/app.css", "/static/css/glass.css", "/static/js/app.js",
                                  "/static/favicon.svg"])
def test_the_pages_own_files_are_asked_again_after_an_update(client, path):
    """The owner, 5. 12.: after an update the browser kept the old style sheets (the new look showed only in a
    private window). Files of the pages keep their names across versions, so the browser asks again each time
    (no-cache: a 304 when nothing changed); the editor's bundle carries its content's hash in its name and fonts
    change name with the font, so they stay cacheable."""
    answer = client.get(path)
    assert answer.status_code == 200 and answer.headers.get("cache-control") == "no-cache"
    again = client.get(path, headers={"If-None-Match": answer.headers["etag"]})
    assert again.status_code == 304
    assert "no-cache" not in client.get("/static/fonts/outfit/outfit-latin.woff2").headers.get("cache-control", "")



def test_the_pages_link_their_files_by_version_kept_long(client):
    """The owner, 5. 12. (plan 52): a page links its style sheets and scripts with their version (?v=, the start of
    their content's hash); such an address is kept long, the new one comes with an update."""
    import re

    from flowyard.web.base import asset
    page = client.get("/setup").text  # no account yet: the setup page, on the base page as every other
    links = re.findall(r'(?:href|src)="(/static/(?:css|js)/[^"]+)"', page)
    assert links and all(re.fullmatch(r"/static/(css|js)/[a-z0-9-]+\.(css|js)\?v=[0-9a-f]{12}", link) for link in links)
    assert asset("/static/css/app.css") in links
    kept = client.get(asset("/static/css/app.css"))
    assert kept.status_code == 200 and kept.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_only_a_version_keeps_a_file_long_and_the_editor_s_built_files_are_kept(client):
    """Review of plans 51-54, M9: "v=" anywhere in the query (?nov=1) is no version; the editor's built files carry
    their content's hash in their names (Vite), so they are kept long too."""
    from pathlib import Path

    import flowyard

    assert client.get("/static/css/app.css?nov=1").headers["cache-control"] == "no-cache"
    assert client.get("/static/css/app.css?x=1&v=").headers["cache-control"] == "no-cache"
    built = next((Path(flowyard.__file__).parent / "static" / "editor" / "assets").glob("main-*.js"), None)
    if built is None:
        pytest.skip("the editor is not built here")
    answer = client.get(f"/static/editor/assets/{built.name}")
    assert answer.status_code == 200 and answer.headers["cache-control"] == "public, max-age=31536000, immutable"
