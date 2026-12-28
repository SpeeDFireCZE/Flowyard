# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit of 24. 12. 2026, area A1: signing in while the directory, the provider, the account or the way itself changes
or does not answer, and what a stranger at the sign-in page can hold or learn."""
import concurrent.futures
import contextlib
import json
import re
import socket
import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from starlette.testclient import TestClient

from flowyard import accounts, groups, instance_settings, mail, password_links, users_admin
from flowyard.auth import ldap, oidc
from flowyard.auth import settings as sign_in
from flowyard.login_throttle import LoginThrottle
from flowyard.models import ApiKey, AuditEvent, GroupMember, OidcProvider, User, UserSession, utcnow
from flowyard.notifications import channels, events
from flowyard.projects import Invalid
from tests._live import served
from tests._speed import slower
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, sign_in_cookie
from tests.fake_idp import CLIENT_ID, CLIENT_SECRET, ISSUER, FakeIdP, query
from tests.fake_ldap import INSUFFICIENT_RIGHTS, Directory, parts, person, result, serving, turn_on

ORIGIN = "https://flowyard.example.com"
JAN = "uid=jan,ou=people,dc=x"


@pytest.fixture(autouse=True)
def nothing_remembered():
    ldap._silent.clear()
    oidc._cache.clear()
    yield
    ldap._silent.clear()
    oidc._cache.clear()


@pytest.fixture
def quiet(client):
    """As a browser sees it: the 500 page, not the exception."""
    return TestClient(client.app, raise_server_exceptions=False, follow_redirects=False)


def try_as(client, name, password, **more):
    client.cookies.clear()
    form = {"csrf_token": form_token(client, "/login"), "email": name, "password": password, "next": "/", **more}
    return client.post("/login", data=form)


def answering(said: bytes | None) -> str:
    """The address of a server that answers every connection with `said` and hangs up; None: takes it and is silent."""
    listening = socket.create_server(("127.0.0.1", 0), backlog=200)

    def serve(connection):
        with connection, contextlib.suppress(OSError):
            connection.recv(4096)
            if said is None:
                time.sleep(30)
            else:
                connection.sendall(said)
                connection.shutdown(socket.SHUT_WR)
                connection.recv(4096)

    def accept():
        while True:
            threading.Thread(target=serve, args=(listening.accept()[0],), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return f"127.0.0.1:{listening.getsockname()[1]}"


# --- the directory does not answer, or answers oddly ---------------------------------------------------------------------------

@pytest.mark.parametrize("said", [b"HTTP/1.1 400 Bad Request\r\ncontent-length: 0\r\n\r\n", bytes.fromhex("1503030002020a"), b"0\x05\x02"])
@pytest.mark.parametrize("security", ["none", "starttls"])
def test_what_answers_no_ldap_is_a_directory_that_does_not_answer(quiet, owner, said, security):
    """A web server on that port, a TLS alert, an answer cut short: every sign-in was a 500, the local admin's too, and
    no way led back to the settings."""
    turn_on(quiet.app, owner[0].id, f"ldap://{answering(said)}", security=security)
    assert try_as(quiet, "jan", "whatever-1").status_code == 401
    assert try_as(quiet, OWNER_EMAIL, OWNER_PASSWORD).status_code == 303
    token = re.search(r'name="csrf_token" value="([^"]+)"', quiet.get("/settings?section=sign-in").text)[1]
    tested = quiet.post("/settings/sign-in/ldap/test", data={"csrf_token": token, "username": "jan"})
    assert tested.status_code == 200 and "cannot talk to the LDAP server" in tested.text


@pytest.mark.parametrize("url", ["ldap://dc..example.com", "ldap://.example.com", "ldap://" + "a" * 64 + ".example.com",
                                 "ldap://[fe80::1%25eth0]", "ldap://[::1", "ldap://dc.example.com:99999"])
def test_an_address_no_socket_takes_is_refused_by_the_settings(client, owner, url):
    with pytest.raises(Invalid) as refused:
        turn_on(client.app, owner[0].id, url)
    assert [problem.field for problem in refused.value.problems] == ["server_url"]


def test_an_outage_locks_nobody_out(client, owner):
    """Twenty tries nobody could check blocked the whole office for a quarter of an hour, the local admin too, and went on
    once the directory was back."""
    people = {f"uid=p{n},ou=people,dc=x": person(f"p{n}") for n in range(11)}
    with serving(client.app, owner[0].id, people) as directory:
        there = directory.url
    turn_on(client.app, owner[0].id, "ldap://127.0.0.1:1")
    assert {try_as(client, f"p{n}", f"p{n}-password").status_code for n in range(10) for _ in range(3)} == {401}
    assert try_as(client, OWNER_EMAIL, OWNER_PASSWORD).status_code == 303
    with serving(client.app, owner[0].id, people):
        assert there and try_as(client, "p10", "p10-password").status_code == 303


def test_a_silent_directory_is_asked_once(client, owner, monkeypatch):
    """Everybody who signed in waited five seconds, a local account ten; one address held all the threads."""
    monkeypatch.setattr(ldap, "TIMEOUT", 1)
    turn_on(client.app, owner[0].id, f"ldap://{answering(None)}")
    began = time.monotonic()
    assert try_as(client, "jan", "whatever-1").status_code == 401
    assert 0.9 < time.monotonic() - began < 3 * slower()
    began = time.monotonic()
    assert try_as(client, "eva", "whatever-1").status_code == 401
    assert try_as(client, OWNER_EMAIL, OWNER_PASSWORD).status_code == 303
    assert time.monotonic() - began < 1.5 * slower()
    clock = time.monotonic() + ldap.SILENT_FOR + 2
    monkeypatch.setattr(ldap, "now", lambda: clock)
    began = time.monotonic()
    try_as(client, "jan", "whatever-1")
    assert time.monotonic() - began > 0.9  # asked again after a while


@pytest.mark.parametrize("silent", ["directory", "provider", "mail"])
def test_no_session_waits_for_somebody_else_s_server(make_client, monkeypatch, silent):
    """A dozen people signing in while the directory hung held every connection of the pool: each page and run waited ten
    seconds and got "busy"."""
    client = make_client(public_origin=ORIGIN, base_url=ORIGIN)
    app, held = client.app, []
    with app.state.database.session() as db:
        admin = accounts.create_first_admin(db, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD).id

    def asked(*_given, **_more):
        held.append(app.state.database.engine.pool.checkedout())
        raise {"directory": ldap.Unavailable, "provider": oidc.Unavailable, "mail": mail.MailFailed}[silent]("silent")

    if silent == "directory":
        turn_on(app, admin, "ldap://127.0.0.1:1")
        for question in ("find_user", "bind_as"):
            monkeypatch.setattr(ldap.Ldap3Directory, question, asked)
        try_as(client, "jan", "whatever-1")
        try_as(client, OWNER_EMAIL, "wrong-password")
    elif silent == "provider":
        with app.state.database.session() as db:
            db.add(OidcProvider(name="Staff SSO", issuer=ISSUER, client_id=CLIENT_ID, enabled=True,
                                client_secret=app.state.secret_box.encrypt(CLIENT_SECRET)))
        monkeypatch.setattr(oidc, "authorization_url", asked)
        client.get("/auth/oidc/1/start")
        events.flush()  # what tells the admins reads the database too, in a thread of its own
        monkeypatch.setattr(oidc, "complete", asked)
        monkeypatch.setattr(oidc, "authorization_url", lambda *_given, **_more: ISSUER)
        monkeypatch.setattr(oidc, "new_secrets", lambda: ("state", "nonce", "verifier"))
        client.get("/auth/oidc/1/start")
        client.get("/auth/oidc/1/callback", params={"code": "c", "state": "state"})
    else:
        with app.state.database.session() as db:
            mail.save(db, db.get(User, admin), {"host": "127.0.0.1", "port": "1", "security": "none",
                                                "sender": "f@example.com"}, box=app.state.secret_box, ip=None)
        monkeypatch.setattr(mail, "send_prepared", asked)
        client.post("/password/forgot", data={"csrf_token": form_token(client, "/password/forgot"), "email": OWNER_EMAIL})
        sign_in_cookie(client, admin)
        token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/settings?section=users").text)[1]
        client.post("/settings/users", data={"csrf_token": token, "name": "Ivy", "email": "ivy@example.com",
                                             "role": "member", "password": ""})
    assert held and set(held) == {0}


# --- what goes to the directory --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("password", ["m²-Haus-24", "Heslo¨2024", "µ-Zahl", "nº 1ª ½", "prosté-heslo-ž", "tab\there"])
def test_a_password_goes_as_it_was_typed(client, owner, password):
    """ldap3 wrote some characters anew, so the right password was always wrong."""
    people = {JAN: person("jan", userPassword=password)}
    with serving(client.app, owner[0].id, people) as directory:
        assert try_as(client, "jan", password).status_code == 303
    assert directory.binds[-2:].count((JAN, password)) == 1


@pytest.mark.parametrize("password", ["", "x" * (accounts.MAX_PASSWORD_LENGTH + 1), "jan-password\0"])
def test_what_can_be_no_password_asks_nobody(client, owner, password):
    """An empty one would be an anonymous bind, one of a megabyte cost eight seconds. The same for a local name: the time
    would tell the two apart."""
    with serving(client.app, owner[0].id, {JAN: person("jan")}) as directory:
        for name in ("jan", OWNER_EMAIL):
            assert try_as(client, name, password).status_code == 401
        assert directory.connections == 0


def test_a_name_with_a_placeholder_asks_for_nobody_else_s_groups(client, owner):
    people = {"cn={username},ou=people,dc=x": person("boss")}
    asked = []
    directory = Directory(people, {}, lambda body: asked.append(body) if b"member" in body else None)
    turn_on(client.app, owner[0].id, directory.url)
    try_as(client, "boss", "boss-password")
    directory.close()
    assert len(asked) == 1 and b"cn={username},ou=people,dc=x" in asked[0]


def test_without_a_group_filter_nobody_loses_their_groups(client, owner):
    """Emptied, it took every mapped group and the role admin away at the next sign-in, and nobody said so."""
    with client.app.state.database.session() as db:
        group = groups.create(db, db.get(User, owner[0].id), name="Ops", description="", may_have_api_keys=False).id
    mappings = [{"group": "cn=ops,dc=x", "group_id": group}]
    with serving(client.app, owner[0].id, {JAN: person("jan")}, {"cn=ops,dc=x": [JAN]}, mappings=mappings):
        try_as(client, "jan", "jan-password")
        with pytest.raises(Invalid) as refused:
            turn_on(client.app, owner[0].id, "ldap://127.0.0.1:1", group_filter="", mappings=mappings)
        assert [problem.field for problem in refused.value.problems] == ["group_filter"]
        with client.app.state.database.session() as db:  # stored so before it was refused
            instance_settings.set(db, "ldap.group_filter", "")
        assert try_as(client, "jan", "jan-password").status_code == 303
        with client.app.state.database.session() as db:  # and turned off it can be, at once
            sign_in.save_ldap(db, db.get(User, owner[0].id), {"enabled": False}, box=client.app.state.secret_box, ip=None)
            assert not sign_in.load_ldap(db).enabled
        with pytest.raises(Invalid):
            turn_on(client.app, owner[0].id, "ldap://127.0.0.1:1", group_filter="")
    with client.app.state.database.session() as db:
        assert db.scalars(select(GroupMember.group_id)).all() == [group]


# --- the brake ------------------------------------------------------------------------------------------------------------------------

def test_the_brake_does_not_tell_who_is_in_the_directory(client, owner):
    """A name of the directory cost two of a client's twenty tries, any other one."""
    people = {f"uid=p{n},ou=people,dc=x": person(f"p{n}") for n in range(21)}

    def refused_at(names):
        client.app.state.throttle = LoginThrottle()
        return next((n for n, name in enumerate(names, 1) if try_as(client, name, "wrong-password").status_code == 429), None)

    with serving(client.app, owner[0].id, people):
        assert refused_at([f"nobody{n}" for n in range(21)]) == refused_at([f"p{n}" for n in range(21)]) == 21


