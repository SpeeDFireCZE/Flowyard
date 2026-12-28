# SPDX-License-Identifier: AGPL-3.0-or-later
"""Credentials, the vaults that keep them and what asks a service with them (audit of 24. 12. 2026, area A8): nobody
takes a value that is not theirs, no value is lost on its way, a service that does not answer holds nobody up, and what
goes wrong is said without a secret."""
from __future__ import annotations

import html
import re
import socket
import threading
import time

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import event, select

from flowyard import mail, project_members, projects, workflow_versions, workflows
from flowyard.credentials import access, kinds, runtime, service, sharing
from flowyard.engine import walk
from flowyard.models import Credential, CredentialMember, Group, User
from flowyard.net import client
from flowyard.projects import MAX_ID
from flowyard.secret_box import SecretBox
from tests._engine import context, definition, edge, node
from tests._speed import slower
from tests._world import API, build, set_role, sign_in
from tests.fakes import smtp
from tests.fakes.http import Handler, serving
from tests.test_credentials import world  # noqa: F401 - the fixture

BOX = SecretBox(Fernet.generate_key().decode())


class Hello(Handler):
    def do_GET(self):
        self.answer(200, {"sent": self.headers.get("Authorization")})


# --- what a call that failed says ------------------------------------------------------------------------------------

def _called(host, kind, values, **params):
    """HTTP Request with a credential: (its outcome, its record)."""
    given = runtime.Values(values, ["127.0.0.1"], kind, "Key", "uat")
    flow = definition([node("m", "manualTrigger", "Start"),
                       {**node("h", "httpRequest", "Call", {"url": f"http://{host}/", **params}, 200),
                        "credentials": {"auth": 1}}], [edge("m", "h")])
    found = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}], on_step=found.append,
                       context=context(credential=lambda _id: given, allowed_hosts=[host]))
    return outcome, found[-1]


def test_the_line_break_at_the_end_of_a_token_is_no_part_of_it():
    with serving(Hello) as host:
        outcome, record = _called(host, "bearer", {"token": "t0ken-of-a-file\n"})
    assert outcome.status == "success", record.error
    assert record.outputs["main"][0]["json"]["body"] == {"sent": "Bearer t0ken-of-a-file"}


@pytest.mark.parametrize("token", ["T0P" + "s3cret." * 60 + "\nmore", "T0Ps3cret\x0bmore", "T0Ps3cret-žluť"])
def test_a_token_no_header_can_carry_is_not_quoted(token):
    """The library's own error holds the value, as Python writes bytes; cut to 300 characters, nothing found it."""
    with serving(Hello) as host:
        outcome, record = _called(host, "bearer", {"token": token})
    assert outcome.status == "error" and "T0P" not in str((outcome, record))
    assert (record.error["message"], record.error["values"]) == (client.MESSAGES["bad_header"], {"header": "Authorization"})


def test_a_secret_is_hidden_before_its_error_is_cut():
    long = "T0P" + "s3cret." * 200
    failed = client.RequestFailed("bad_url", url="ftp://" + "x" * 180 + long)
    said = runtime.request_failed(failed, [long])
    assert said.message == client.MESSAGES["bad_url"] and "T0P" not in str(said.values)
    assert len(runtime.request_failed(client.RequestFailed("failed", detail="x" * 5000), []).values["detail"]) == 500


def test_a_server_that_sends_a_byte_at_a_time_is_left_at_the_end_of_the_time():
    """The library starts its time anew with every piece: such a server held a thread for as long as it liked."""
    listening = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def drip():
        taken, _address = listening.accept()
        with taken:
            taken.recv(4096)
            try:
                for sign in "HTTP/1.1 200 OK\r\nX-Slow: " + "a" * 1000:
                    if stop.wait(0.05):
                        return
                    taken.sendall(sign.encode())
            except OSError:
                return

    threading.Thread(target=drip, daemon=True).start()
    host, began = f"127.0.0.1:{listening.getsockname()[1]}", time.monotonic()
    try:
        with pytest.raises(client.RequestFailed) as failed:
            client.send("GET", f"http://{host}/", params=[], headers=[], timeout=0.5, allowed=[host])
    finally:
        stop.set()
        listening.close()
    assert failed.value.kind == "timeout" and time.monotonic() - began < 5 * slower()


