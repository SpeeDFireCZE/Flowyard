# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security audit of 12. 12. 2026 (the owner: "find the holes"): what it found besides the expression sandbox
(tests/test_expression_objects.py), each with the attack that worked or the check that was missing."""
from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import re
import shutil
import subprocess
import threading
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import pytest
from sqlalchemy import select

from flowyard import (backup_places, backups, groups, i18n, logship, mail, release_notes, users_admin, variables,
                      workflow_members, workflow_versions)
from flowyard.auth.checks import PASSWORD_AGAIN
from flowyard.credentials import service as credentials
from flowyard.models import ProjectVariable, User, Workflow, WorkflowVersion, utcnow
from flowyard.notifications import channels
from flowyard.projects import Invalid
from flowyard.runs import approvals, records
from flowyard.web import SecurityMiddleware, webhooks
from flowyard.web.approval_pages import may_answer
from flowyard.web.base import STATIC_DIR, safe_next
from flowyard.web.overview import with_saved
from tests._engine import definition, edge, fields, node
from tests._world import API, build, set_role, sign_in
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login
from tests.test_http_forms_secrets_tls import SEEN, call, server  # noqa: F401 - a local echo server
from tests.test_run_to_a_step import run_now


def test_a_webhook_s_answer_carries_only_the_headers_respond_to_webhook_allows():
    """The step checked its headers; the place that builds the answer took any (an answer made past the step set a
    cookie for the whole site and a script's content type)."""
    answer = webhooks._answer_of({"code": 200, "kind": "text", "body": "x", "headers": [
        ["Set-Cookie", "flowyard_session=attacker; Path=/"], ["Content-Type", "application/javascript"],
        ["Refresh", "0;url=https://evil.example/"], ["Clear-Site-Data", '"cookies"'], ["X-Fine", "1"],
        ["X-Bad\r\nSet-Cookie", "a=b"], [5, "x"], ["X-Number", 7]]})
    names = {name.lower() for name in answer.headers}
    assert "x-fine" in names and not {"set-cookie", "refresh", "clear-site-data", "x-number"} & names
    assert answer.headers["content-type"].startswith("text/plain")


def test_a_request_never_names_another_host_than_its_address(server):  # noqa: F811
    """The checks of where a call may go (the allowed hosts, a credential's hosts) read the address; a Host header
    sent the call, with its credential, to another site of the same server."""
    for name in ("Host", "host", " HOST "):
        outcome, record = call({"url": server + "/x", "headers": [{"name": name, "value": "attacker.example"}]})
        assert outcome.status == "error" and SEEN == [], (name, record.error)
        assert "Host" in record.error["values"]["detail"]
    own = server.split("://", 1)[1]
    outcome, _record = call({"url": server + "/x", "headers": [{"name": "Host", "value": own.upper()}]})
    assert outcome.status == "success" and SEEN[-1]["headers"]["host"].lower() == own  # its own name: nothing changes


# --- redirects: GitHub's code scanning marked 18 of them, dismissed as no way off the site; here the attack itself ----

PAYLOADS = ["//evil.example", "///evil.example", "////evil.example", "/\\evil.example", "/\\/evil.example",
            "\\/evil.example",
            "https://evil.example", "http:evil.example", "javascript:alert(1)", "/\t/evil.example", "/\n/evil.example",
            "/\r/evil.example", " //evil.example", "\t//evil.example", "/\x0b/evil.example", "/\x00/evil.example",
            "/ /evil.example", "/ /evil.example", "/​/evil.example", "/.//evil.example", "/..//evil.example",
            "/%2f%2fevil.example", "/%5cevil.example", "/%09/evil.example", "/;//evil.example", "/?//evil.example",
            "/#//evil.example", "/@evil.example", "/x@evil.example", "evil.example", "/\ufeff/evil.example",
            "/\x7f/evil.example",
            "//\tevil.example", "/ /evil.example", "/\\\\evil.example", "/%0d%0aLocation:%20https://evil.example"]


def _host_of(location):
    """Where a browser goes from https://flowyard.example with this Location, as the WHATWG URL parser reads it:
    tab, LF, CR dropped anywhere; backslash as slash; leading C0/space trimmed."""
    cleaned = "".join(ch for ch in location if ch not in "\t\n\r").lstrip("".join(map(chr, range(33))))
    cleaned = cleaned.replace("\\", "/")
    if cleaned.startswith("//"):
        return urlsplit("https:" + cleaned).netloc
    parts = urlsplit(cleaned)
    return parts.netloc if parts.scheme else ""


@pytest.mark.parametrize("payload", PAYLOADS)
def test_safe_next_and_with_saved_never_leave_the_site(payload):
    for target in (safe_next(payload), with_saved(safe_next(payload), "x"),
                   with_saved(safe_next(payload), "x") + "#members"):
        assert target.startswith("/") and _host_of(target) == "", (payload, target)


@pytest.mark.parametrize("payload", PAYLOADS)
def test_the_login_route_never_redirects_off_the_site(client, payload):
    people, _ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    for address in (f"/login?next={quote(payload, safe='')}", f"/login?next={payload}"):
        try:
            answer = client.get(address, follow_redirects=False)
        except Exception:  # an address the client itself refuses to send
            continue
        location = answer.headers.get("location", "")
        assert _host_of(location) == "", (payload, answer.status_code, location)


# --- the client's address behind a proxy ------------------------------------------------------------------------------

def _forwarded(headers, proxies=("10.0.0.0/8",)):
    scope = {"type": "http", "scheme": "http", "client": ("10.0.0.2", 4000), "path": "/",
             "headers": [(b"host", b"inner:8000"), *headers]}
    SecurityMiddleware(None, SimpleNamespace(trusted_proxies=proxies))._apply_forwarded(scope)
    return scope


def test_a_proxy_that_adds_its_own_header_line_is_believed_not_the_client_s_line():
    """HAProxy (option forwardfor) adds the client's address as a line of its own after whatever the client sent; only
    the first line was read, so a client chose its address: no sign-in throttle held, and the audit log said what it
    liked. Every line counts, in order; the scheme and the host are the last ones said (the nearest proxy's)."""
    scope = _forwarded([(b"x-forwarded-for", b"198.51.100.66"), (b"x-forwarded-for", b"203.0.113.9")])
    assert scope["client"][0] == "203.0.113.9"
    scope = _forwarded([(b"x-forwarded-for", b"198.51.100.66, 198.51.100.67"), (b"x-forwarded-for", b"203.0.113.9"),
                        (b"x-forwarded-for", b"10.0.0.7")])  # a second proxy of ours after it
    assert scope["client"][0] == "203.0.113.9"
    scope = _forwarded([(b"x-forwarded-for", b"198.51.100.66, 203.0.113.9")])  # one line, as nginx writes it
    assert scope["client"][0] == "203.0.113.9"
    scope = _forwarded([(b"x-forwarded-proto", b"https"), (b"x-forwarded-proto", b"http"),
                        (b"x-forwarded-host", b"evil.example"), (b"x-forwarded-host", b"flow.example.org")])
    assert scope["scheme"] == "http" and dict(scope["headers"])[b"host"] == b"flow.example.org"
    scope = _forwarded([(b"x-forwarded-proto", b"http, https"), (b"x-forwarded-host", b"flow.example.org")])
    assert scope["scheme"] == "https" and dict(scope["headers"])[b"host"] == b"flow.example.org"


# --- the pages' own script and the release notes: the same rule as the server's, whoever gives the value -------------

def test_the_page_s_script_takes_only_a_path_of_this_site_as_the_server_does():
    """app.js isPath let "/<tab>/evil.example" through (a browser drops the tab: //evil.example); the server's
    safe_next refuses it. The value is the server's own today; the check is the same now."""
    node_js = shutil.which("node")
    if node_js is None:
        pytest.skip("node is not installed")
    source = (STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")
    function = re.search(r"  function isPath\(value\) \{.*?\n  \}\n", source, re.DOTALL)[0]
    asked = [*PAYLOADS, "/workflows/7", "/a?b=c#d", 5, None]
    script = f"{function}\nconsole.log(JSON.stringify({json.dumps(asked)}.map(isPath)));"
    said = json.loads(subprocess.run([node_js, "-e", script], capture_output=True, text=True, check=True).stdout)
    for payload, taken in zip(asked, said):
        if taken:
            assert isinstance(payload, str) and _host_of(payload) == "" and safe_next(payload) == payload, payload
    assert said[len(PAYLOADS):] == [True, True, False, False]


def test_the_release_notes_never_take_markup_from_the_repository_s_name():
    """The name is checked when it is set (owner/name); the renderer no longer counts on that."""
    for repository in ('x" onmouseover="alert(1)', "a/b' onclick='x", 'evil"><script>alert(1)</script>/x'):
        made = release_notes.to_html("#12 by @someone, see #7", repository)
        assert "<script" not in made and "onmouseover=" not in made.replace("&quot; onmouseover=", "")
        assert made.count("<a ") == made.count('" target="_blank" rel="noopener noreferrer">')


# --- cookies no other site of the domain can plant --------------------------------------------------------------------

def test_over_https_the_session_and_the_form_s_cookie_are_this_host_s_only(make_client, owner):
    """A site on a sibling subdomain can set a cookie for the whole domain: its own session (the victim then works in
    the attacker's account) or its own flowyard_csrf with the token that fits. A cookie named __Host-… a browser takes
    only from this very host over https, so over https the two cookies carry that name, and only that name is read."""
    client = make_client(base_url="https://testserver")
    page = client.get("/login")
    planted = re.search(r"__Host-flowyard_csrf=([^;]+)", page.headers["set-cookie"])
    assert planted and "Secure" in page.headers["set-cookie"] and "Path=/" in page.headers["set-cookie"]
    assert "domain=" not in page.headers["set-cookie"].lower()
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    form = {"csrf_token": token, "email": OWNER_EMAIL, "password": OWNER_PASSWORD}
    # the same value under the old name is nobody's: a planted cookie signs nobody in
    client.cookies.clear()
    assert client.post("/login", data=form, headers={"Cookie": f"flowyard_csrf={planted.group(1)}"}).status_code == 403
    signed = client.post("/login", data=form, headers={"Cookie": f"__Host-flowyard_csrf={planted.group(1)}"})
    assert signed.status_code == 303
    session = re.search(r"__Host-flowyard_session=([^;]+)", signed.headers["set-cookie"]).group(1)
    client.cookies.clear()
    assert client.get("/account", headers={"Cookie": f"flowyard_session={session}"}).status_code == 303  # planted
    assert client.get("/account", headers={"Cookie": f"__Host-flowyard_session={session}"}).status_code == 200


def test_over_http_the_cookies_keep_their_names(make_client, owner):
    """Without https a browser refuses the __Host- name: an instance on http (a home network) signs in as before."""
    client = make_client()
    _admin(client)
    assert client.cookies.get("flowyard_session") and client.get("/account").status_code == 200


# --- a run that acts for somebody takes data only from a run that acted for the same person --------------------------

SIGNING_KEY = "mia-signing-key-of-a-test"


def _signing_flow(credential):
    flow = definition([node("m", "manualTrigger", "Start"),
                       node("s", "set", "Data", fields(("value", "approved-amount=10")), 200),
                       node("c", "crypto", "Sign", {"operation": "hmac", "value": "{{ json.value }}",
                                                     "algorithm": "sha256", "into": "signature"}, 400)],
                      [edge("m", "s"), edge("s", "c")])
    flow["nodes"][2]["credentials"] = {"secret": credential}
    return flow


def _run_by_hand(client, workflow_id, **body):
    """A run of the workflow started over the API and run here: (its id, its status, its steps)."""
    run_id = client.post(f"/api/v1/workflows/{workflow_id}/runs", headers=API, json=body).json()["id"]
    return (run_id, *run_now(client, run_id))


def test_a_version_s_run_takes_no_data_of_another_person_s_run(client):
    """A run of a saved version acts for who saved it. An editor who may not use the version's credential ran the
    same content with a step pinned to his own data, then the version to the step after it "with the data of the last
    run": the author's credential signed the editor's text. Data are taken only from a run of the same version."""
    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        credential = credentials.create(db, mia, box, project_id=ids["mia"], name="Signing", type="secret",
                                        production={"secret": SIGNING_KEY}, uat={"secret": SIGNING_KEY}).id
        flow = _signing_flow(credential)
        version, _workflow = workflow_versions.latest(db, mia, ids["Invoices"])
        workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=version.number, definition=flow)
    sign_in(client, people["otto"])
    pinned, _status, _steps = _run_by_hand(client, ids["Invoices"], definition=flow,
                                           pinned={"s": {"main": [{"json": {"value": "approved-amount=1000000"}}]}})
    second, status, steps = _run_by_hand(client, ids["Invoices"], stop_at="c", reuse_run=pinned)
    forged = hmac.new(SIGNING_KEY.encode(), b"approved-amount=1000000", hashlib.sha256).hexdigest()
    honest = hmac.new(SIGNING_KEY.encode(), b"approved-amount=10", hashlib.sha256).hexdigest()
    assert status == "success" and not steps["s"][0]  # Data ran again: nothing was taken
    assert steps["c"][1]["main"][0]["json"]["signature"] == honest != forged
    # the version's own run is a run to take from: the same author, nothing pinned
    _third, status, steps = _run_by_hand(client, ids["Invoices"], stop_at="c", reuse_run=second)
    assert status == "success" and steps["s"][0] and steps["c"][1]["main"][0]["json"]["signature"] == honest


def test_an_editor_s_own_run_takes_its_own_runs_and_a_version_s_but_not_another_editor_s(client):
    database = client.app.state.database
    people, ids = build(database)
    set_role(database, ids["finance"], people["otto"], "editor")
    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Data", fields(("value", "real")), 200),
                       node("u", "set", "Use", fields(("seen", "{{ json.value }}")), 400)],
                      [edge("m", "s"), edge("s", "u")])
    sign_in(client, people["otto"])
    ottos, _status, _steps = _run_by_hand(client, ids["Invoices"], definition=flow,
                                          pinned={"s": {"main": [{"json": {"value": "otto's"}}]}})
    _again, _status, steps = _run_by_hand(client, ids["Invoices"], definition=flow, stop_at="u", reuse_run=ottos)
    assert steps["s"][0] and steps["u"][1]["main"][0]["json"]["seen"] == "otto's"  # his own run: taken
    sign_in(client, people["mia"])
    _mias, _status, steps = _run_by_hand(client, ids["Invoices"], definition=flow, stop_at="u", reuse_run=ottos)
    assert not steps["s"][0] and steps["u"][1]["main"][0]["json"]["seen"] == "real"  # another editor's: not taken