def test_the_account_has_one_count_however_its_name_is_typed(client, owner):
    with serving(client.app, owner[0].id, {JAN: person("jan")}):
        codes = [try_as(client, name, "wrong-password").status_code for name in ("jan", "jan@example.com") * 3]
        assert codes == [401] * 5 + [429]
        assert try_as(client, "JAN", "jan-password").status_code == 429


def test_passwords_are_checked_a_few_at_a_time(client, owner, monkeypatch):
    """Each takes 64 MB while it is checked: forty at once killed a small server."""
    now, most, real = [0], [0], accounts._HASHER.verify
    lock, four = threading.Lock(), threading.Barrier(4)

    class Counting:
        def verify(self, *given):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            four.wait(60)
            time.sleep(0.02)  # a fifth would come now
            with lock:
                now[0] -= 1
            return real(*given)

        def __getattr__(self, name):
            return getattr(real.__self__, name)

    monkeypatch.setattr(accounts, "_HASHER", Counting())
    with concurrent.futures.ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda _: accounts.verify_password("x", owner[0].password_hash), range(24)))
    assert most[0] == 4


def test_a_refused_try_hashes_nothing_and_is_recorded_once(client, owner, monkeypatch):
    checked, real = [], accounts.verify_password
    monkeypatch.setattr(accounts, "verify_password", lambda *given: checked.append(1) or real(*given))
    with serving(client.app, owner[0].id, {JAN: person("jan")}):
        codes = [try_as(client, "jan", "wrong-password").status_code for _ in range(12)]
    assert codes == [401] * 5 + [429] * 7 and len(checked) == 5
    with client.app.state.database.session() as db:
        said = db.scalars(select(AuditEvent.action).where(AuditEvent.action.like("user.login_%"))).all()
    assert said == ["user.login_failed"] * 5 + ["user.login_throttled"]