# --- who has what -----------------------------------------------------------------------------------------------------

def make(database, people, ids, who="mia", project="finance", box=BOX, **more) -> int:
    fields = {"name": "Pay", "type": "bearer", "production": {"token": "s3cret-tok"}, "production_hosts": "api.example.com",
              **more}
    with database.session() as db:
        return service.create(db, people[who], box, project_id=ids[project], **fields).id


def problems(refused) -> list[tuple[str | None, str]]:
    return [(one.field, one.message) for one in refused.value.problems]


def test_who_left_a_project_does_not_list_the_credentials_they_made_there(world):  # noqa: F811
    """The single look said no, the list went on: its condition held for anybody with a credential of their own."""
    database, people, ids = world
    set_role(database, ids["finance"], people["otto"], "editor")
    made = make(database, people, ids, "otto", name="Bank of Finance", production_hosts="internal.bank.example.com")
    own = make(database, people, ids, "otto", "otto", name="His own")
    with database.session() as db:
        assert {one.id for one in service.list_visible(db, people["otto"])} == {made, own}
        [row] = [one for one in project_members.list(db, people["owner"], ids["finance"]) if one.name == "Otto"]
        project_members.remove(db, people["owner"], ids["finance"], row.id)
    with database.session() as db:
        assert [one.id for one in service.list_visible(db, people["otto"])] == [own]


def test_the_list_and_the_single_look_say_the_same(world):  # noqa: F811
    """Over every person, role and grant there is: what one lists is what one may open."""
    database, people, ids = world
    made = [make(database, people, ids, who, project, name=f"{who} in {project}") for who, project in (
        ("mia", "finance"), ("mia", "mia"), ("otto", "otto"), ("owner", "finance"))]
    with database.session() as db:
        db.add(Group(name="Ops", name_key="ops", description=""))
        sharing.share(db, people["mia"], made[1], user_id=people["otto"].id, role="user")
    for role in ("viewer", "editor", None):
        if role:
            set_role(database, ids["finance"], people["otto"], role)
        for person in people.values():
            with database.session() as db:
                viewer = db.get(User, person.id)
                listed = {one.id for one in service.list_visible(db, viewer)}
                assert listed == {one for one in made if access.may_read(db, viewer, db.get(Credential, one))}, person.name


def test_sharing_tells_nothing_of_accounts_that_are_turned_off(client):
    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    made = make(database, people, ids, box=box)
    with database.session() as db:
        sharing.share(db, people["owner"], made, user_id=people["admin"].id, role="user")
    with database.session() as db:
        db.get(User, people["otto"].id).disabled = db.get(User, people["admin"].id).disabled = True
    sign_in(client, people["mia"])
    page = f"/api/v1/credentials/{made}/members"
    off, nobody = (client.post(page, json={"user_id": one, "role": "user"}, headers=API) for one in (people["otto"].id, 999))
    assert (off.status_code, off.json()) == (nobody.status_code, nobody.json()) and off.status_code == 422
    assert [one["user_id"] for one in client.get(page).json()] == [people["mia"].id]
    assert "Adam" not in client.get(f"/credentials/{made}").text
    sign_in(client, people["owner"])
    assert len(client.get(page).json()) == 2  # an admin of the instance sees them


