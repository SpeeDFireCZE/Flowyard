# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pages (audit of 24. 12. 2026): a refused form comes back with every tick and list as it was sent and says what is
wrong at its field; no browser puts a person's own sign-in into a credential; what cannot be brought back is asked about
first; a page tells nobody another's email, and writes out the signs that turn a text round."""
from __future__ import annotations

import collections
import html
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import flowyard
from flowyard import api_keys, i18n, instance_settings, text_keys, variables
from flowyard.auth import settings as sign_in_settings
from flowyard.models import Approval, Setting
from flowyard.notifications import channels, events
from flowyard.runs import approvals
from flowyard.secrets import connections
from flowyard.web import overview
from flowyard.web.settings import page as settings_page
from tests._world import set_role, sign_in
from tests.conftest import form_token
from tests.test_approval_pages import _answer, _request, _stored
from tests.test_custom_step_format import CLOUDFLARE
from tests.test_custom_steps_page import _install
from tests.test_form_pages import FORM, GOOD, token
from tests.test_forms import Page
from tests.test_notification_channels import service, smtp_server  # noqa: F401 - fixtures
from tests.test_webhooks import deploy

FLOWYARD = Path(flowyard.__file__).resolve().parent
ROOT = FLOWYARD.parent
SETTINGS = ("interface", "users", "groups", "sign-in", "email", "notifications", "api", "secret-stores", "runs", "tasks",
            "database", "log", "updates", "trash")


def _page(client, path: str) -> Page:
    answer = client.get(path)
    assert answer.status_code == 200, (path, answer.status_code)
    return Page(answer.text)


def _send(client, path: str, page: str, **data):
    return client.post(path, data={"csrf_token": form_token(client, page), **data}, follow_redirects=False)


def _chosen(page: Page, name: str) -> list[str | None]:
    """The options that stand chosen in the list `name`."""
    select = page.find("select", name=name)[0]
    return [one.attrs["value"] for one in page.find("option") if select in one.parents and "selected" in one.attrs]


def _dialog(page: Page, dialog: str):
    found = page.by_id(dialog)
    assert found is not None and found.tag == "dialog", dialog
    return found


# --- the browser's own saved sign-in (A11-01, 16) ---------------------------------------------------------------------

