# SPDX-License-Identifier: AGPL-3.0-or-later
"""Setup of the first owner, sign-in and sign-out pages."""
from sqlalchemy import func, select

from flowyard import i18n, instance_settings
from flowyard.models import AuditEvent, User, UserSession
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login


def test_root_redirects_to_setup_then_login(client):
    assert client.get("/").headers["location"] == "/setup"
    response = client.post("/setup", data={"csrf_token": form_token(client, "/setup"), "email": "Ann@Example.com",
                                           "name": "Ann", "password": "ann-password-1"})
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert client.get("/").status_code == 200  # signed in right away
    client.cookies.clear()
    assert client.get("/").headers["location"] == "/login"


def test_setup_only_once(client, owner):
    assert client.get("/setup").status_code == 404
    # A second submit of the form (double click) arrives after the owner exists: sign in instead.
    # It carries a real pre-session token; the setup page is gone, the sign-in page hands out the same kind.
    form = {"csrf_token": form_token(client, "/login"), "email": "b@example.com", "name": "B",
            "password": "b-password-1"}
    response = client.post("/setup", data=form)
    assert (response.status_code, response.headers.get("location")) == (303, "/login")
    # The CSRF check is a dependency and runs first: a forged form is refused, setup done or not.
    assert client.post("/setup", data={**form, "csrf_token": "x"}).status_code == 403
    with client.app.state.database.session() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 1


def test_setup_lost_race_sends_to_login(client, owner, monkeypatch):
    """The request still saw no owner, but another request created one before it could save."""
    from flowyard import accounts

    monkeypatch.setattr(accounts, "needs_setup", lambda db: True)
    response = client.post("/setup", data={"csrf_token": form_token(client, "/setup"), "email": "b@example.com",
                                           "name": "B", "password": "b-password-1"})
    assert (response.status_code, response.headers.get("location")) == (303, "/login")
    with client.app.state.database.session() as session:
        assert session.scalar(select(User.email)) == OWNER_EMAIL


def test_setup_shows_problems(client):
    response = client.post("/setup", data={"csrf_token": form_token(client, "/setup"), "email": "nope",
                                           "name": "", "password": "short"})
    assert response.status_code == 422
    assert i18n.translate("Enter a valid email address.", "en") in response.text


def test_login_sets_cookie_flags(client, owner):
    response = login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    cookie = response.headers["set-cookie"].lower()
    assert "flowyard_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "secure" not in cookie


def test_login_cookie_secure_with_https_public_url(make_client):
    from flowyard import accounts

    # Secure cookies travel only over HTTPS, so this browser talks https:// like a real deployment.
    client = make_client(cookie_secure=True, base_url="https://testserver")
    with client.app.state.database.session() as session:
        accounts.create_first_admin(session, email=OWNER_EMAIL, name="O", password=OWNER_PASSWORD, language=None)
    response = login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert "secure" in response.headers["set-cookie"].lower()


def test_login_wrong_password_and_unknown_email_same_message(client, owner):
    message = i18n.translate("Wrong email or password.", "en")
    wrong = login(client, OWNER_EMAIL, "not-the-password")
    unknown = login(client, "nobody@example.com", "not-the-password")
    assert wrong.status_code == unknown.status_code == 401
    assert message in wrong.text and message in unknown.text


def test_login_throttled_message(client, owner):
    for _ in range(5):  # each wrong password counts once: the fifth is still just wrong
        assert login(client, OWNER_EMAIL, "not-the-password").status_code == 401
    response = login(client, OWNER_EMAIL, "not-the-password")
    assert response.status_code == 429
    assert i18n.translate("Too many attempts. Try again later.", "en") in response.text
    assert login(client, OWNER_EMAIL, OWNER_PASSWORD).status_code == 429
    with client.app.state.database.session() as session:
        actions = list(session.scalars(select(AuditEvent.action).where(AuditEvent.action.like("user.login%"))
                                       .order_by(AuditEvent.id)))
    assert actions == ["user.login_failed"] * 5 + ["user.login_throttled"] * 2


def test_login_next_open_redirect_blocked(client, owner):
    assert login(client, OWNER_EMAIL, OWNER_PASSWORD, "//evil.example").headers["location"] == "/"
    client.cookies.clear()
    assert login(client, OWNER_EMAIL, OWNER_PASSWORD, "https://evil.example").headers["location"] == "/"
    client.cookies.clear()
    assert login(client, OWNER_EMAIL, OWNER_PASSWORD, "/account").headers["location"] == "/account"


def test_signing_in_again_ends_the_previous_session(client, owner):
    user, password = owner
    # Taken before the first sign-in: the sign-in page redirects a signed-in browser away.
    form = {"csrf_token": form_token(client, "/login"), "email": OWNER_EMAIL, "password": password}
    assert client.post("/login", data=form).status_code == 303
    first = client.cookies.get("flowyard_session")
    assert client.post("/login", data=form).status_code == 303  # the same browser signs in again
    assert client.cookies.get("flowyard_session") != first
    with client.app.state.database.session() as session:
        sessions = session.scalars(select(UserSession.id).where(UserSession.user_id == user.id)).all()
    assert len(sessions) == 1
    client.cookies.set("flowyard_session", first)  # the old cookie is worthless now
    assert client.get("/").headers["location"] == "/login"


