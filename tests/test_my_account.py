# SPDX-License-Identifier: AGPL-3.0-or-later
"""My account: language, password, the /api/v1/me endpoints."""
from sqlalchemy import select

from flowyard import accounts, i18n
from flowyard.models import AuditEvent, User
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login

API = {"X-Flowyard": "1"}


SAME_AS_INSTANCE = "Same as the instance ({language})"


def test_account_page_shows_name_and_language_choice(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/account").text
    assert OWNER_EMAIL in page and 'value="cs"' in page


def test_without_an_instance_language_account_and_api_are_english(client, owner):
    """Nobody chose the instance's language (an owner made by manage.py create-owner, or set up
    before the choice existed): the pages are in English whatever the browser asks for, and My
    account and the API say English."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    for headers in ({"Accept-Language": "cs-CZ,cs;q=0.9"}, {}):
        page = client.get("/account", headers=headers).text
        assert '<html lang="en"' in page
        assert i18n.translate_with(SAME_AS_INSTANCE, "en", language="English") in page
        assert client.get("/api/v1/me", headers=headers).json()["effective_language"] == "en"


def test_a_chosen_instance_language_wins_on_the_account_page_and_in_the_api(client, owner):
    from flowyard import instance_settings

    with client.app.state.database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "en")
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    czech = {"Accept-Language": "cs"}
    page = client.get("/account", headers=czech).text
    assert '<html lang="en"' in page
    assert i18n.translate_with(SAME_AS_INSTANCE, "en", language="English") in page
    assert client.get("/api/v1/me", headers=czech).json()["effective_language"] == "en"


def test_unknown_language_rejected(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/account/language", data={"csrf_token": form_token(client, "/account"), "language": "xx"})
    assert response.status_code == 422


def test_language_change_audited(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    client.post("/account/language", data={"csrf_token": form_token(client, "/account"), "language": "cs"})
    with client.app.state.database.session() as session:
        event = session.scalars(select(AuditEvent).where(AuditEvent.action == "user.language_changed")).one()
    assert event.details == {"from": None, "to": "cs"}


def language_events(client) -> list[dict]:
    with client.app.state.database.session() as session:
        return list(session.scalars(select(AuditEvent.details).where(AuditEvent.action == "user.language_changed")
                                    .order_by(AuditEvent.id)))


def test_saving_the_same_language_again_records_nothing(client, owner):
    """The language card saved unchanged ("Same as the instance" pre-checked, or the language
    already chosen), and the API sending the stored language: no audit record."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/account")
    response = client.post("/account/language", data={"csrf_token": token, "language": ""})
    assert (response.status_code, response.headers["location"]) == (303, "/account?saved=language")
    assert language_events(client) == []
    for _ in range(2):
        client.post("/account/language", data={"csrf_token": token, "language": "cs"})
    client.put("/api/v1/me/language", json={"language": "cs"}, headers=API)
    assert language_events(client) == [{"from": None, "to": "cs"}]
    client.put("/api/v1/me/language", json={"language": None}, headers=API)
    client.post("/account/language", data={"csrf_token": token, "language": ""})
    assert language_events(client) == [{"from": None, "to": "cs"}, {"from": "cs", "to": None}]


def test_password_change_revokes_other_sessions(client, make_client, owner):
    other = make_client()
    login(other, OWNER_EMAIL, OWNER_PASSWORD)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/account/password", data={"csrf_token": form_token(client, "/account"),
                                                      "current_password": OWNER_PASSWORD,
                                                      "new_password": "brand-new-password"})
    assert response.status_code == 303
    assert client.get("/account").status_code == 200        # this session stays
    assert other.get("/account").status_code == 303         # the other one is gone
    with client.app.state.database.session() as session:
        stored = session.scalar(select(User.password_hash))
        actions = list(session.scalars(select(AuditEvent.action)))
    assert accounts.verify_password("brand-new-password", stored)
    assert "user.password_changed" in actions


def test_password_change_needs_current_password(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/account/password", data={"csrf_token": form_token(client, "/account"),
                                                      "current_password": "wrong", "new_password": "brand-new-password"})
    assert response.status_code == 422
    assert i18n.translate("The current password is not right.", "en") in response.text


def test_api_me_and_language(client, owner):
    assert client.get("/api/v1/me").status_code == 401
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    me = client.get("/api/v1/me").json()
    assert me == {"id": owner[0].id, "email": OWNER_EMAIL, "name": "Olivia", "instance_role": "admin",
                  "language": None, "effective_language": "en", "theme": None, "effective_theme": "dark"}
    assert client.put("/api/v1/me/language", json={"language": "cs"}, headers=API).json()["effective_language"] == "cs"
    assert client.put("/api/v1/me/language", json={"language": "xx"}, headers=API).status_code == 422
    assert client.put("/api/v1/me/language", json={"language": None}, headers=API).json()["language"] is None