# --- what the admins are told ---------------------------------------------------------------------------------------------------------

@pytest.fixture
def told(monkeypatch):
    said = []
    monkeypatch.setattr(channels, "send_all", lambda _db, _box, title, text: said.append(title))
    return said


def test_a_group_search_that_fails_is_told_once(client, owner, told):
    """"Does not work" and "works again" came in one breath at each failed sign-in."""
    def refused(body):
        (_tag, number), (operation, _value), *_more = parts(body)
        if operation == 0x63 and b"member" in body:
            return result(int.from_bytes(number, "big"), 0x65, INSUFFICIENT_RIGHTS)
        return None

    with serving(client.app, owner[0].id, {JAN: person("jan")}, {}, refused):
        for _ in range(3):
            assert try_as(client, "jan", "jan-password").status_code == 401
            events.flush()
    assert [title for title in told if "again" in title] == [] and len(told) == 1


def test_a_wrong_password_says_whose_it_was_not(client, owner):
    with serving(client.app, owner[0].id, {JAN: person("jan")}):
        assert try_as(client, "jan", "jan-password").status_code == 303
        try_as(client, "jan", "wrong-password")
        try_as(client, "nobody-there", "wrong-password")
    with client.app.state.database.session() as db:
        jan = db.scalar(select(User.id).where(User.auth_source == "ldap"))
        rows = db.execute(select(AuditEvent.target_id, AuditEvent.details).where(
            AuditEvent.action.in_(("user.login_failed", "user.sign_in_refused"))).order_by(AuditEvent.id)).all()
    assert rows[0] == (str(jan), {"reason": "wrong_password", "source": "ldap", "external_id": JAN})
    assert rows[1][0] is None


def test_a_wrong_password_of_one_s_own_is_recorded(client, owner):
    sign_in_cookie(client, owner[0].id)
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/account").text)[1]
    client.post("/account/password", data={"csrf_token": token, "current_password": "guessed", "new_password": "new-password-1"})
    with client.app.state.database.session() as db:
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "user.password_refused"))
    assert (event.actor_id, event.target_id) == (owner[0].id, str(owner[0].id))


# --- a sign-in under way while what let it in changes ----------------------------------------------------------------------------------

@pytest.fixture
def mia(client, owner):
    with client.app.state.database.session() as db:
        return users_admin.create(db, db.get(User, owner[0].id), name="Mia", email="mia@example.com", role="member",
                                  password="old-password-of-mia").id


def meanwhile(monkeypatch, app, change):
    """`change(db)` in a session of its own, committed right after a password was found right."""
    real, done = accounts.verify_password, []

    def verify(password, stored):
        right = real(password, stored)
        if right and not done:
            done.append(1)
            with app.state.database.session() as db:
                change(db)
        return right

    monkeypatch.setattr(accounts, "verify_password", verify)


NEW = "new-password-of-mia"
CHANGES = {
    "a new password from an admin": lambda db, admin, mia: users_admin.set_password(db, admin, mia, NEW),
    "a new password from a link": lambda db, admin, mia: password_links.use(
        db, password_links.make(db, db.get(User, mia), "reset", actor=None), NEW, NEW, ip=None),
    "turned off": lambda db, admin, mia: users_admin.disable(db, admin, mia),
    "deleted": lambda db, admin, mia: users_admin.delete(db, admin, mia),
    "local sign-in turned off": lambda db, admin, mia: (
        db.add(OidcProvider(name="Staff SSO", issuer=ISSUER, client_id=CLIENT_ID, enabled=True)), db.flush(),
        sign_in.set_local_enabled(db, admin, False, ip=None)),
}


@pytest.mark.parametrize("what", CHANGES)
def test_a_change_ends_the_sign_in_under_way_too(client, owner, mia, monkeypatch, what):
    """Its session came a moment after the others had been ended, and stayed for a week."""
    meanwhile(monkeypatch, client.app, lambda db: CHANGES[what](db, db.get(User, owner[0].id), mia))
    assert try_as(client, "mia@example.com", "old-password-of-mia").status_code == 401
    assert client.get("/api/v1/me").status_code == 401
    with client.app.state.database.session() as db:
        assert db.scalars(select(UserSession).where(UserSession.user_id == mia)).all() == []