def test_page_needing_login_sends_back_after_sign_in(client, owner):
    assert client.get("/account").headers["location"] == "/login?next=/account"


def test_logout_revokes_server_session(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = client.cookies.get("flowyard_session")
    response = client.post("/logout", data={"csrf_token": form_token(client, "/")})
    assert (response.status_code, response.headers["location"]) == (303, "/login")
    client.cookies.set("flowyard_session", token)  # the old cookie is worthless now
    assert client.get("/").headers["location"] == "/login"


def test_logout_ends_the_session_even_when_it_could_not_be_looked_up(client, owner, monkeypatch):
    """Any database error while the session is looked up leaves the request anonymous. Signing
    out must still end the session on the server, not only drop the cookie: a copied cookie
    would go on working until the session expires."""
    from sqlalchemy.exc import OperationalError

    from flowyard import web_sessions

    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = client.cookies.get("flowyard_session")
    looked_up = web_sessions.resolve

    def lookup_fails(*_args, **_kwargs):
        raise OperationalError("SELECT user_sessions", None, Exception("database is locked"))

    monkeypatch.setattr(web_sessions, "resolve", lookup_fails)
    response = client.post("/logout")  # anonymous at this moment: no CSRF token to check
    assert (response.status_code, response.headers["location"]) == (303, "/login")
    assert 'flowyard_session=""' in response.headers["set-cookie"]
    monkeypatch.setattr(web_sessions, "resolve", looked_up)
    client.cookies.set("flowyard_session", token)  # the copied cookie is worthless now
    assert client.get("/").headers.get("location") == "/login"


def test_logout_audit_event_names_the_user_as_actor(client, owner):
    from flowyard.models import AuditEvent

    user, password = owner
    login(client, OWNER_EMAIL, password)
    client.post("/logout", data={"csrf_token": form_token(client, "/")})
    with client.app.state.database.session() as session:
        event = session.scalar(select(AuditEvent).where(AuditEvent.action == "user.logout"))
    assert (event.actor_id, event.actor_email) == (user.id, OWNER_EMAIL)


def test_forms_require_csrf(client, owner):
    assert client.post("/login", data={"email": OWNER_EMAIL, "password": OWNER_PASSWORD}).status_code == 403
    assert client.post("/login", data={"csrf_token": "forged", "email": OWNER_EMAIL,
                                       "password": OWNER_PASSWORD}).status_code == 403
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert client.post("/logout", data={"csrf_token": "forged"}).status_code == 403
    assert client.post("/account/language", data={"language": "cs"}).status_code == 403


def test_signed_out_form_posts_need_no_token(client, owner):
    # Without a session cookie a request carries no power: sign-out only clears the cookie and a
    # page that needs a user sends to sign-in; neither is a CSRF refusal.
    assert client.post("/logout").headers["location"] == "/login"
    response = client.post("/account/language", data={"language": "cs"})
    assert (response.status_code, response.headers["location"]) == (303, "/login?next=/account/language")


def test_czech_ui(client, owner):
    with client.app.state.database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
    assert i18n.translate("Sign in", "cs") in client.get("/login").text
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/account")
    client.post("/account/language", data={"csrf_token": token, "language": "en"})
    assert '<html lang="en"' in client.get("/").text
    client.post("/account/language", data={"csrf_token": token, "language": ""})
    page = client.get("/").text
    assert '<html lang="cs"' in page and i18n.translate("Sign out", "cs") in page


def test_very_long_email_is_a_wrong_login_not_a_crash(client, owner):
    response = login(client, "a" * 400 + "@example.com", "not-the-password")
    assert response.status_code == 401
    throttle = client.app.state.throttle
    assert max(len(key) for key in throttle.by_email._hits) <= 320 + len("local:")  # the source's prefix (S7)


def test_failed_login_does_not_store_a_typed_password(client, owner):
    from flowyard.models import AuditEvent

    login(client, "Sup3r-Secret-Passw0rd", "whatever")
    with client.app.state.database.session() as session:
        stored = [(e.actor_email, repr(e.details)) for e in session.scalars(select(AuditEvent))]
    assert stored and "sup3r-secret-passw0rd" not in repr(stored).lower()


def test_non_ascii_csrf_token_is_refused_not_crashing(client, owner):
    form_token(client, "/login")  # the browser holds a flowyard_csrf cookie, so the token is compared
    response = client.post("/login", data={"csrf_token": "žluťoučký", "email": OWNER_EMAIL,
                                           "password": OWNER_PASSWORD})
    assert response.status_code == 403


def test_setup_refused_from_unknown_host_name(client):
    response = client.get("/setup", headers={"Host": "rebind.attacker.example"})
    assert response.status_code == 400
    # With a valid token (the CSRF dependency runs first and would answer 403) the host check refuses.
    assert client.post("/setup", headers={"Host": "rebind.attacker.example"},
                       data={"csrf_token": form_token(client, "/setup"), "email": "a@example.com", "name": "A",
                             "password": "a-password-1"}).status_code == 400


def test_setup_allowed_from_ip_localhost_and_configured_names(make_client):
    for host in ("127.0.0.1:8460", "192.168.1.20", "[::1]:8460", "localhost:8460"):
        assert make_client().get("/setup", headers={"Host": host}).status_code == 200, host
    public = make_client(public_origin="https://flow.example.com")
    assert public.get("/setup", headers={"Host": "flow.example.com"}).status_code == 200
    listed = make_client(allowed_hosts=("nas.home.arpa",))
    assert listed.get("/setup", headers={"Host": "nas.home.arpa:8460"}).status_code == 200


def test_host_check_ends_once_an_owner_exists(client, owner):
    assert client.get("/login", headers={"Host": "any-name.example"}).status_code == 200


def test_cookies_secure_behind_trusted_https_proxy(make_client):
    import re

    from flowyard import accounts

    client = make_client(address="10.0.0.5", trusted_proxies=("10.0.0.0/8",))
    with client.app.state.database.session() as session:
        accounts.create_first_admin(session, email=OWNER_EMAIL, name="O", password=OWNER_PASSWORD, language=None)
    proxied = {"X-Forwarded-Proto": "https"}
    page = client.get("/login", headers=proxied)
    assert "secure" in page.headers["set-cookie"].lower()   # the CSRF cookie
    csrf_cookie = re.search(r"flowyard_csrf=([^;]+)", page.headers["set-cookie"]).group(1)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    # This test client speaks http:// and would not send a Secure cookie back; a browser at
    # https:// would, so the cookie is passed on by hand.
    response = client.post("/login", data={"csrf_token": token, "email": OWNER_EMAIL, "password": OWNER_PASSWORD},
                           headers={**proxied, "Cookie": f"__Host-flowyard_csrf={csrf_cookie}"})
    assert response.status_code == 303
    assert "secure" in response.headers["set-cookie"].lower()  # the session cookie


def test_plain_http_cookies_are_not_secure(client, owner):
    assert "secure" not in login(client, OWNER_EMAIL, OWNER_PASSWORD).headers["set-cookie"].lower()


def test_control_characters_in_email_are_a_wrong_login(client, owner):
    for email in ("a\x00b@example.com", "owner@example.com\x00", "own\ter@example.com"):
        assert login(client, email, "not-the-password").status_code == 401, repr(email)


def test_setup_refuses_control_characters(client):
    response = client.post("/setup", data={"csrf_token": form_token(client, "/setup"), "email": "o@example.com",
                                           "name": "Olivia\x00", "password": "owner-password-1"})
    assert response.status_code == 422
    response = client.post("/setup", data={"csrf_token": form_token(client, "/setup"),
                                           "email": "o\x00@example.com", "name": "Olivia",
                                           "password": "owner-password-1"})
    assert response.status_code == 422


def test_setup_says_which_database_it_uses(client):
    """Review of plan 27, finding 7 (the owner, 30. 11.: no code; the database shown where the first account is made,
    and agreeing to it is the admin's): the database by name, never its password."""
    import sqlalchemy

    url = sqlalchemy.make_url(client.app.state.settings.database_url)
    page = client.get("/setup").text
    expected = (f"SQLite in {url.database}" if url.get_backend_name() == "sqlite"
                else f"PostgreSQL {url.database} at {url.host}:{url.port or 5432}")
    assert "data-setup-database" in page and expected in page
    assert not url.password or url.password not in page


def test_the_first_account_page_goes_back_to_the_choice(make_client):
    """The owner, 30. 11.: while no account exists, the admin may go back to the choice of the database (one chosen
    on the page, never one the variable sets)."""
    asked = []
    client = make_client(database_from="choice")
    client.app.state.choose_again = lambda: asked.append(True)
    page = client.get("/setup").text
    assert "data-choose-again" in page and "Choose another database" in page
    answer = client.post("/setup/database", data={"csrf_token": form_token(client, "/setup")})
    assert answer.status_code == 200 and asked == [True] and 'http-equiv="refresh"' in answer.text


def test_no_going_back_once_an_account_exists(make_client, owner):
    asked = []
    chosen = make_client(database_from="choice")
    chosen.app.state.choose_again = lambda: asked.append(True)
    assert chosen.post("/setup/database", data={"csrf_token": form_token(chosen, "/login")}).status_code == 303
    assert asked == []


def test_no_going_back_when_the_variable_sets_the_database(make_client):
    asked = []
    client = make_client()  # database_from "variable"
    client.app.state.choose_again = lambda: asked.append(True)
    assert "data-choose-again" not in client.get("/setup").text
    assert client.post("/setup/database", data={"csrf_token": form_token(client, "/setup")}).status_code == 404
    assert asked == []
