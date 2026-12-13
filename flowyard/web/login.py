# SPDX-License-Identifier: AGPL-3.0-or-later
"""First admin setup, sign-in and sign-out."""
from __future__ import annotations

import ipaddress
import logging
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from .. import accounts, audit, i18n, instance_settings, password_links, web_sessions
from ..login_throttle import ClientLimit
from ..auth import doors, external, ldap
from ..auth.checks import normalize_dn
from ..auth import settings as sign_in_settings
from ..notifications import events as notification_events
from ..i18n_keys import N_
from ..models import ADMIN_ROLES, User
from .base import (SESSION_COOKIE, clear_session_cookie, client_ip, cookie_name, get_db, render, render_anonymous_form,
                   require_csrf, require_pre_session_csrf, safe_next, set_session_cookie)
from .forms import Problem

router = APIRouter()
log = logging.getLogger("flowyard.web.login")

WRONG_LOGIN = N_("Wrong email or password.")
TOO_MANY_ATTEMPTS = N_("Too many attempts. Try again later.")
SETUP_HOST_TITLE = N_("Setup is not available at this address")
SETUP_HOST_DETAIL = N_("Open Flowyard by the server's IP address or localhost, or add this name to "
                       "FLOWYARD_PUBLIC_URL or FLOWYARD_ALLOWED_HOSTS.")


def _setup_host_allowed(request: Request) -> bool:
    """Before the first admin exists anybody who reaches the page may claim the instance, so the page
    answers only for addresses a DNS-rebinding page cannot use: IP literals, localhost and
    the names the administrator configured."""
    host = (request.url.hostname or "").lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    settings = request.app.state.settings
    public_host = urlsplit(settings.public_origin).hostname if settings.public_origin else None
    return bool(host) and (host == public_host or host in settings.allowed_hosts)


def _refuse_setup_host(request: Request) -> Response:
    return render(request, "error.html", {"status_code": 400, "title": SETUP_HOST_TITLE,
                                          "detail": SETUP_HOST_DETAIL}, status_code=400)


def start_session(request: Request, db: Session, user, target: str) -> Response:
    """Create a session, commit it with the audit event, and send the browser on. A session
    the browser still has ends here: signing in again must not leave the old one valid."""
    if request.state.session_id is not None:
        web_sessions.revoke(db, request.state.session_id)
    settings = request.app.state.settings
    age = web_sessions.lifetime(user, max_age=settings.session_max_age,
                                external_max_age=timedelta(hours=settings.external_session_hours))
    token = web_sessions.create_session(db, user, max_age=age, ip=client_ip(request),
                                        user_agent=request.headers.get("user-agent"))
    db.commit()
    response = RedirectResponse(target, status_code=303)
    set_session_cookie(request, response, token, max_age=age)
    return response


def _setup_form(request: Request, values: dict, problems: list[Problem], status_code: int = 200) -> Response:
    from .. import dbchoice

    return render_anonymous_form(request, "setup.html", {
        "values": values, "problems": problems, "min_password_length": accounts.MIN_PASSWORD_LENGTH,
        "max_name_length": accounts.MAX_NAME_LENGTH,
        # the database it will live in, to be agreed to with the account (review of plan 27, finding 7), and a way
        # back to its choice while no account exists (the owner, 30. 11.)
        "database": dbchoice.described_url(request.app.state.settings.database_url),
        "may_choose_again": _may_choose_again(request),
    }, status_code)


def _may_choose_again(request: Request) -> bool:
    """Back to *Choose the database*: for a database chosen on that page (never one FLOWYARD_DATABASE_URL sets),
    when run.py serves the app (app.state.choose_again)."""
    return (request.app.state.settings.database_from == "choice"
            and getattr(request.app.state, "choose_again", None) is not None)


def _setup_form_in(request: Request, language: str | None, values: dict, problems: list[Problem],
                   status_code: int) -> Response:
    """The setup form again, in the language chosen in it (if any): whoever picked a language
    reads the problems in it, not in English."""
    if language is None:
        return _setup_form(request, values, problems, status_code)
    request.state.language = language
    with i18n.language(language):
        return _setup_form(request, values, problems, status_code)


def _setup_done() -> Response:
    """A setup form submitted after the first admin exists - mostly the second click of a double
    click, whose first click created the admin: send the browser to sign in, not to an error."""
    return RedirectResponse("/login", status_code=303)


@router.get("/setup")
def setup_page(request: Request, db: Session = Depends(get_db)) -> Response:
    if not accounts.needs_setup(db):
        raise HTTPException(404)
    if not _setup_host_allowed(request):
        return _refuse_setup_host(request)
    return _setup_form(request, {}, [])