def _passwords():
    for path in sorted([*(FLOWYARD / "templates").rglob("*.html"), *(ROOT / "frontend" / "src").rglob("*.vue")]):
        text = re.sub(r"\{#.*?#\}|<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.S)
        for one in re.findall(r"<input[^>]*type=\"password\"[^>]*>", text, flags=re.S):
            yield path.name, one
        for one in re.findall(r"\{\{-? *field\((?:[^()]|\([^()]*\))*\)", text, flags=re.S):
            if 'type="password"' in one:
                yield path.name, one


@pytest.mark.guard
def test_a_password_field_says_whose_password_it_takes():
    """autocomplete="off" on a password is passed over by browsers: they filled in the person's own sign-in to Flowyard,
    and Save stored it over the credential's."""
    found = list(_passwords())
    assert len(found) > 15
    takes = re.compile(r"""autocomplete["']?[=:] ?["'](?:new|current)-password""")
    assert [one for one in found if not takes.search(one[1]) and ("<input" in one[1] or "autocomplete" in one[1])] == []
    # a field() that says nothing of it gets new-password from the macro itself (test_a_credential_s_password_is_a_new_one)


def test_a_credential_s_password_is_a_new_one(world):
    client, people, _ids = world
    sign_in(client, people["owner"])
    fields = [one for path in ("/credentials", "/settings?section=secret-stores")
              for one in _page(client, path).find("input", type="password")]
    assert len(fields) > 10 and {one.attrs.get("autocomplete") for one in fields} == {"new-password"}
    # My account: the browser's saved name finds a field of its own, not the filter of the projects above the password
    (whose,) = [one for one in _page(client, "/account").find("input", autocomplete="username") if one.attrs.get("value")]
    assert whose.attrs["value"] == people["owner"].email


# --- a refused form comes back as it was sent (A11-02, 05) --------------------------------------------------------------

@pytest.mark.parametrize("sent,ticked", [({}, False), ({"end_keys": "1"}, True)])
def test_a_refused_password_change_leaves_the_keys_as_they_were_chosen(world, sent, ticked):
    client, people, _ids = world
    with client.app.state.database.session() as db:
        api_keys.create_personal(db, db.merge(people["owner"]), name="Mine")
        db.commit()
    sign_in(client, people["owner"])
    assert "checked" in _page(client, "/account").field_named("end_keys").attrs  # nobody chose yet
    refused = _send(client, "/account/password", "/account", current_password="not it", new_password="another-password-1",
                    new_password_again="another-password-1", **sent)
    assert refused.status_code == 422
    assert ("checked" in Page(refused.text).field_named("end_keys").attrs) is ticked


def test_a_refused_credential_keeps_what_was_chosen_in_its_lists(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    refused = _send(client, "/credentials", "/credentials", project=str(ids["finance"]), name="", type="postgres",
                    whole_project="on", production_host="db.example.com", production_database="shop", production_user="shop",
                    production_password="s3cret", production_ssl="verify-full", uat_ssl="disable")
    assert refused.status_code == 422 and "s3cret" not in refused.text
    page = Page(refused.text)
    assert _chosen(page, "production_ssl") == ["verify-full"] and _chosen(page, "uat_ssl") == ["disable"]


def _provider(client, admin) -> int:
    with client.app.state.database.session() as db:
        made = sign_in_settings.save_provider(
            db, db.merge(admin), None,
            {"name": "Keycloak", "issuer": "https://id.example.com/realms/acme", "client_id": "flowyard", "client_secret": "x" * 20,
             "internal_url": "http://keycloak.auth.svc:8080", "scopes": "openid", "groups_claim": "groups"},
            box=client.app.state.secret_box, public_origin="https://flowyard.example.com", ip=None).id
        db.commit()
        return made


def test_a_refused_provider_keeps_its_internal_address_off(world):
    client, people, _ids = world
    made = _provider(client, people["owner"])
    sign_in(client, people["owner"])
    at = f"/settings/sign-in/providers/{made}"


    def box(page):
        return next(one for one in page.find("input", name="use_internal") if any(form.attrs.get("action") == at for form in one.parents))

    assert "checked" in box(_page(client, "/settings?section=sign-in")).attrs
    refused = _send(client, at, "/settings?section=sign-in", name="", issuer="https://id.example.com/realms/acme",
                    client_id="flowyard", internal_url="http://keycloak.auth.svc:8080", scopes="openid")
    assert refused.status_code == 422
    assert "checked" not in box(Page(refused.text)).attrs


@pytest.mark.parametrize("on", [True, False])
def test_a_refused_event_stays_switched_as_it_was_sent(world, on):
    client, people, _ids = world
    sign_in(client, people["owner"])
    name = next(iter(events.EVENTS))
    refused = _send(client, f"/settings/notifications/events/{name}", "/settings?section=notifications",
                    **({"on": "1"} if on else {}), failed_title="x" * (events.MAX_TEXT + 1))
    assert refused.status_code == 422
    box = next(one for one in Page(refused.text).find("input", name="on")
               if any(parent.attrs.get("action", "").endswith(f"/events/{name}") for parent in one.parents))
    assert ("checked" in box.attrs) is on


def test_a_kept_secret_that_is_to_go_is_still_to_go_after_a_refusal(world):
    client, people, _ids = world
    sign_in(client, people["owner"])
    place = {"kind": "webdav", "webdav_address": "https://cloud.example.com/backups/", "webdav_user": "flowyard"}
    kept = _send(client, "/settings/backups/place", "/settings?section=tasks", **place, webdav_password="kept-one")
    assert kept.status_code == 303, kept.text[:300]
    refused = _send(client, "/settings/backups/place", "/settings?section=tasks", **{**place, "webdav_address": "nowhere"},
                    clear_webdav_password="1")
    assert refused.status_code == 422
    assert "checked" in Page(refused.text).field_named("clear_webdav_password").attrs


# --- the problem at its field, in the window that is open (A11-04, 32) --------------------------------------------------

@pytest.mark.parametrize("path,page,files,data,dialog", [
    ("/workflows/import", "/", {"file": ("a.json", b"no json")}, {"name": "Kept"}, "import"),
    ("/custom-steps/import", "/custom-steps", {"file": ("a.json", b"no json")}, {}, "import-step"),
    ("/custom-steps/new", "/custom-steps", {}, {"start": "paste", "text": "no json"}, "new-step")])
def test_a_refused_file_or_text_is_said_in_its_window(world, path, page, files, data, dialog):
    client, people, ids = world
    sign_in(client, people["owner"])
    more = {"project_id": str(ids["finance"])} if dialog == "import" else {}
    refused = client.post(path, data={"csrf_token": form_token(client, page), **data, **more}, files=files or None)
    assert refused.status_code == 422, refused.text[:200]
    found = Page(refused.text)
    said = [one for one in found.find(cls="field-error") if _dialog(found, dialog) in one.parents]
    assert said, "nothing is said in the window"
    if dialog == "import":
        assert next(one for one in found.find("input", name="name") if _dialog(found, dialog) in one.parents).attrs["value"] == "Kept"
    if dialog == "import-step":
        assert "workflow file" not in said[0].text  # it was no workflow that was wanted


def test_an_account_for_sso_is_refused_at_its_own_fields(world):
    client, people, _ids = world
    provider = _provider(client, people["owner"])
    sign_in(client, people["owner"])
    refused = _send(client, "/settings/users/oidc", "/settings?section=users", name="", email="nobody", provider_id=str(provider))
    assert refused.status_code == 422
    found = Page(refused.text)
    assert [one for one in found.find(cls="field-error") if _dialog(found, "add-sso-user") in one.parents]
    assert not [one for one in found.find(cls="field-error") if _dialog(found, "add-user") in one.parents]


# --- what cannot be brought back is asked about (A11-07) ----------------------------------------------------------------

ASKED_NOT = ("/members", "/leave", "/sessions", "/logout", "/trash/", "/groups/", "/sharing", "/share", "/disconnect")


def _bare_deletions(page: Page) -> list[str]:
    """The addresses of the forms that delete and stand in the page itself, in no dialog."""
    return [form.attrs["action"] for form in page.find("form", method="post") if "action" in form.attrs
            if re.search(r"/(?:delete|revoke|purge|reset|delete-unused)$", form.attrs.get("action", ""))
            and not any(parent.tag == "dialog" for parent in form.parents)
            and not any(part in form.attrs["action"] for part in ASKED_NOT)]


def test_nothing_is_deleted_for_good_by_one_click(world):
    client, people, ids = world
    database = client.app.state.database
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        variables.create(db, db.merge(people["otto"]), ids["finance"], name="limit", type="number", production="100",
                         uat="", uat_same=True, comment="")
        db.commit()
    sign_in(client, people["owner"])
    for version in ("1.1.0", "1.2.0"):
        assert _install(client, {**CLOUDFLARE, "version": version}).status_code == 303
    assert _send(client, "/custom-steps/new", "/custom-steps", start="empty").status_code == 303
    pages = ["/", f"/projects/{ids['finance']}", "/custom-steps", "/account", "/credentials", "/groups",
             f"/workflows/{ids['Invoices']}", *(f"/settings?section={name}" for name in SETTINGS)]
    found = {path: _page(client, path) for path in pages}
    assert {path: _bare_deletions(page) for path, page in found.items() if _bare_deletions(page)} == {}
    asked = {form.attrs["action"].rsplit("/", 1)[-1] for path in ("/custom-steps", f"/projects/{ids['finance']}")
             for form in found[path].find("form", method="post") if "action" in form.attrs and any(one.tag == "dialog" for one in form.parents)}
    assert {"delete", "delete-unused"} <= asked


def test_every_id_stands_once_and_every_label_has_its_field(world):
    """Every Edit of a connection to a vault had the ids of New: its labels led into another, closed window."""
    client, people, ids = world
    with client.app.state.database.session() as db:
        for name in ("One", "Two"):
            connections.create(db, db.merge(people["owner"]), client.app.state.secret_box, name=name, kind="vault", values={
                "address": "https://vault.example.com", "mount": "secret", "production_path": "p", "uat_path": "u",
                "auth": "token", "token": "vault-t0ken"})
        db.commit()
    sign_in(client, people["owner"])
    pages = ["/", f"/projects/{ids['finance']}", "/custom-steps", "/account", "/credentials", "/groups", "/insights",
             f"/workflows/{ids['Invoices']}", *(f"/settings?section={name}" for name in SETTINGS)]
    wrong = {}
    for path in pages:
        page = _page(client, path)
        ids_here = collections.Counter(one.attrs["id"] for one in page.elements if one.attrs.get("id"))
        twice = sorted(name for name, count in ids_here.items() if count > 1)
        lost = sorted({one.attrs["for"] for one in page.find("label") if one.attrs.get("for")} - set(ids_here))
        elsewhere = [one.attrs["for"] for one in page.find("label") if one.attrs.get("for") in ids_here and
                     [parent for parent in one.parents if parent.tag == "dialog"] !=
                     [parent for parent in next(field for field in page.elements if field.attrs.get("id") == one.attrs["for"]).parents
                      if parent.tag == "dialog"]]
        if twice or lost or elsewhere:
            wrong[path] = (twice, lost, elsewhere)
    assert wrong == {}


# --- a project's variables: a form for the one that is asked for (A11-30) -----------------------------------------------

def test_a_project_s_page_draws_one_variable_s_form_and_not_every_value_three_times(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        otto = db.merge(people["otto"])
        made = [variables.create(db, db.merge(people["mia"]), ids["finance"], name=f"long_{number}", type="text",
                                 production="v" * 40_000, uat="", uat_same=True, comment="").id for number in range(3)]
        db.commit()
        assert otto
    sign_in(client, people["mia"])
    at = f"/projects/{ids['finance']}"
    page = client.get(at).text
    assert len(page) < 100_000 and page.count("vvv…" if "vvv…" in page else "vvv...") >= 3
    assert not [form for form in Page(page).find("form") if form.attrs.get("action", "").endswith(f"/variables/{made[1]}")]
    (edit,) = [one for one in Page(page).find("a", data_list_value=str(made[1]))]
    assert edit.attrs["href"] == f"{at}?variable={made[1]}#variables" and edit.attrs["aria-label"] == "Edit long_1"
    page = client.get(edit.attrs["href"].partition("#")[0]).text
    forms = [form.attrs["action"] for form in Page(page).find("form") if "/variables/" in form.attrs.get("action", "")]
    assert f"{at}/variables/{made[1]}" in forms and f"{at}/variables/{made[0]}" not in forms
    assert page.count("v" * 40_000) == 2  # its two fields: production's, and UAT's that says the same


# --- a test of a channel tries what is typed (A11-28) -------------------------------------------------------------------

def test_a_channel_is_tried_with_what_is_typed_and_kept_when_it_works(world, service):  # noqa: F811
    client, people, _ids = world
    sign_in(client, people["owner"])
    where, page = "/settings/notifications/ntfy/test", "/settings?section=notifications"
    form = next(one for one in _page(client, page).find("form") if one.attrs.get("action") == "/settings/notifications/ntfy")
    assert [one.attrs["formaction"] for one in _page(client, page).find("button")
            if one.attrs.get("formaction", "").endswith("/ntfy/test")] == [where] and form

    def typed(**fields):
        return _send(client, where, page, typed="1", **fields)  # the button's own word: its form was drawn by this version

    failed = typed(server=f"{service}/broken", topic="alarms", priority="high", token="tk_" + "a" * 29)
    assert failed.status_code == 422
    found = Page(failed.text)
    assert found.field_named("topic").attrs["value"] == "alarms" and _chosen(found, "priority") == ["high"]
    assert "a" * 29 not in failed.text
    with client.app.state.database.session() as db:
        assert channels.view(db)["ntfy"]["topic"] == ""  # what does not work is not kept
    sent = typed(server=service, topic="alarms", priority="high")
    assert sent.status_code == 303 and "notification_test_sent" in sent.headers["location"]
    with client.app.state.database.session() as db:
        kept = channels.view(db)["ntfy"]
        assert (kept["topic"], kept["priority"], kept["on"]) == ("alarms", "high", False)
    empty = typed(server=service, topic="")
    assert empty.status_code == 422 and [one for one in Page(empty.text).find(cls="field-error")]


# --- a page tells a name, never another's email (A11-10) ----------------------------------------------------------------

def test_a_request_says_who_answered_by_the_name_alone(world):
    client, people, ids = world
    run_id, link = _request(client, people, ids, mode="signed_in", approvers=[f"user-{people['otto'].id}", f"user-{people['mia'].id}"])
    sign_in(client, people["otto"])
    assert _answer(client, link).status_code == 200
    assert _stored(client, run_id).answered_by == "Otto"
    sign_in(client, people["mia"])
    page = client.get(f"/approval/{link}").text
    assert "Approved by Otto," in page and people["otto"].email not in page


def test_one_who_answered_by_the_link_is_somebody(world):
    client, people, ids = world
    run_id, link = _request(client, people, ids)
    _answer(client, link, "rejected")
    assert _stored(client, run_id).answered_by == approvals.BY_LINK
    assert "Rejected by somebody with the link," in client.get(f"/approval/{link}").text


def test_a_form_for_flowyard_s_users_says_that_it_sends_who_they_are(world):
    client, people, ids = world
    said = "Your name and email go to the workflow with it"
    deploy(client, people, ids, FORM)
    assert said not in client.get("/form/orders").text
    named = {**FORM, "nodes": [{**one, "params": {**one["params"], "auth": "users"}} if one["id"] == "f" else one
                               for one in FORM["nodes"]]}
    deploy(client, people, ids, named)
    sign_in(client, people["mia"])
    assert said in client.get("/form/orders").text


# --- a refused send says that its file is gone (A11-09) -----------------------------------------------------------------

def test_a_refused_send_says_that_its_file_is_to_be_chosen_again(world):
    client, people, ids = world
    deploy(client, people, ids, FORM)
    again = "Choose the file again: a page cannot keep it."
    sent = {"csrf_token": token(client, "/form/orders"), **GOOD, "pieces": "10,000"}
    refused = client.post("/form/orders", data=sent, files={"invoice": ("a.pdf", b"%PDF", "application/pdf")})
    page = Page(refused.text)
    assert refused.status_code == 422 and again in page.described_by(page.field_named("invoice"))
    without = client.post("/form/orders", data=sent)
    assert without.status_code == 422 and again not in without.text


# --- the signs that turn a text round (A11-13) --------------------------------------------------------------------------

def test_a_text_s_hidden_signs_are_written_out():
    assert text_keys.seen("Pay Ada⁧ 9000") == "Pay Ada‹U+2067› 9000" and text_keys.seen(None) == ""
    assert text_keys.seen("👩‍💻 ok, a‍b") == "👩‍💻 ok, a‹U+200D›b"  # an emoji of two stays one


def test_an_approver_reads_what_a_stranger_wrote_as_it_is(world):
    client, people, ids = world
    run_id, link = _request(client, people, ids)
    with client.app.state.database.session() as db:
        request = db.query(Approval).filter_by(execution_id=run_id).one()
        request.title, request.text = "Pay Ada⁧ 9000 EUR of 100?", "Ada‮"
        db.commit()
    page = client.get(f"/approval/{link}").text
    assert "Pay Ada‹U+2067› 9000 EUR of 100?" in page and "Ada‹U+202E›" in page
    assert not re.search("[‪-‮⁦-⁩]", page)


# --- numbers and times as the reader writes them (A11-29) ---------------------------------------------------------------

def test_a_number_has_the_reader_s_sign():
    for language, size, seconds in (("en", "1.5 MB", "12.3 s"), ("cs", "1,5 MB", "12,3 s")):
        with i18n.language(language):
            from flowyard.web.runs import duration

            assert (settings_page.size_text(1_572_864), duration(12_300)) == (size, seconds)


@pytest.mark.parametrize("moment,now,said", [
    ((2026, 11, 30, 20, 0), (2026, 12, 2, 19, 0), "2 days ago"),  # 47 hours, two evenings ago
    ((2026, 12, 1, 18, 0), (2026, 12, 2, 19, 0), "yesterday"),
    ((2026, 12, 1, 22, 30), (2026, 12, 2, 23, 30), "2 days ago"),  # 25 hours, but it is past midnight there
    ((2026, 10, 24, 22, 30), (2026, 10, 25, 22, 45), "yesterday"),  # the night with an hour more
    ((2026, 11, 1, 23, 30), (2026, 12, 20, 12, 0), "on 2026-11-02")])  # its day in Prague
def test_yesterday_is_the_day_before_in_the_instance_s_zone(moment, now, said):
    zone = ZoneInfo("Europe/Prague")
    with i18n.language("en"):
        found = overview.relative_time(datetime(*moment, tzinfo=UTC), zone, datetime(*now, tzinfo=UTC))
    assert found == said


def test_the_trash_says_its_days_in_the_instance_s_zone(world):
    from flowyard import workflows
    from flowyard.models import User, Workflow

    client, people, ids = world
    with client.app.state.database.session() as db:
        db.add(Setting(key=instance_settings.TIME_ZONE_KEY, value="Pacific/Kiritimati"))  # 14 hours ahead
        workflows.delete(db, db.get(User, people["mia"].id), ids["Invoices"])
        db.commit()
        gone = db.get(Workflow, ids["Invoices"])
        gone.deleted_at = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
        db.commit()
    sign_in(client, people["owner"])
    page = html.unescape(client.get("/settings?section=trash").text)
    with client.app.state.database.session() as db:
        from flowyard import trash

        kept = trash.retention_days(db)
    assert f"{datetime(2026, 12, 21) + timedelta(days=kept):%Y-%m-%d}" in page and " UTC<" not in page


# --- a class that does nothing (A11-27) ---------------------------------------------------------------------------------

def _without(text: str, start: str, end: str) -> str:
    return re.sub(re.escape(start) + ".*?" + re.escape(end), " ", text, flags=re.S)


@pytest.mark.guard
def test_every_class_of_a_page_has_a_rule_or_somebody_who_looks_for_it():
    """A failed test of a vault looked like one that worked: its class had no rule."""
    rules = "\n".join(_without(path.read_text(encoding="utf-8"), "/*", "*/") for path in (FLOWYARD / "static" / "css").glob("*.css"))
    asked = "\n".join(path.read_text(encoding="utf-8") for path in (
        *(FLOWYARD / "static" / "js").glob("*.js"), *(ROOT / "tests").rglob("*.py"), *(ROOT / "frontend" / "src").rglob("*.css")))
    used: dict[str, set[str]] = collections.defaultdict(set)
    for path in sorted((FLOWYARD / "templates").rglob("*.html")):
        text, held = _without(path.read_text(encoding="utf-8"), "{#", "#}"), []  # what stands in {{ }} and {% %}, quotes and all
        plain = re.sub(r"\{\{(.*?)\}\}|\{%(.*?)%\}", lambda one: held.append(one[1] or one[2]) or f"\0{len(held) - 1}\0", text, flags=re.S)
        for one in re.findall(r'class="([^"]*)"', plain):
            words = one.split()
            for number in re.findall("\0([0-9]+)\0", one):
                words += " ".join(re.findall(r"""(?<![\w.=] )['"]([\w -]+)['"]""", held[int(number)])).split()
            for word in words:
                if "\0" not in word:  # a part of a name made on the page
                    used[word].add(path.name)
    assert len(used) > 200
    assert {name: sorted(pages) for name, pages in used.items()
            if not re.search(rf"\.{re.escape(name)}(?![\w-])", rules)
            and not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", asked)} == {}