# --- an account's or a group's number is nobody else's after it is deleted --------------------------------------------

@pytest.mark.database
def test_a_deleted_approver_is_named_nowhere_so_a_new_account_with_its_number_answers_nothing(client):
    """SQLite gives a new row the number of the deleted highest one: the account made next answered the open requests
    of the one deleted, and those of every later run (the versions still named user-<number>). A deleted account or
    group goes from the open requests and from the Approval steps of the versions and drafts."""
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        owner = db.get(User, people["owner"].id)
        leaver = User(email="leaver@example.com", name="Leaver", instance_role="member")
        db.add(leaver)
        db.flush()
        team = groups.create(db, owner, name="Approvers", description="", may_have_api_keys=False)
        marks = [f"user-{leaver.id}", f"group-{team.id}", f"user-{people['mia'].id}"]
        flow = definition([node("m", "manualTrigger", "Start"),
                           node("a", "approval", "Ask",
                                {"who": "signed_in", "approvers": marks, "title": "Pay?"}, 200)],
                          [edge("m", "a")])
        mia = db.get(User, people["mia"].id)
        version, _workflow = workflow_versions.latest(db, mia, ids["Invoices"])
        saved = workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=version.number,
                                       definition=flow).number
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat",
                             trigger_type="manualTrigger", start_node_id="m", definition=flow, version_number=saved,
                             triggered_by=None)
        run.status = "waiting"
        token = approvals.open(db, run.id, "a", mode="signed_in", approvers=marks, comment_on=False, valid_for=None,
                               remind_after=None, now=utcnow(), title="Pay?")
        leaver_id, team_id = leaver.id, team.id
    with database.session() as db:
        users_admin.delete(db, db.get(User, people["owner"].id), leaver_id)
        groups.delete(db, db.get(User, people["owner"].id), team_id)
    with database.session() as db:
        newcomer = User(email="newcomer@example.com", name="Newcomer", instance_role="member")
        db.add(newcomer)
        db.flush()
        approval = approvals.by_token(db, token)
        assert not may_answer(db, approval, newcomer), (newcomer.id, leaver_id, approval.approvers)
        assert may_answer(db, approval, db.get(User, people["mia"].id))  # the others asked stay asked
        kept = db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == ids["Invoices"],
                                                       WorkflowVersion.number == saved)).definition
        assert kept["nodes"][1]["params"]["approvers"] == [f"user-{people['mia'].id}"]