def test_two_at_once_are_one_grant_and_one_name(world, monkeypatch):  # noqa: F811
    database, people, ids = world
    made = make(database, people, ids)
    real = sharing._given

    def between(db, credential_id, user_id, group_id):
        found = real(db, credential_id, user_id, group_id)
        monkeypatch.setattr(sharing, "_given", real)
        with database.session() as other:
            sharing.share(other, people["mia"], credential_id, user_id=user_id, role="user")
        return found

    monkeypatch.setattr(sharing, "_given", between)
    with database.session() as db:
        db.commit()
        row = sharing.share(db, people["mia"], made, user_id=people["otto"].id, role="owner")
        assert row.role == "owner"
    with database.session() as db:
        assert len(db.scalars(select(CredentialMember).where(CredentialMember.user_id == people["otto"].id)).all()) == 1
    monkeypatch.setattr(service, "_name_taken", lambda *_args: False)  # the other one's is not there yet
    with pytest.raises(projects.Invalid) as refused:
        make(database, people, ids)
    assert problems(refused) == [("name", service.NAME_TAKEN)]
    second = make(database, people, ids, name="Second")
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.update(db, people["mia"], BOX, second, name="Pay")
    assert problems(refused) == [("name", service.NAME_TAKEN)]


@pytest.mark.database
def test_an_id_no_row_can_have_is_said_as_an_unknown_one(client):
    """PostgreSQL refuses to compare a number past its integer: each of these was a 500."""
    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    made, big = make(database, people, ids, box=box), MAX_ID + 1
    sign_in(client, people["mia"])
    body = {"project": ids["finance"], "name": "New", "type": "bearer", "production": {"token": "t"},
            "production_hosts": "api.example.com"}
    assert client.get(f"/credentials?workflow={big}").status_code == 200
    for more in ({"store": big}, {"workflow": big}):
        assert client.post("/api/v1/credentials", json={**body, **more}, headers=API).status_code == 422, more
    for more in ({"user_id": big}, {"group_id": big}):
        answer = client.post(f"/api/v1/credentials/{made}/members", json={"role": "user", **more}, headers=API)
        assert answer.status_code == 422, more
    assert client.delete(f"/api/v1/credentials/{made}/members/{big}", headers=API).status_code == 404
    with database.session() as db, pytest.raises(walk.StepFailed) as failed:
        runtime.reader(db, box, people["mia"], "uat", big, None)
    assert failed.value.message == runtime.NOT_THERE


def test_an_owner_by_sharing_changes_a_credential_of_one_workflow(client):
    """The form sends the workflow it is of, which they do not see: only opening it to the project was let through."""
    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    made = make(database, people, ids, box=box, for_whole_project=False, workflow_id=ids["Invoices"])
    with database.session() as db:
        sharing.share(db, people["mia"], made, user_id=people["otto"].id, role="owner")
    sign_in(client, people["otto"])
    page = client.get(f"/credentials/{made}").text
    assert "Invoices" not in page and "Only for one workflow" in page  # it names no workflow he does not see
    form = page[page.index(f'action="/credentials/{made}"'):]
    chosen = re.search(r'<option value="(\d+)" selected>Only for one workflow</option>', form).group(1)
    saved = client.post(f"/credentials/{made}", data={
        "csrf_token": re.search(r'name="csrf_token" value="([^"]+)"', page).group(1), "name": "Pay", "workflow": chosen,
        "store": "", "production_token": "another-tok", "production_hosts": "api.example.com"}, follow_redirects=False)
    assert saved.status_code == 303
    with database.session() as db:
        kept = db.get(Credential, made)
        assert kept.workflow_id == ids["Invoices"]
        assert runtime.reader(db, box, people["mia"], "production", made, ids["Invoices"])()["token"] == "another-tok"


# --- what a form gives ------------------------------------------------------------------------------------------------

def test_a_refused_edit_comes_back_as_it_was_typed(client):
    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    made = make(database, people, ids, box=box)
    sign_in(client, people["mia"])
    page = client.get(f"/credentials/{made}").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    given = {"csrf_token": token, "name": "Renamed", "whole_project": "on", "store": "", "production_token": "typed-s3cret",
             "production_hosts": "api.example.com\nhttp://wrong", "uat_uses_production": "on"}
    refused = client.post(f"/credentials/{made}", data=given)
    form = refused.text[refused.text.index(f'action="/credentials/{made}"'):]
    form = html.unescape(form[:form.index("</form>")])
    assert refused.status_code == 422 and 'value="Renamed"' in form and "http://wrong" in form
    assert re.search(r'name="uat_uses_production" checked', form) and "typed-s3cret" not in refused.text