@pytest.mark.parametrize("what", ["a new password from an admin", "turned off", "deleted", "signed out"])
@pytest.mark.parametrize("act", ["a new password", "a key", "a key by the API"])
def test_nor_does_my_account_write_over_it(client, owner, mia, monkeypatch, act, what):
    """Whoever had the old password and a session put theirs over the one an admin had just given, and a key made at that
    moment stayed though the admin's act had ended them all."""
    change = CHANGES.get(what, lambda db, admin, mia: users_admin.revoke_sessions(db, admin, mia))
    with client.app.state.database.session() as db:
        users_admin.set_api_keys_override(db, db.get(User, owner[0].id), mia, "allow")
    assert try_as(client, "mia@example.com", "old-password-of-mia").status_code == 303
    token = form_token(client, "/account")
    with monkeypatch.context() as during:
        meanwhile(during, client.app, lambda db: change(db, db.get(User, owner[0].id), mia))
        if act == "a new password":
            answer = client.post("/account/password", data={"csrf_token": token, "current_password": "old-password-of-mia",
                                                            "new_password": "password-of-a-thief"})
        elif act == "a key":
            answer = client.post("/account/api-keys", data={"csrf_token": token, "key_name": "x", "key_password": "old-password-of-mia"})
        else:
            answer = client.post("/api/v1/me/api-keys", headers={"X-Flowyard": "1"},
                                 json={"name": "x", "current_password": "old-password-of-mia"})
    assert answer.status_code == 401 if "API" in act else answer.headers["location"].startswith("/login")
    with client.app.state.database.session() as db:
        assert db.scalars(select(ApiKey)).all() == []
    assert try_as(client, "mia@example.com", "password-of-a-thief").status_code == 401
    if what == "a new password from an admin":
        assert try_as(client, "mia@example.com", NEW).status_code == 303


def test_a_new_hash_does_not_bring_the_old_password_back(client, owner, mia, monkeypatch):
    """The first sign-in after an update of argon2 wrote its hash of the old password over the new one."""
    with monkeypatch.context() as during:
        during.setattr(accounts, "needs_rehash", lambda _stored: True)
        meanwhile(during, client.app, lambda db: users_admin.set_password(db, db.get(User, owner[0].id), mia, NEW))
        try_as(client, "mia@example.com", "old-password-of-mia")
    assert try_as(client, "mia@example.com", "old-password-of-mia").status_code == 401
    assert try_as(client, "mia@example.com", NEW).status_code == 303


def test_a_rehash_keeps_the_password(client, owner, monkeypatch):
    before = owner[0].password_hash
    monkeypatch.setattr(accounts, "needs_rehash", lambda _stored: True)
    assert try_as(client, OWNER_EMAIL, OWNER_PASSWORD).status_code == 303
    with client.app.state.database.session() as db:
        assert db.get(User, owner[0].id).password_hash != before
    assert try_as(client, OWNER_EMAIL, OWNER_PASSWORD).status_code == 303


@pytest.fixture
def site(make_client, monkeypatch):
    """Olivia's instance with the provider Staff SSO, over https."""
    client, idp = make_client(public_origin=ORIGIN, base_url=ORIGIN), FakeIdP()
    monkeypatch.setattr(oidc, "TRANSPORT", idp.transport())
    with client.app.state.database.session() as db:
        accounts.create_first_admin(db, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD)
        db.add(OidcProvider(name="Staff SSO", issuer=ISSUER, client_id=CLIENT_ID, enabled=True, allowed_domains=["example.com"],
                            mappings=[{"claim": "flowyard-admins", "role": "admin"}],
                            client_secret=client.app.state.secret_box.encrypt(CLIENT_SECRET)))
        db.flush()
        number = db.scalar(select(OidcProvider.id))
    return client, idp, number


def through(client, idp, number, *, cookies=True, **claims):
    """A sign-in through the provider: the answer of the way back."""
    if cookies:
        client.cookies.clear()
    url = client.get(f"/auth/oidc/{number}/start").headers["location"]
    code = idp.authorize(url, **claims)
    return client.get(f"/auth/oidc/{number}/callback", params={"code": code, "state": query(url)["state"]})


def who(client):
    return client.get("/api/v1/me").json()


def as_admin(client, work):
    app = client.app
    with app.state.database.session() as db:
        admin = db.scalar(select(User).where(User.email == OWNER_EMAIL))
        return work(db, admin, {"box": app.state.secret_box, "public_origin": ORIGIN, "ip": None})


@pytest.mark.parametrize("what", ["turned off", "deleted", "another issuer"])
def test_a_provider_changed_meanwhile_signs_nobody_in(site, monkeypatch, what):
    client, idp, number = site
    real = oidc.complete

    def complete(*given, **more):
        found = real(*given, **more)
        if what == "deleted":
            as_admin(client, lambda db, admin, _more: sign_in.delete_provider(db, admin, number, ip=None))
        else:
            change = {"enabled": False} if what == "turned off" else {"issuer": "https://new.example.com", "client_secret": "x"}
            as_admin(client, lambda db, admin, more: sign_in.save_provider(db, admin, number, change, **more))
        return found

    monkeypatch.setattr(oidc, "complete", complete)
    assert through(client, idp, number).status_code == 401 and client.get("/api/v1/me").status_code == 401


def test_another_issuer_signs_the_people_of_the_old_one_out(site):
    client, idp, number = site
    assert through(client, idp, number).status_code == 303
    as_admin(client, lambda db, admin, more: sign_in.save_provider(
        db, admin, number, {"issuer": "https://new.example.com", "client_secret": "x"}, **more))
    assert client.get("/api/v1/me").status_code == 401