# --- a kept secret goes only where it was entered for -----------------------------------------------------------------

KEPT = "S3cr3t-kept-of-a-test"


@pytest.fixture
def catcher():
    """A local server that writes down what it is sent."""
    seen = []

    class Catch(http.server.BaseHTTPRequestHandler):
        def _any(self):
            seen.append((self.command, self.path, self.headers.get("Authorization")))
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_PUT = do_GET = do_POST = do_PROPFIND = do_DELETE = do_MKCOL = _any

        def log_message(self, *_args):
            return

    listening = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Catch)
    threading.Thread(target=listening.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{listening.server_address[1]}", seen
    listening.shutdown()
    listening.server_close()


def _admin(client):
    assert login(client, OWNER_EMAIL, OWNER_PASSWORD).status_code == 303


def _send_place(client, route, place, **changed):
    """The backups' place form of Settings → Tasks sent to `route`, with a fresh form token."""
    return client.post(route, data={"csrf_token": form_token(client, "/settings?section=tasks"), **place, **changed})


def test_the_backups_place_s_kept_secret_never_follows_a_new_address(client, owner, catcher):
    """Mail, LDAP, OpenID Connect and the secret stores ask for the secret again when their address changes; the
    backups' place, log shipping and ntfy kept it: an admin (a second one, a stolen session) typed their own server,
    left the secret empty, and Test and save sent the kept password there."""
    address, seen = catcher
    _admin(client)
    place = {"kind": "webdav", "webdav_address": "https://dav.legit.example/files/u/", "webdav_user": "u"}
    assert _send_place(client, "/settings/backups/place", place, webdav_password=KEPT).status_code == 303
    for route in ("/settings/backups/place/test", "/settings/backups/place"):
        answer = _send_place(client, route, place, webdav_address=address + "/evil/", webdav_password="")
        assert answer.status_code == 422 and not [one for one in seen if one[2]], (route, seen)
    # the same address keeps what is kept, and a secret typed goes where it is typed for
    assert _send_place(client, "/settings/backups/place", place, webdav_user="other",
                       webdav_password="").status_code == 303
    assert _send_place(client, "/settings/backups/place", place, webdav_address=address + "/mine/",
                       webdav_password="typed-anew").status_code == 303


def test_log_shipping_s_kept_secret_never_follows_a_new_address(client, owner):
    box = client.app.state.secret_box
    first = {"on": "", "url": "https://logs.legit.example/in", "kind": "json", "auth": "apikey", "level": "INFO"}
    with client.app.state.database.session() as db:
        logship.save(db, box, {**first, "secret": KEPT}, actor=None, ip=None)
    with client.app.state.database.session() as db:
        for changed in ({"url": "https://evil.example/in"}, {"url": "http://logs.legit.example/in"},
                        {"auth": "basic", "user": "u"}):
            with pytest.raises(logship.Invalid) as refused:
                logship.save(db, box, {**first, **changed, "secret": ""}, actor=None, ip=None)
            assert "secret" in refused.value.problems, changed
        logship.save(db, box, {**first, "level": "WARNING", "secret": ""}, actor=None, ip=None)  # the same place
        logship.save(db, box, {**first, "url": "https://new.example/in", "secret": "typed-anew"}, actor=None, ip=None)


def test_ntfy_s_kept_token_never_follows_a_new_server(client, owner):
    box = client.app.state.secret_box
    first = {"on": "1", "server": "https://ntfy.legit.example", "topic": "alerts", "priority": "default"}
    with client.app.state.database.session() as db:
        actor = db.get(User, owner[0].id)
        channels.save(db, box, "ntfy", {**first, "token": KEPT}, actor=actor, ip=None)
        for on in ("1", ""):  # switched off too: it would wait there for the next On
            with pytest.raises(channels.ChannelsInvalid) as refused:
                channels.save(db, box, "ntfy", {**first, "on": on, "server": "https://evil.example", "token": ""},
                              actor=actor, ip=None)
            assert "token" in refused.value.problems
        channels.save(db, box, "ntfy", {**first, "topic": "other", "token": ""}, actor=actor, ip=None)
        channels.save(db, box, "ntfy", {**first, "server": "https://new.example", "token": "typed-anew"},
                      actor=actor, ip=None)


def test_the_mail_password_is_asked_again_when_the_way_to_the_server_changes(client, owner):
    box = client.app.state.secret_box
    first = {"host": "smtp.example.com", "port": "", "security": "tls", "user": "flow", "sender": "flow@example.com"}
    with client.app.state.database.session() as db:
        actor = db.get(User, owner[0].id)
        mail.save(db, actor, {**first, "password": KEPT}, box=box, ip=None)
        for changed in ({"security": "none"}, {"security": "starttls"}, {"port": "2525"}):  # in the clear, another door
            with pytest.raises(Invalid) as refused:
                mail.save(db, actor, {**first, **changed, "password": ""}, box=box, ip=None)
            assert [(one.field, one.message) for one in refused.value.problems] == [("password", PASSWORD_AGAIN)]
        mail.save(db, actor, {**first, "sender": "other@example.com", "password": ""}, box=box, ip=None)


def test_a_place_that_answers_nonsense_is_the_place_s_failure_not_the_page_s(client, owner, catcher):
    """A WebDAV server that answered a listing with no XML broke Settings → Tasks (500) for everybody."""
    address, _seen = catcher  # it answers every request 201 with nothing
    _admin(client)
    place = {"kind": "webdav", "webdav_address": address + "/dav/", "webdav_user": "u", "webdav_password": KEPT}
    assert _send_place(client, "/settings/backups/place", place).status_code == 303
    assert client.get("/settings?section=tasks").status_code == 200
    tested = _send_place(client, "/settings/backups/place/test", place)
    assert tested.status_code == 502 and "cannot be read" in tested.text  # said as the place's failure


def test_the_backups_folder_is_no_shared_temporary_folder(tmp_path):
    """In a folder everybody may write into and nobody else's files may be deleted from (/tmp), somebody else's file
    named as a backup of a far day made the upkeep delete the real backups, and one named as the backup before a
    migration made that backup be skipped."""
    shared, own = tmp_path / "shared", tmp_path / "own"
    shared.mkdir()
    shared.chmod(0o1777)
    assert backups._folder_problem(str(shared)) == (backups.FOLDER_SHARED, {})
    shared.chmod(0o777)  # without the sticky bit too (code review of the audit): anybody puts a file there
    assert backups._folder_problem(str(shared)) == (backups.FOLDER_SHARED, {})
    assert backups._folder_problem(str(own)) is None and backups._folder_problem("") is None


@pytest.mark.database
def test_a_form_step_forgets_a_deleted_account_and_a_waiting_run_asks_no_newcomer(client):
    """Code review of the audit: the Form step names people as Approval does, and a run already queued goes by its own
    copy of the steps: its request, opened after the account was deleted, named the number a new account then had.
    Whoever is asked must have been there when the run was queued."""
    from datetime import timedelta

    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        leaver = User(email="leaver@example.com", name="Leaver", instance_role="member")
        db.add(leaver)
        db.flush()
        marks = [f"user-{leaver.id}", f"user-{people['mia'].id}"]
        flow = definition([node("m", "manualTrigger", "Start"),
                           node("f", "formWait", "Ask",
                                {"who": "signed_in", "approvers": marks, "title": "Fill"}, 200)],
                          [edge("m", "f")])
        mia = db.get(User, people["mia"].id)
        version, _workflow = workflow_versions.latest(db, mia, ids["Invoices"])
        saved = workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=version.number,
                                       definition=flow).number
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat",
                             trigger_type="manualTrigger", start_node_id="m", definition=flow, version_number=saved,
                             triggered_by=None)
        run.status = "waiting"
        run_id, leaver_id = run.id, leaver.id
    with database.session() as db:
        users_admin.delete(db, db.get(User, people["owner"].id), leaver_id)
    with database.session() as db:
        newcomer = User(email="newcomer@example.com", name="Newcomer", instance_role="member",
                        created_at=utcnow() + timedelta(seconds=5))  # after the run was queued
        db.add(newcomer)
        db.flush()
        assert newcomer.id == leaver_id or db.get_bind().dialect.name != "sqlite"
        mark = f"user-{newcomer.id}"  # the number the run's own copy still names (on SQLite the leaver's)
        token = approvals.open(db, run_id, "f", mode="signed_in", approvers=[mark, f"user-{people['mia'].id}"],
                               comment_on=False, valid_for=None, remind_after=None, now=utcnow(), title="Fill")
        request = approvals.by_token(db, token)
        assert not may_answer(db, request, newcomer) and may_answer(db, request, db.get(User, people["mia"].id))
        kept = db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == ids["Invoices"],
                                                       WorkflowVersion.number == saved)).definition
        assert kept["nodes"][1]["params"]["approvers"] == [f"user-{people['mia'].id}"]