def test_share_with_nobody_chosen_says_so_at_its_field(client):
    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    made = make(database, people, ids, box=box)
    sign_in(client, people["mia"])
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get(f"/credentials/{made}").text).group(1)
    answer = client.post(f"/credentials/{made}/members", data={"csrf_token": token, "member": "", "role": "user"})
    assert answer.status_code == 422 and "Choose a user or a group." in answer.text


def test_a_value_the_kind_does_not_have_is_refused(world):  # noqa: F811
    """{"hostkey": …} made an SSH credential that takes any server's key."""
    database, people, ids = world
    with pytest.raises(projects.Invalid) as refused:
        make(database, people, ids, type="ssh", production={"host": "h", "user": "u", "password": "p", "hostkey": "SHA256:x"})
    assert problems(refused) == [("production.hostkey", kinds.NOT_ITS_FIELD)]


@pytest.mark.parametrize(("kind", "values", "field"), [
    ("oauth2", {"token_url": "https://id.example.com:99999/token"}, "token_url"),
    ("oauth2", {"token_url": "id.example.com/token"}, "token_url"),
    ("oauth2", {"authorization_url": "http://[::1"}, "authorization_url"),
    ("ntfy", {"server": "https://ntfy.example.com:70000"}, "server"),
    ("jira_dc", {"address": "https://jira.example.com:99999/jira"}, "address")])
def test_an_address_that_is_none_is_refused_when_it_is_typed(world, kind, values, field):  # noqa: F811
    database, people, ids = world
    whole = {"oauth2": {"grant": "authorization_code", "authorization_url": "https://id.example.com/a",
                        "token_url": "https://id.example.com/token", "client_id": "c", "client_secret": "s"},
             "ntfy": {"topic": "t"}, "jira_dc": {"token": "t"}}[kind]
    with pytest.raises(projects.Invalid) as refused:
        make(database, people, ids, type=kind, production={**whole, **values})
    assert [one for one, _message in problems(refused)] == [f"production.{field}"]


def test_a_long_list_of_hosts_is_counted_before_it_is_looked_at(client):
    """Two megabytes of them kept the server busy for ten minutes."""
    people, ids = build(client.app.state.database)
    sign_in(client, people["mia"])
    body = {"project": ids["mia"], "name": "Many", "type": "bearer", "production": {"token": "t"}}
    began = time.monotonic()
    many = client.post("/api/v1/credentials", headers=API,
                       json={**body, "production_hosts": "\n".join(f"h{number}" for number in range(200_000))})
    assert many.status_code == 422 and time.monotonic() - began < 5 * slower()
    same = client.post("/api/v1/credentials", headers=API, json={**body, "production_hosts": "one.example.com\n" * 50_000})
    assert same.status_code == 201 and same.json()["production_hosts"] == ["one.example.com"]
    names = client.post("/api/v1/credentials", headers=API, json={
        **body, "name": "Other", "references": {"production": {f"n{number}": "x" for number in range(100_000)}}})
    assert names.status_code == 422 and len(names.content) < 10_000


# --- with a workflow --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("length", [96, 97, 100])
def test_a_workflow_moves_with_a_credential_of_a_long_name(world, length):  # noqa: F811
    """The number of a second one was cut off with the name, and the same name tried for ever."""
    database, people, ids = world
    for project, more in (("mia", {}), ("finance", {"for_whole_project": False, "workflow_id": ids["Invoices"]})):
        make(database, people, ids, project=project, name="n" * length, **more)
    with database.session() as db:
        workflows.move(db, people["mia"], ids["Invoices"], ids["mia"])
    with database.session() as db:
        names = sorted(db.scalars(select(Credential.name).where(Credential.project_id == ids["mia"])))
    assert len(names) == 2 and all(len(one) <= 100 for one in names) and [one for one in names if one.endswith(" (2)")]