@pytest.mark.parametrize("change", ["disabled", "signed out"])
def test_a_request_begun_before_somebody_is_out_writes_nothing(client, owner, mia, change):
    """Who asks was found when the head of a request came: its body could come days after the account was turned off."""
    with served(client.app) as live:
        with client.app.state.database.session() as db:
            cookie = live.cookie(db.get(User, mia))["flowyard_session"]
        body = json.dumps({"name": "Made after she was out"}).encode()
        connection = socket.create_connection(("127.0.0.1", live.port), timeout=20)
        connection.sendall((f"POST /api/v1/workflows HTTP/1.1\r\nHost: x\r\nCookie: flowyard_session={cookie}\r\n"
                            f"X-Flowyard: 1\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n").encode()
                           + body[:5])
        time.sleep(0.3)
        with client.app.state.database.session() as db:
            admin = db.get(User, owner[0].id)
            (users_admin.disable if change == "disabled" else users_admin.revoke_sessions)(db, admin, mia)
        connection.sendall(body[5:])
        assert connection.recv(4096).startswith(b"HTTP/1.1 401")
        connection.close()


def test_a_body_has_its_time_to_come(client, owner, monkeypatch):
    """Hundreds of requests could be begun and never ended."""
    from flowyard.web import body_limit

    monkeypatch.setattr(body_limit, "BODY_SECONDS", 0.5)
    with served(client.app) as live:
        head = "POST {} HTTP/1.1\nHost: x\nX-Flowyard: 1\nContent-Type: {}\nContent-Length: 50\n\n"
        assert b"408" in live.raw(head.format("/login", "application/x-www-form-urlencoded"), [b"email=", ]).split(b"\r\n")[0]
        cookie = live.cookie(owner[0])["flowyard_session"]
        said = live.raw(head.format("/api/v1/workflows", "application/json").replace("Host", f"Cookie: flowyard_session={cookie}\nHost"),
                        [b"{"])
        assert b"408" in said.split(b"\r\n")[0] and b'{"error":"timeout"}' in said


def test_a_restore_brings_no_ended_session_and_no_used_link_back(database):
    """After a break-in everybody is signed out and yesterday's backup restored: the intruder's cookie worked again."""
    from flowyard import backups

    for outcome, left in (("failed", 1), ("ok", 0)):
        with database.session() as db:
            user = db.scalar(select(User)) or User(email="ann@example.com", name="Ann", password_hash="x")
            db.add(user)
            db.flush()
            db.query(UserSession).delete()
            db.query(password_links.PasswordLink).delete()
            db.add(UserSession(id="0" * 32, token_hash="a" * 64, user_id=user.id, expires_at=utcnow() + timedelta(days=1)))
            password_links.make(db, user, "invite", actor=None)
        backups.record_restore(database, {"name": "x.fyb", "outcome": outcome, "at": utcnow().isoformat()})
        with database.session() as db:
            assert len(db.scalars(select(UserSession)).all()) == left
            assert len(db.scalars(select(password_links.PasswordLink)).all()) == left


def test_refused_sign_ins_are_kept_for_ninety_days(database):
    from flowyard import audit

    with database.session() as db:
        for action, days in (("user.login_failed", 91), ("user.login_throttled", 91), ("user.login_failed", 89), ("user.login", 400)):
            db.add(AuditEvent(action=action, at=utcnow() - timedelta(days=days), details={}))
        db.flush()
        audit.prune_sign_ins(db, utcnow())
        assert sorted(db.scalars(select(AuditEvent.action))) == ["user.login", "user.login_failed"]


# --- who the person is -----------------------------------------------------------------------------------------------------------------

def test_whoever_lost_their_last_group_is_no_admin_any_more(site):
    """Several providers leave an empty claim out."""
    client, idp, number = site
    through(client, idp, number, groups=["flowyard-admins"])
    assert who(client)["instance_role"] == "admin"
    through(client, idp, number, groups=None)
    assert who(client)["instance_role"] == "member"


OVERAGE = {"_claim_names": {"groups": "src1"}, "_claim_sources": {"src1": {"endpoint": "https://graph.example.com/x"}}}


@pytest.mark.parametrize(("claims", "info"), [({}, 502), ({}, 429), ({}, {"sub": "s-2", "groups": []}), (OVERAGE, 404)])
def test_groups_nobody_could_ask_for_take_nothing_away(site, claims, info):
    """One call of userinfo that failed (or a token with too many groups to name) took the role and every group away, for
    good the mark of the group's admin, and signed the person out elsewhere."""
    client, idp, number = site
    ops = as_admin(client, lambda db, admin, _more: groups.create(db, admin, name="Ops", description="",
                                                                  may_have_api_keys=False).id)
    mapped = {"mappings": [{"claim": "flowyard-admins", "role": "admin"}, {"claim": "ops", "group_id": ops}]}
    as_admin(client, lambda db, admin, more: sign_in.save_provider(db, admin, number, mapped, **more))
    idp.userinfo = {"sub": "s-1", "groups": ["flowyard-admins", "ops"]}
    assert through(client, idp, number, groups=None).status_code == 303
    with client.app.state.database.session() as db:
        db.scalar(select(GroupMember)).is_admin = True
    idp.claims, idp.userinfo = claims, info
    assert through(client, idp, number, groups=None).status_code == 303 and who(client)["instance_role"] == "admin"
    with client.app.state.database.session() as db:
        nora = db.scalar(select(User.id).where(User.auth_source == "oidc"))
        assert db.execute(select(GroupMember.group_id, GroupMember.is_admin)).all() == [(ops, True)]
        assert len(db.scalars(select(UserSession).where(UserSession.user_id == nora)).all()) == 2


def test_where_a_group_is_required_nobody_gets_in_unasked(site, monkeypatch):
    """Nor is anybody signed out for it; and an outage is told as one."""
    client, idp, number = site
    told = []
    monkeypatch.setattr(events, "sign_in_said", lambda name, key, problem: told.append(problem))
    as_admin(client, lambda db, admin, more: sign_in.save_provider(db, admin, number, {"required_groups": ["ops"]}, **more))
    idp.userinfo = {"sub": "s-1", "groups": ["ops"]}
    assert through(client, idp, number, groups=None).status_code == 303
    hers = dict(client.cookies)
    for claims, info in (({}, 502), (OVERAGE, 404)):
        idp.claims, idp.userinfo = claims, info
        assert through(client, idp, number, groups=None).status_code == 401
    assert told[0] is None and "502" in told[1] and len(told) == 2  # one person with many groups is no outage
    client.cookies.update(hers)
    assert who(client)["email"] == "nora@example.com"
    idp.claims, idp.userinfo = {}, {"sub": "s-1", "groups": []}
    assert through(client, idp, number, groups=None).status_code == 401
    client.cookies.update(hers)
    assert client.get("/api/v1/me").status_code == 401  # in none of them: out everywhere