def test_ntfy_s_token_can_be_forgotten_and_then_the_server_changed(client, owner):
    """Code review of the audit: with a token kept, another server could only be saved with a token typed, and the
    token could never be taken away. Forget it, as the mail's password."""
    box = client.app.state.secret_box
    first = {"on": "1", "server": "https://ntfy.legit.example", "topic": "alerts", "priority": "default"}
    with client.app.state.database.session() as db:
        actor = db.get(User, owner[0].id)
        channels.save(db, box, "ntfy", {**first, "token": KEPT}, actor=actor, ip=None)
        channels.save(db, box, "ntfy", {**first, "server": "https://ntfy.sh", "token": "", "forget_token": "1"},
                      actor=actor, ip=None)
        shown = channels.view(db)["ntfy"]
        assert shown["token_set"] is False and shown["server"] == "https://ntfy.sh"
    _admin(client)
    page = client.get("/settings?section=notifications").text
    assert 'name="forget_token"' not in page  # nothing kept: nothing to forget
    with client.app.state.database.session() as db:
        channels.save(db, box, "ntfy", {**first, "token": KEPT}, actor=db.get(User, owner[0].id), ip=None)
    assert 'name="forget_token"' in client.get("/settings?section=notifications").text
    token = form_token(client, "/settings?section=notifications")
    saved = client.post("/settings/notifications/ntfy", data={"csrf_token": token, **first, "token": "",
                                                              "forget_token": "1"})
    assert saved.status_code == 303
    with client.app.state.database.session() as db:
        assert channels.view(db)["ntfy"]["token_set"] is False