def test_current_password_guessing_is_throttled(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/account")
    for _ in range(5):
        client.post("/account/password", data={"csrf_token": token, "current_password": "guess",
                                                "new_password": "brand-new-password"})
    response = client.post("/account/password", data={"csrf_token": token, "current_password": OWNER_PASSWORD,
                                                      "new_password": "brand-new-password"})
    assert response.status_code == 429
    assert i18n.translate("Too many attempts. Try again later.", "en") in response.text


def test_right_current_password_does_not_wipe_failed_sign_ins(client, owner):
    """The right current password takes back only its own attempt: typing it again and again
    must not clear this client's failed sign-ins at other accounts."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    throttle = client.app.state.throttle
    for i in range(19):
        throttle.failed("testclient", f"user{i}@example.com")
    response = client.post("/account/password", data={"csrf_token": form_token(client, "/account"),
                                                      "current_password": OWNER_PASSWORD, "new_password": "short"})
    assert response.status_code == 422
    throttle.failed("testclient", "user19@example.com")
    assert not throttle.allowed("testclient", "fresh@example.com")


# --- signing out everywhere else (the owner, 13. 12., after the audit of 12. 12.) -------------------------------------

def _other_sessions(client, user_id, count):
    from datetime import timedelta

    from flowyard import web_sessions

    with client.app.state.database.session() as db:
        return [web_sessions.create_session(db, db.get(User, user_id), max_age=timedelta(hours=1), ip=None,
                                            user_agent=None) for _ in range(count)]


def test_one_signs_out_everywhere_else_and_stays_signed_in_here(client, owner):
    """Sign out (in the side panel) ends this browser's session only: one signed in on a phone or somebody else's
    computer stayed signed in there for days, and only a new password ended it. My account says how many other
    sign-ins there are and ends them."""
    from flowyard import web_sessions

    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = client.get("/account").text
    assert 'action="/account/sessions/end-others"' not in page  # nothing else to end
    others = _other_sessions(client, owner[0].id, 2)
    page = client.get("/account").text
    assert 'action="/account/sessions/end-others"' in page and "Your account has 2 other sign-ins." in page
    assert client.post("/account/sessions/end-others").status_code == 403  # no token: not from the page
    answer = client.post("/account/sessions/end-others", data={"csrf_token": form_token(client, "/account")})
    assert answer.status_code == 303 and answer.headers["location"] == "/account?saved=other_sessions_ended"
    with client.app.state.database.session() as db:
        assert [web_sessions.resolve(db, token) for token in others] == [None, None]
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "user.sessions_revoked"))
        assert event.actor_id == owner[0].id and event.details == {"sessions_ended": 2}
    page = client.get("/account?saved=other_sessions_ended")
    assert page.status_code == 200 and "Signed out everywhere else." in page.text  # still signed in here
    assert 'action="/account/sessions/end-others"' not in page.text


def test_ending_one_s_other_sessions_touches_nobody_else_s(client, owner):
    from flowyard import web_sessions
    from tests._world import add_user

    with client.app.state.database.session() as db:
        other = add_user(db, "Other", "member").id
    theirs = _other_sessions(client, other, 1)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    _other_sessions(client, owner[0].id, 1)
    client.post("/account/sessions/end-others", data={"csrf_token": form_token(client, "/account")})
    with client.app.state.database.session() as db:
        assert web_sessions.resolve(db, theirs[0]) is not None


def test_a_sign_in_that_ran_out_is_not_counted_as_ended(client, owner):
    """Code review: the page counted the sign-ins still good, the button every row: one that had run out meanwhile was
    said to be ended, and written to the audit log."""
    from datetime import timedelta

    from flowyard import web_sessions
    from flowyard.models import UserSession, utcnow

    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    old = _other_sessions(client, owner[0].id, 1)
    with client.app.state.database.session() as db:
        row = db.scalar(select(UserSession).where(UserSession.token_hash == web_sessions._hash(old[0])))
        row.expires_at = utcnow() - timedelta(minutes=1)
    answer = client.post("/account/sessions/end-others", data={"csrf_token": form_token(client, "/account")})
    assert answer.headers["location"] == "/account?saved=nothing_changed"
    with client.app.state.database.session() as db:
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "user.sessions_revoked")) is None