def test_a_claim_never_sent_takes_nothing_away(site):
    """A claim spelled wrong: an account that never got anything of the provider is left as it is."""
    client, idp, number = site
    through(client, idp, number, groups=None)
    with client.app.state.database.session() as db:
        nora = db.scalar(select(User.id).where(User.auth_source == "oidc"))
        group = groups.create(db, db.scalar(select(User).where(User.email == OWNER_EMAIL)), name="Ops", description="",
                              may_have_api_keys=False).id
        db.add(GroupMember(group_id=group, user_id=nora))
    through(client, idp, number, groups=None)
    with client.app.state.database.session() as db:
        assert db.scalars(select(GroupMember.source).where(GroupMember.user_id == nora)).all() == ["manual"]


def test_a_provider_made_again_takes_back_the_groups_of_the_old_one(site):
    client, idp, number = site
    fields = {"name": "Staff SSO", "issuer": ISSUER, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "enabled": True,
              "allowed_domains": ["example.com"]}
    group = as_admin(client, lambda db, admin, _more: groups.create(db, admin, name="Ops", description="",
                                                                    may_have_api_keys=False).id)
    mapped = {"mappings": [{"claim": "ops", "group_id": group}]}
    as_admin(client, lambda db, admin, more: sign_in.save_provider(db, admin, number, mapped, **more))
    through(client, idp, number, groups=["ops"])
    as_admin(client, lambda db, admin, more: sign_in.save_provider(  # so that SQLite gives another number too
        db, admin, None, {**fields, "issuer": "https://second.example.com", "enabled": False}, **more))
    as_admin(client, lambda db, admin, _more: sign_in.delete_provider(db, admin, number, ip=None))
    again = as_admin(client, lambda db, admin, more: sign_in.save_provider(db, admin, None, {**fields, **mapped}, **more).id)
    assert again != number

    def sources():
        with client.app.state.database.session() as db:
            return db.scalars(select(GroupMember.source)).all()

    through(client, idp, again, groups=["ops"])
    assert sources() == [f"oidc:{again}"]
    through(client, idp, again, groups=[])
    assert sources() == []


@pytest.mark.parametrize(("claims", "info", "expected"), [
    ({"email": "boss@example.com", "email_verified": None}, {"email": "eve@freemail.test", "email_verified": True}, 401),
    ({"email": "nora@example.com", "email_verified": None}, {"email": "nora@example.com", "email_verified": True}, 303),
    ({"email": "Nora@Example.com", "email_verified": None}, {"email": "nora@example.com", "email_verified": True}, 303),
    ({"email": None, "email_verified": None}, {"email": "nora@example.com", "email_verified": True}, 303)])
def test_the_word_on_one_address_counts_for_no_other(site, claims, info, expected):
    client, idp, number = site
    idp.userinfo = {"sub": "s-1", **info}
    assert through(client, idp, number, **claims).status_code == expected


def test_a_cookie_of_another_site_of_the_domain_is_not_taken(site):
    """Planted, it signed the victim in as the attacker."""
    client, idp, number = site
    url = client.get(f"/auth/oidc/{number}/start").headers["location"]
    planted = client.cookies.get("__Host-flowyard_oidc")
    assert planted and client.cookies.get("flowyard_oidc") is None
    victim = TestClient(client.app, base_url=ORIGIN, follow_redirects=False)
    victim.cookies.set("flowyard_oidc", planted, domain=".example.com", path="/")
    code = idp.authorize(url, subject="eve")
    way_back = f"/auth/oidc/{number}/callback?code={code}&state={query(url)['state']}"
    assert victim.get(way_back).status_code == 401
    assert client.get(way_back).status_code == 303  # and the victim used nothing up


@pytest.mark.parametrize("planted", ['"line\\012break"', "short", "a" * 65, '"; Domain=example.com"', "x" * 3000, "x" * 43], ids=[
    "a sign no cookie may hold", "too short", "too long", "with an attribute", "very long", "as one of ours, but nobody's"])
def test_a_cookie_flowyard_did_not_make_is_replaced(site, planted):
    """It was set again as it came: one with a line break in it ended in an error of the server (CodeQL's look at 1.3.0), and one
    somebody had put into the browser would have let their sign-in end there (its look at 1.3.1)."""
    client, _idp, number = site
    client.cookies.clear()
    began = client.get(f"/auth/oidc/{number}/start", headers={"Cookie": f"__Host-flowyard_oidc={planted}"})
    now = began.cookies["__Host-flowyard_oidc"]
    assert began.status_code == 302 and re.fullmatch(r"[\w-]{43}", now) and now != planted


def test_two_tabs_at_the_provider_both_get_in(site):
    client, idp, number = site
    urls = [client.get(f"/auth/oidc/{number}/start", params={"next": f"/projects?tab={n}"}).headers["location"]
            for n in (1, 2)]
    for tab, url in enumerate(urls, 1):
        answer = client.get(f"/auth/oidc/{number}/callback", params={"code": idp.authorize(url), "state": query(url)["state"]})
        assert (answer.status_code, answer.headers.get("location")) == (303, f"/projects?tab={tab}")


def test_a_sign_in_waits_only_for_its_browser_and_once(site):
    client, idp, number = site
    url = client.get(f"/auth/oidc/{number}/start").headers["location"]
    way_back = {"params": {"code": idp.authorize(url), "state": query(url)["state"]}}
    stranger = TestClient(client.app, base_url=ORIGIN, follow_redirects=False)
    assert stranger.get(f"/auth/oidc/{number}/callback", **way_back).status_code == 401
    assert client.get(f"/auth/oidc/{number}/callback", **way_back).status_code == 303
    assert client.get(f"/auth/oidc/{number}/callback", **way_back).status_code == 401