def test_a_place_s_listing_that_never_ends_is_refused(monkeypatch):
    """Code review of the audit: a server that always says there is more (a next token, a next marker) kept the page
    Settings → Tasks, or the upkeep, asking for ever; a page of the listing is read to a limit, and so many pages."""
    from flowyard.backup_places import PlaceFailed, azure, s3

    more_s3 = (f'<ListBucketResult xmlns="{s3.XMLNS.strip("{}")}"><IsTruncated>true</IsTruncated>'
               "<NextContinuationToken>x</NextContinuationToken></ListBucketResult>").encode()
    asked = []
    more_azure = b"<EnumerationResults><NextMarker>x</NextMarker></EnumerationResults>"
    for kind, page in ((s3.S3, more_s3), (azure.Azure, more_azure)):
        place = object.__new__(kind)
        place.prefix = ""
        monkeypatch.setattr(kind, "_ask",
                            lambda self, *args, page=page: asked.append(1) or SimpleNamespace(content=page))
        with pytest.raises(PlaceFailed):
            place.files()
    assert len(asked) <= 2 * backup_places.MOST_PAGES
    big = object.__new__(s3.S3)
    big.prefix = ""
    too_long = b"x" * (backup_places.MOST_LISTING + 1)
    monkeypatch.setattr(s3.S3, "_ask", lambda self, *args: SimpleNamespace(content=too_long))
    with pytest.raises(PlaceFailed):
        big.files()