@router.post("/setup/database")
def choose_again(request: Request, _csrf: None = Depends(require_pre_session_csrf),
                 db: Session = Depends(get_db)) -> Response:
    """Back to the choice of the database (the owner, 30. 11.): only while no account exists, on the first owner's
    addresses; run.py stops the app, forgets the choice (and an SQLite file it made) and asks again."""
    if not accounts.needs_setup(db):
        return _setup_done()
    if not _setup_host_allowed(request):
        return _refuse_setup_host(request)
    if not _may_choose_again(request):
        raise HTTPException(status_code=404)
    request.app.state.choose_again()
    return render_anonymous_form(request, "choosing_again.html", {}, 200)


@router.post("/setup")
def setup_submit(request: Request, _csrf: None = Depends(require_pre_session_csrf), email: str = Form(""),
                 name: str = Form(""), password: str = Form(""), language: str = Form(""),
                 db: Session = Depends(get_db)) -> Response:
    # The CSRF dependency has run first: a forged form is refused even after setup is done.
    if not accounts.needs_setup(db):
        return _setup_done()
    if not _setup_host_allowed(request):
        return _refuse_setup_host(request)
    chosen = language if language in i18n.LANGUAGES else None  # an unknown code is ignored
    problems = [Problem(message, field=field) for field, message in (
        ("email", accounts.email_problem(email)), ("name", accounts.name_problem(name)),
        ("password", accounts.password_problem(password))) if message]
    if problems:
        return _setup_form_in(request, chosen, {"email": email, "name": name}, problems, 422)
    try:
        owner = accounts.create_first_admin(db, email=email, name=name, password=password, language=None)
    except accounts.SetupAlreadyDone:
        db.rollback()  # the failed insert left the session unusable for get_db's commit
        return _setup_done()
    if chosen is not None:  # the instance's language, committed with the owner by _start_session
        instance_settings.set_default_language(db, chosen, actor=owner, ip=client_ip(request))
    audit.record(db, "user.login", actor=owner, ip=client_ip(request))
    return start_session(request, db, owner, "/")


def _ways(request: Request) -> dict:
    """What is turned on: local passwords, LDAP, and the providers (S7 as the one form changed it)."""
    with request.app.state.database.session() as db:
        return {"local": instance_settings.local_sign_in_enabled(db), "ldap": sign_in_settings.load_ldap(db).enabled,
                # Forgotten password (3. 12.): with a mail server and the public address its links take
                "forgot": password_links.available(db, request.app.state.settings.public_origin),
                "providers": [{"id": provider.id, "name": provider.name} for provider in sign_in_settings.providers(db)
                              if provider.enabled]}


def login_form(request: Request, email: str, next_path: str, problem: str | None = None,
               status_code: int = 200, *, emergency: bool = False, step: str | None = None,
               choices: tuple[int, ...] = ()) -> Response:
    """The one sign-in form (design 2026-11-28-flowyard-sign-in-one-form): Flowyard finds the
    account's door itself (auth/doors.py), nobody chooses it. Steps: "one" (no provider on: a name and a
    password), "name" (a provider on: the name first), "password" (after the name), "choose" (the
    name's domain belongs to several providers: their buttons). `emergency`: /login?local=1, the local
    form while local sign-in is off, for admins. A refused sign-in is a problem of the whole form
    (which part was wrong is not said)."""
    problems = [Problem(problem)] if problem else []
    ways = _ways(request)
    if step is None:
        step = "name" if ways["providers"] and not emergency else "one"
    if problems and step == "name" and email.strip():  # a refused password: the name stays, the password again
        step = "password"  # (a failed provider sign-in has no name: the name step; review of plan 15, I3)
    form = ways["local"] or ways["ldap"] or bool(ways["providers"]) or emergency
    address = accounts.login_address(email)
    buttons = [{"name": provider["name"], "href": _to_provider(provider["id"], next_path, address)}
               for provider in ways["providers"] if provider["id"] in choices]
    if step == "away" and not buttons:  # the provider was turned off meanwhile
        step = "password"
    return render_anonymous_form(request, "login.html", {
        "values": {"email": email}, "next": next_path, "problems": problems, "form": form, "step": step,
        "username_too": ways["ldap"] and not emergency, "buttons": buttons, "emergency": emergency,
        "change_href": "/login?" + urlencode({"next": next_path}, safe="/"),
        "forgot": ways["forgot"] and form and step in ("one", "name", "password")}, status_code)


def _to_provider(provider_id: int, next_path: str, address: str) -> str:
    """The start of a provider's sign-in, with the address as a hint (plan 15)."""
    return f"/auth/oidc/{provider_id}/start?" + urlencode({"next": next_path, "login_hint": address})