# --- a provider that says odd things ---------------------------------------------------------------------------------------------------

ODD = {
    "an address that is none": {"token_endpoint": "https://[bad"},
    "a line break in an address": {"token_endpoint": f"{ISSUER}/to\nken"},
    "a number for a list": {"token_endpoint_auth_methods_supported": 5},
}


@pytest.mark.parametrize("what", ODD)
def test_an_odd_discovery_is_no_500(site, monkeypatch, what):
    import httpx

    client, idp, number = site

    def odd(request):
        answer = idp.handle(request)
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json={**answer.json(), **ODD[what]})
        return answer

    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(odd))
    started = client.get(f"/auth/oidc/{number}/start")
    if started.status_code == 302:
        url = started.headers["location"]
        started = client.get(f"/auth/oidc/{number}/callback", params={"code": idp.authorize(url), "state": query(url)["state"]})
    assert started.status_code == (303 if what == "a number for a list" else 401)


@pytest.mark.parametrize("answer", [b"[" * 100_000, b'{"id_token": 5}', b'{"id_token": "a.b.c", "access_token": "\xc5\xbe"}'])
def test_an_odd_token_answer_is_no_500(site, monkeypatch, answer):
    import httpx

    client, idp, number = site
    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(
        lambda request: httpx.Response(200, content=answer) if request.url.path.endswith("/token") else idp.handle(request)))
    assert through(client, idp, number).status_code == 401


def test_a_key_nobody_knows_refuses_nobody(site, monkeypatch):
    """RFC 7517, 5: such keys are ignored; one on a curve the library does not know refused everybody."""
    import httpx

    client, idp, number = site

    def with_one_more(request):
        answer = idp.handle(request)
        if "keys" in answer.text and request.method == "GET" and "certs" in request.url.path or "jwks" in request.url.path:
            odd = {"kty": "EC", "crv": "BP-256", "kid": "x", "x": "AA", "y": "AA"}
            return httpx.Response(200, json={"keys": [odd, "no key", *answer.json()["keys"]]})
        return answer

    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(with_one_more))
    assert through(client, idp, number).status_code == 303


@pytest.mark.parametrize("subject", ["a\0b", "a\nb"])
def test_a_subject_with_control_characters_is_nobody(site, subject):
    client, idp, number = site
    assert through(client, idp, number, subject=subject).status_code == 401


@pytest.mark.parametrize(("claims", "expected"), [
    ({"name": "Nora \ud83d"}, 303), ({"groups": ["ops \ud83d", "flowyard-admins"]}, 303), ({"email": "nora\ud83d@example.com"}, 401),
    ({"sub": "a\ud83d"}, 401), ({"nonce": "\ud83d"}, 401)])
def test_half_of_a_character_from_a_provider_is_no_500(site, monkeypatch, claims, expected):
    """It cut a name with an emoji in two: no database takes that. Two subjects nobody can write are never made one."""
    client, idp, number = site
    decode = oidc._decode
    monkeypatch.setattr(oidc, "_decode", lambda *given: {**decode(*given), **claims})
    assert through(client, idp, number).status_code == expected
    if "name" in claims:
        assert who(client)["name"] == "Nora �"


def test_the_client_secret_a_provider_echoes_is_in_no_log(site, monkeypatch, caplog):
    import base64

    import httpx

    client, idp, number = site
    basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()

    def echo(request):
        if request.url.path.endswith("/token"):
            return httpx.Response(500, text="x" * 190 + CLIENT_SECRET + " Basic " + basic)
        return idp.handle(request)

    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(echo))
    through(client, idp, number)
    said = " ".join(record.getMessage() for record in caplog.records)
    assert "the token endpoint answered 500" in said and CLIENT_SECRET[:8] not in said and basic[:20] not in said


def test_one_asks_a_silent_provider_for_all(site, monkeypatch):
    client, _idp, number = site
    asked = []

    def silent(*_given, **_more):
        asked.append(1)
        time.sleep(0.3)
        raise oidc.Unavailable("silent")

    monkeypatch.setattr(oidc, "_get", silent)
    provider = OidcProvider(issuer=ISSUER)

    def ask(_):
        with pytest.raises(oidc.Unavailable) as refused:
            oidc.metadata(provider)
        return refused.value

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        errors = list(pool.map(ask, range(16)))
    assert len(asked) == 1 and len({id(error) for error in errors}) == 16  # each its own: one shared grew by every traceback


@pytest.mark.parametrize("number", ["2147483648", "99999999999999999999"])
def test_a_provider_with_a_huge_number_is_not_found(client, owner, number):
    assert client.get(f"/auth/oidc/{number}/start").status_code == 404


# --- the settings -------------------------------------------------------------------------------------------------------------------------

def settings_form(client, address, **fields):
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/settings?section=sign-in").text)[1]
    return client.post(address, data={"csrf_token": token, **fields})


def test_groups_with_commas_and_arrows_stay_whole(site):
    client, _idp, number = site
    with client.app.state.database.session() as db:
        admin = db.scalar(select(User).where(User.email == OWNER_EMAIL))
        ids = {name: groups.create(db, admin, name=name, description="", may_have_api_keys=False).id
               for name in ("Dev → Ops", "Ops")}
    sign_in_cookie(client, admin.id)
    wanted = ["CN=Staff,OU=Groups,DC=example,DC=com", "Sales, EMEA"]
    fields = {"name": "Staff SSO", "issuer": ISSUER, "client_id": CLIENT_ID, "scopes": "openid", "groups_claim": "groups",
              "required_groups": "\n".join(wanted), "allowed_domains": "example.com, example.org",
              "mappings": "movers → Dev → Ops\na → b → Ops\nbosses -> admin"}
    assert settings_form(client, f"/settings/sign-in/providers/{number}", **fields).status_code == 303
    with client.app.state.database.session() as db:
        provider = db.get(OidcProvider, number)
        assert provider.required_groups == wanted and provider.allowed_domains == ["example.com", "example.org"]
        assert provider.mappings == [{"claim": "movers", "group_id": ids["Dev → Ops"]}, {"claim": "a → b", "group_id": ids["Ops"]},
                                     {"claim": "bosses", "role": "admin"}]