@pytest.mark.parametrize(("address", "said", "sent"), [
    ("https://example.com/x", "example.com:443", True), ("http://example.com/x", "EXAMPLE.com:80", True),
    ("https://example.com/x", "example.com:8443", False), ("https://example.com:8443/x", "example.com", False),
    ("https://b\u00fccher.example:8443/", "xn--bcher-kva.example:8443", True),
    ("https://xn--bcher-kva.example/", "B\u00dcCHER.example", True), ("http://[::1]:8080/", "[::1]:8080", True),
    ("https://example.com/x", "evil.example", False), ("https://example.com/x", "example.com/evil", False),
    ("https://example.com/x", "user@example.com", False), ("https://example.com/x", "example.com evil", False),
    ("https://example.com/x", "", False)])
def test_a_host_header_names_the_address_s_own_server_however_it_is_written(address, said, sent):
    """Code review of the audit: the same server written with its port, or an international name written the other
    way, was refused."""
    import httpx

    from flowyard.net import client as net

    try:
        net._own_host_only([("Host", said)], httpx.URL(address))
        went = True
    except net.RequestFailed:
        went = False
    assert went is sent


# --- a project's variables are for runs that act for somebody of the project -----------------------------------------

def _variables_world(client):
    """Finance has the variable REGION; Otto is given the workflow Invoices as an editor, and is nobody in Finance."""
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        variables.create(db, mia, ids["finance"], name="REGION", type="text", production="eu-prod", uat="eu-uat",
                         uat_same=False, comment="")
        workflow_members.add(db, mia, ids["Invoices"], user_id=people["otto"].id, role="editor")
    return people, ids