def test_the_dialog_delete_counts_no_workflow_in_the_trash_and_asks_once(world):  # noqa: F811
    database, people, ids = world
    made, other = make(database, people, ids), make(database, people, ids, name="Other")
    flow = definition([node("m", "manualTrigger", "Start"),
                       {**node("h", "httpRequest", "Call", {"url": "https://api.example.com"}, 200),
                        "credentials": {"auth": made}}], [edge("m", "h")])
    with database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=flow)
    with database.session() as db:
        assert [service.named_by(db, db.get(Credential, one)) for one in (made, other)] == [1, 0]
        workflows.delete(db, people["mia"], ids["Invoices"])
        assert service.named_by(db, db.get(Credential, made)) == 0


def test_a_page_of_a_credential_does_not_ask_for_each_workflow(client):
    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    made = make(database, people, ids, box=box)
    sign_in(client, people["mia"])
    asked = []
    event.listen(database.engine, "before_cursor_execute", lambda *args: asked.append(args[2]))
    counts = []
    for round_ in range(2):
        asked.clear()
        assert client.get(f"/credentials/{made}").status_code == 200
        counts.append(len(asked))
        with database.session() as db:
            for number in range(20):
                workflows.create(db, people["mia"], name=f"Flow {round_} {number}", project_id=ids["finance"])
    assert counts[0] == counts[1] < 60, counts


@pytest.mark.parametrize("who", ["mia", "owner"])
def test_the_lists_do_not_ask_for_each_credential(client, who):
    """The API's list and the editor's choice asked six and three questions for each: with a thousand and a half of them
    the window of a step waited a second and a half."""
    database, box = client.app.state.database, client.app.state.secret_box
    people, ids = build(database)
    sign_in(client, people[who])
    asked, counts = [], []
    event.listen(database.engine, "before_cursor_execute", lambda *args: asked.append(args[2]))
    for many in (1, 12):
        for number in range(many):
            make(database, people, ids, box=box, name=f"Key {many} {number}")
        for address in ("/api/v1/credentials", f"/api/v1/workflows/{ids['Invoices']}/credentials?types=bearer"):
            asked.clear()
            answer = client.get(address)
            counts.append(len(asked))
            assert answer.status_code == 200 and answer.text.count('"Key 12 ') == (12 if many == 12 else 0)
    assert counts[:2] == counts[2:] and max(counts) < 15, counts


# --- mail -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("offered", ["PLAIN", "LOGIN"])
def test_a_mail_password_may_have_accents(world, monkeypatch, offered):  # noqa: F811
    database, people, _ids = world
    smtp.RECEIVED.clear()
    monkeypatch.setattr(smtp, "OFFERED", offered)
    server, port = smtp.start()
    try:
        with database.session() as db:
            mail.save(db, people["owner"], {"host": "127.0.0.1", "port": str(port), "security": "none", "user": "žofie",
                                            "sender": "flowyard@example.com", "password": "heslo-žluťoučký"}, box=BOX, ip=None)
        with database.session() as db:
            mail.deliver(db, mail.Letter("ada@example.com", "Subject", "Text"), box=BOX)
    finally:
        server.shutdown()
        server.server_close()
    assert smtp.RECEIVED[0]["auth"] == ["žofie".encode(), "heslo-žluťoučký".encode()]


@pytest.mark.parametrize(("typed", "address"), [
    ("ops@.example.com", None), ("a@b..com", None), ("ops@háčky.example", "ops@xn--hky-ela4t.example"),
    ('"Ops" <ops@example.com>', "ops@example.com")])
def test_an_odd_address_is_said_and_an_international_one_goes_as_servers_take_it(typed, address):
    found = mail._one_address(typed)
    assert (found and found.addr_spec) == address