@pytest.mark.parametrize(("field", "value"), [("issuer", "https://idp[1].example.com"), ("internal_url", "http://[keycloak]:8080")])
def test_an_address_that_is_none_is_said_at_its_field(client, owner, field, value):
    sign_in_cookie(client, owner[0].id)
    answer = settings_form(client, "/settings/sign-in/providers", name="X", client_id="c", client_secret="s", scopes="openid",
                           groups_claim="groups", use_internal="1", **{"issuer": "https://idp.example.com", field: value})
    assert answer.status_code == 422 and f'id="field-{field}-new-error"' in answer.text


def test_two_admins_at_once_leave_a_way_in(client, owner):
    """One turned local sign-in off, the other LDAP: each saw the other way on, and nobody but an admin got in."""
    database, box = client.app.state.database, client.app.state.secret_box
    with database.session() as db:
        admin = db.get(User, owner[0].id)
        other = users_admin.create(db, admin, name="Adam", email="adam@example.com", role="admin", password="password-of-adam").id
    turn_on(client.app, owner[0].id, "ldap://127.0.0.1:1")
    together = threading.Barrier(2)

    def change(who, work):
        with database.session() as db:
            actor = db.get(User, who)
            together.wait()
            with contextlib.suppress(Invalid):
                work(db, actor)

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda given: change(*given), [
            (owner[0].id, lambda db, actor: sign_in.set_local_enabled(db, actor, False, ip=None)),
            (other, lambda db, actor: sign_in.save_ldap(db, actor, {"enabled": False}, box=box, ip=None))]))
    with database.session() as db:
        assert instance_settings.local_sign_in_enabled(db) or sign_in.load_ldap(db).enabled


# --- cookies, addresses, links ---------------------------------------------------------------------------------------------------------------

def test_a_copy_of_the_cookie_opens_nothing_after_a_new_password(client, owner):
    for address, fields in (("/account/password", {"current_password": OWNER_PASSWORD, "new_password": "another-password-1"}),
                            ("/account/sessions/end-others", {})):
        client.cookies.clear()
        sign_in_cookie(client, owner[0].id)
        copy = client.cookies.get("flowyard_session")
        token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/account").text)[1]
        client.post(address, data={"csrf_token": token, **fields})
        assert client.get("/api/v1/me").status_code == 200
        client.cookies.clear()
        assert client.get("/api/v1/me", headers={"Cookie": f"flowyard_session={copy}"}).status_code == 401


@pytest.mark.parametrize("typed", ["jan@example.com​", "‪jan@example.com‬", "jan@example.com "])
def test_marks_round_a_copied_address_go(typed):
    assert accounts.normalize_email(typed) == "jan@example.com" and accounts.email_problem(typed) is None


def test_marks_inside_an_address_or_a_name_are_refused():
    assert accounts.email_problem("ja​n@example.com") and accounts.name_problem("Jan‮Novak")
    assert accounts.name_problem("نام‌خانوادگی") is accounts.name_problem("👨‍👩‍👧") is None
    assert accounts.seen(" Jan​   Novák ") == "Jan Novák"


def test_one_computer_asks_for_ten_forgotten_passwords_an_hour():
    askings = password_links.Askings()
    assert [askings.allow(f"p{n}@example.com", f"2001:db8:1:1::{n:x}") for n in range(12)] == [True] * 10 + [False] * 2
    assert [askings.allow("jan@example.com", f"192.0.2.{n}") for n in range(4)] == [True] * 3 + [False]


def test_a_forgotten_password_of_an_odd_address_is_answered_as_any(site):
    client, _idp, _number = site
    as_admin(client, lambda db, admin, more: mail.save(db, admin, {"host": "127.0.0.1", "port": "1", "security": "none",
                                                                   "sender": "f@example.com"}, box=more["box"], ip=None))
    form = {"csrf_token": form_token(client, "/password/forgot"), "email": "a\0b@example.com"}
    assert client.post("/password/forgot", data=form).status_code == 303


def test_links_past_their_hour_go_with_the_next(database):
    with database.session() as db:
        user = User(email="ann@example.com", name="Ann", password_hash="x")
        db.add(user)
        db.flush()
        for _ in range(3):
            password_links.make(db, user, "reset", actor=None, keep_earlier=True)
        db.execute(update(password_links.PasswordLink).values(expires_at=utcnow() - timedelta(minutes=1)))
        password_links.make(db, user, "reset", actor=None, keep_earlier=True)
        assert len(db.scalars(select(password_links.PasswordLink)).all()) == 1


def test_a_first_choice_made_twice_at_once_is_kept(client, owner):
    """The side panel folded with a double click: the second one met the row of the first, and was a 500."""
    from flowyard import preferences

    database, together = client.app.state.database, threading.Barrier(4)

    def choose(_):
        with database.session() as db:
            user = db.get(User, owner[0].id)
            together.wait()
            preferences.choose(db, user, "sidebar", "folded", ip=None)

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        list(pool.map(choose, range(4)))
    with database.session() as db:
        assert preferences.look_of(db, db.get(User, owner[0].id))["sidebar"] == "folded"


@pytest.mark.database
def test_many_strangers_open_the_sign_in_page_at_once(client, owner):
    """Each held a connection of the pool and waited for another: twenty of them stopped the instance for ten seconds."""
    with served(client.app) as live:
        def look(_):
            began = time.monotonic()
            with live.client() as stranger:
                code = stranger.get("/login").status_code
            return code, time.monotonic() - began

        with concurrent.futures.ThreadPoolExecutor(32) as pool:
            found = list(pool.map(look, range(32)))
    assert {code for code, _time in found} == {200} and max(took for _code, took in found) < 8 * slower()