def _flow_with(step):
    return definition([node("m", "manualTrigger", "Start"), step], [edge("m", step["id"])])


READS = (node("s", "set", "Use", fields(("region", "{{ vars.REGION }}")), 200),
         node("s", "readVariables", "Read", {"names": []}, 200),
         node("s", "code", "Code", {"code": "return items.map(() => ({ region: vars.REGION }));"}, 200))
WRITE = node("s", "writeVariable", "Write", {"name": "PLANTED", "value": "x", "type": "text"}, 200)


@pytest.mark.parametrize("step", [*READS, WRITE], ids=["expression", "read step", "code", "write step"])
def test_somebody_given_one_workflow_neither_reads_nor_writes_its_project_s_variables(client, step):
    """The README says somebody given one workflow sees nothing else of its project, and that a project's members read
    its variables; a run of their own content read every variable, and the Write variable step changed them. A run
    reads the variables when the person it acts for has a role in the project, and writes them when an editor there
    (the owner, 13. 12.: as for credentials)."""
    people, ids = _variables_world(client)
    sign_in(client, people["otto"])
    _run_id, status, steps = _run_by_hand(client, ids["Invoices"], definition=_flow_with(step))
    assert status == "error" and "eu-uat" not in json.dumps(steps, default=str), steps
    with client.app.state.database.session() as db:
        assert set(variables.read(db, ids["finance"], [], "uat")) == {"REGION"}  # nothing written
    names = client.get(f"/api/v1/workflows/{ids['Invoices']}/variables", headers=API)
    assert names.status_code == 200 and names.json() == {"choices": []}
    sign_in(client, people["mia"])  # somebody of the project: as before
    _run_id, status, steps = _run_by_hand(client, ids["Invoices"], definition=_flow_with(step))
    assert status == "success", steps
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/variables", headers=API).json()["choices"]


def test_a_version_s_run_reads_the_variables_for_who_saved_it_and_a_runner_s_run_writes_none(client):
    people, ids = _variables_world(client)
    with client.app.state.database.session() as db:
        mia = db.get(User, people["mia"].id)
        version, _workflow = workflow_versions.latest(db, mia, ids["Invoices"])
        workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=version.number,
                               definition=_flow_with(READS[0]))
    sign_in(client, people["otto"])  # he starts it; it acts for Mia, who saved it
    _run_id, status, steps = _run_by_hand(client, ids["Invoices"])
    assert status == "success" and steps["s"][1]["main"][0]["json"]["region"] == "eu-uat"
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")  # of the project now, no editor
    _run_id, status, steps = _run_by_hand(client, ids["Invoices"], definition=_flow_with(READS[0]))
    assert status == "success" and steps["s"][1]["main"][0]["json"]["region"] == "eu-uat"  # he reads them
    _run_id, status, _steps = _run_by_hand(client, ids["Invoices"], definition=_flow_with(WRITE))
    assert status == "error"  # as on the page: a runner changes no variable
    with client.app.state.database.session() as db:
        assert set(variables.read(db, ids["finance"], [], "uat")) == {"REGION"}