@router.get("/login")
def login_page(request: Request, next: str = "/", local: str = "",  # noqa: A002
               db: Session = Depends(get_db)) -> Response:
    if request.state.viewer is not None:
        return RedirectResponse(safe_next(next), status_code=303)
    if accounts.needs_setup(db):
        return RedirectResponse("/setup", status_code=303)
    emergency = local == "1" and not instance_settings.local_sign_in_enabled(db)
    return login_form(request, "", safe_next(next), emergency=emergency)


def _failed(db: Session, typed: str, reason: str, ip: str, source: str) -> None:
    """An audited failure; what was typed only when it is an e-mail address (review of plan 05, I2)."""
    audit.record(db, "user.login_failed", actor_email=ldap.address_of(typed), ip=ip,
                 details={"reason": reason, "source": source})


def _throttled(request: Request, db: Session, typed: str, ip: str, source: str, target: str, *,
               emergency: bool = False) -> Response:
    audit.record(db, "user.login_throttled", actor_email=ldap.address_of(typed), ip=ip, details={"source": source})
    db.commit()
    return login_form(request, typed, target, TOO_MANY_ATTEMPTS, 429, emergency=emergency)


class _Asked:
    """The directory, noting whether it was asked and answered (Settings → Notifications: works again)."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.answered = inner, False

    def find_user(self, username: str) -> Any:
        found = self.inner.find_user(username)
        self.answered = True
        return found

    def bind_as(self, entry: Any, password: str) -> bool:
        taken = self.inner.bind_as(entry, password)
        self.answered = True
        return taken

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def _ldap_sign_in(request: Request, db: Session, name: str, password: str, target: str) -> Response:
    """S1, S5.3, S7: through the directory; every failure says the one sentence. It takes the time
    of a local password check too, so the time tells no door from another (review of plan 15, I1)."""
    accounts.verify_password(password, None)
    ip, throttle = client_ip(request), request.app.state.throttle
    typed = name.strip()[:320]
    key = accounts.throttle_key("ldap", typed.lower())
    if not throttle.begin(ip, key):
        return _throttled(request, db, typed, ip, "ldap", target)
    entry_keys: list[str] = []

    def admit(entry: ldap.Entry) -> bool:
        """The brake of the account, however its name was typed (uid or e-mail; review M5)."""
        entry_keys.append(accounts.throttle_key("ldap", normalize_dn(entry.dn)))
        return throttle.begin(ip, entry_keys[0])

    directory = _Asked(ldap.directory_for(db, request.app.state.settings, request.app.state.secret_box))
    try:
        user = ldap.authenticate(db, typed, password, directory=directory, ip=ip, admit=admit)
    except ldap.Throttled:
        return _throttled(request, db, typed, ip, "ldap", target)
    except ldap.WrongPassword:
        _failed(db, typed, "wrong_password", ip, "ldap")
        user = None
    except ldap.Unavailable as error:
        log.warning("sign-in through LDAP: the directory did not answer: %s", error)
        notification_events.sign_in_said("LDAP", "ldap", str(error)[:300])  # plan 31
        _failed(db, typed, "directory_unavailable", ip, "ldap")
        user = None
    except external.Refused:
        user = None  # its audit event is in the session
    if directory.answered:  # asked, and it answered (a wrong password too); never for an empty one (review I1)
        notification_events.sign_in_said("LDAP", "ldap", None)
    if user is None:
        db.commit()
        return login_form(request, typed, target, WRONG_LOGIN, 401)
    for done in (key, *entry_keys):
        throttle.succeeded(ip, done)
    return start_session(request, db, user, target)


def _emergency_allowed(db: Session, email: str) -> bool:
    """While local sign-in is off: only a local admin with a password signs in, at /login?local=1."""
    address = accounts.login_address(email)
    if accounts.has_control_characters(address):  # can belong to nobody (and PostgreSQL refuses a NUL)
        return False
    found = db.scalar(select(User).where(User.email == address))
    return found is not None and found.auth_source == "local" and found.instance_role in ADMIN_ROLES \
        and found.password_hash is not None


def _refused(request: Request, db: Session, typed_text: str, password: str, target: str, reason: str, *,
             emergency: bool = False) -> Response:
    """A way that is off or a door that leads nowhere: counted on the brake like any attempt (else
    unlimited hashes, and a 429 only for admins; review of plan 05, I1), the time of a check, the
    one sentence."""
    ip = client_ip(request)
    typed = typed_text.strip()[:320]
    if not request.app.state.throttle.begin(ip, accounts.throttle_key("local", accounts.login_address(typed))):
        return _throttled(request, db, typed, ip, "local", target, emergency=emergency)
    accounts.verify_password(password, None)  # the time of a check, as for an unknown account
    _failed(db, typed, reason, ip, "local")
    db.commit()
    return login_form(request, typed_text, target, WRONG_LOGIN, 401, emergency=emergency)


def _local_sign_in(request: Request, db: Session, email: str, password: str, target: str, *,
                   emergency: bool = False) -> Response:
    config = sign_in_settings.load_ldap(db)
    if config.enabled and not emergency:  # the time of the directory too (review of plan 15, I1)
        ldap.as_if_asked(ldap.directory_for(db, request.app.state.settings, request.app.state.secret_box),
                         email.strip()[:320], config.base_dn)
    try:
        user = accounts.authenticate(db, request.app.state.throttle, email=email, password=password,
                                     ip=client_ip(request))
    except accounts.SignInThrottled:
        db.commit()  # keep the audit event of the refused attempt
        return login_form(request, email, target, TOO_MANY_ATTEMPTS, 429, emergency=emergency)
    if user is None:
        db.commit()  # keep the audit event of the failed attempt
        return login_form(request, email, target, WRONG_LOGIN, 401, emergency=emergency)
    return start_session(request, db, user, target)


# Posts of the sign-in form of one client in ten minutes (audit of 5. 12., M1): each tells which door an address
# has. A sign-in is two posts (the name, the password): an office of 150 behind one address signs in within it.
SIGN_IN_POSTS = 300


def name_steps_limiter() -> ClientLimit:
    """The count of one instance (app.state.name_steps), as its brake of sign-in."""
    return ClientLimit(limit=SIGN_IN_POSTS, window_seconds=600.0)


@router.post("/login")
def login_submit(request: Request, _csrf: None = Depends(require_pre_session_csrf), email: str = Form(""),
                 password: str = Form(""), next: str = Form("/"), step: str = Form(""),  # noqa: A002
                 local: str = Form(""), db: Session = Depends(get_db)) -> Response:
    """The door of the account decides (auth/doors.py): local, LDAP, a provider, or the one sentence.
    The step of the name ("name") only finds the door: the password step, the provider, or the
    buttons of the providers of the name's domain; no password is checked, so the brake of sign-in does not count
    it; a count of the form's posts (SIGN_IN_POSTS) keeps one client from asking name after name which door each
    has.
    A posted password decides the door again from the posted name (Review Focus 5 of plan 15)."""
    target = safe_next(next)
    # every post, whatever step it names (review of the audit, 2: the door is found for each, and told)
    if not request.app.state.name_steps.allow(client_ip(request)):
        return login_form(request, email, target, TOO_MANY_ATTEMPTS, 429)
    local_on = instance_settings.local_sign_in_enabled(db)
    if local == "1" and not local_on:  # /login?local=1: only a local admin with a password
        if _emergency_allowed(db, email):
            return _local_sign_in(request, db, email, password, target, emergency=True)
        return _refused(request, db, email, password, target, "local_sign_in_off", emergency=True)
    found = doors.door(db, email, ldap_on=sign_in_settings.load_ldap(db).enabled)
    if found.kind == "oidc":
        # Not a redirect: the page's CSP form-action 'self' stops a form's redirect to a provider
        # elsewhere (Chrome checks the redirects of a form too); a page that goes on by itself
        # (a refresh, a new navigation) and a link to it (the walk-through found it, review of plan 15).
        return login_form(request, email, target, step="away" if len(found.providers) == 1 else "choose",
                          choices=found.providers)
    if step == "name":
        return login_form(request, email, target, step="password")
    if found.kind == "ldap":
        return _ldap_sign_in(request, db, email, password, target)
    if found.kind == "local" and local_on:
        return _local_sign_in(request, db, email, password, target)
    return _refused(request, db, email, password, target, "local_sign_in_off" if found.kind == "local" else "no_way")


@router.post("/logout")
def logout(request: Request, _csrf: None = Depends(require_csrf), db: Session = Depends(get_db)) -> Response:
    response = RedirectResponse("/login", status_code=303)
    if request.state.session_id is None:
        # The cookie's session may still be valid: any database error while it was looked up
        # leaves the request anonymous. End it by its token, so signing out never only drops
        # the cookie (a copy of it would go on working).
        token = request.cookies.get(cookie_name(request, SESSION_COOKIE))
        if token:
            web_sessions.revoke_token(db, token)
            db.commit()
        clear_session_cookie(request, response)
        return response
    web_sessions.revoke(db, request.state.session_id)
    viewer = request.state.viewer
    audit.record(db, "user.logout", actor=db.get(User, viewer["id"]), actor_email=viewer["email"],
                 ip=client_ip(request))
    db.commit()
    clear_session_cookie(request, response)
    return response