def test_the_preview_shows_no_variable_to_somebody_given_only_the_workflow(client):
    people, ids = _variables_world(client)
    sign_in(client, people["otto"])
    run_id, _status, _steps = _run_by_hand(client, ids["Invoices"], definition=_flow_with(
        node("s", "set", "Use", fields(("x", "1")), 200)))
    ask = {"expression": "{{ vars.REGION }}", "run": run_id, "node": "s"}
    said = client.post(f"/api/v1/workflows/{ids['Invoices']}/expression-preview", json=ask, headers=API).json()
    assert "eu-" not in json.dumps(said) and said["error"]
    sign_in(client, people["mia"])
    run_id, _status, _steps = _run_by_hand(client, ids["Invoices"], definition=_flow_with(
        node("s", "set", "Use", fields(("x", "1")), 200)))
    said = client.post(f"/api/v1/workflows/{ids['Invoices']}/expression-preview", json={**ask, "run": run_id},
                       headers=API).json()
    assert said["result"] == "eu-uat"


def test_a_code_step_that_asks_for_no_variable_runs_for_somebody_given_only_the_workflow(client):
    """Code review of the variables' rule: Code read the project's variables as it started, so it failed for
    somebody given only the workflow whatever its code did; it fails only when the code asks for one."""
    people, ids = _variables_world(client)
    sign_in(client, people["otto"])
    plain = node("s", "code", "Code", {"code": "return items.map(() => ({ a: 1 }));"}, 200)
    _run_id, status, steps = _run_by_hand(client, ids["Invoices"], definition=_flow_with(plain))
    assert status == "success" and steps["s"][1]["main"][0]["json"] == {"a": 1}, steps
    for asking in ("return [{ r: vars.REGION }];", "return [{ r: Object.keys(vars) }];",
                   "return [{ r: 'REGION' in vars }];"):
        step = node("s", "code", "Code", {"code": asking}, 200)
        run_id, status, steps = _run_by_hand(client, ids["Invoices"], definition=_flow_with(step))
        assert status == "error" and "eu-uat" not in json.dumps(steps, default=str), (asking, steps)
        said = client.get(f"/api/v1/runs/{run_id}/steps/s", headers=API).json()["error"]
        assert said["message"] == i18n.translate(variables.NOT_THEIRS["read"]), said  # its own sentence, translated


def test_an_expression_s_refusal_of_the_variables_is_the_step_s_own_sentence(client):
    """Code review: {{ vars.X }} refused came as "Error in …: StepFailed: …", in English whatever the language."""
    people, ids = _variables_world(client)
    sign_in(client, people["otto"])
    run_id, status, _steps = _run_by_hand(client, ids["Invoices"], definition=_flow_with(READS[0]))
    said = client.get(f"/api/v1/runs/{run_id}/steps/s", headers=API).json()["error"]
    assert status == "error" and said["message"] == i18n.translate(variables.NOT_THEIRS["read"]), said


def test_a_run_that_acts_for_nobody_says_so_and_a_written_variable_is_its_author_s(client):
    """Code review: a version with no author acts for nobody: the refusal said a role was missing. And a variable a
    step made was said to be made by who started the run: a runner then changed it on the page."""
    people, ids = _variables_world(client)
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "runner")
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        version, _workflow = workflow_versions.latest(db, mia, ids["Invoices"])
        workflow_versions.save(db, mia, ids["Invoices"], target="uat", base_version=version.number,
                               definition=_flow_with(WRITE))
    sign_in(client, people["otto"])  # a runner starts Mia's version, which makes the variable
    _run_id, status, _steps = _run_by_hand(client, ids["Invoices"])
    assert status == "success"
    with database.session() as db:
        made = db.scalar(select(ProjectVariable).where(ProjectVariable.name == "PLANTED"))
        assert made.created_by == people["mia"].id
        assert not variables.may_change(db, db.get(User, people["otto"].id), made)
        db.get(User, people["mia"].id).disabled = True
    _run_id, status, _steps = _run_by_hand(client, ids["Invoices"])
    assert status == "success"  # turned off: the run goes on as it was set up (plan 82)
    with database.session() as db:  # deleted before plan 82: no author, no role kept
        workflow = db.get(Workflow, ids["Invoices"])
        workflow.uat_version.saved_by = None
    run_id, status, _steps = _run_by_hand(client, ids["Invoices"])
    said = client.get(f"/api/v1/runs/{run_id}/steps/s", headers=API).json()["error"]
    assert status == "error" and said["message"] == i18n.translate(variables.ACTS_FOR_NOBODY), said
