# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pages of credentials (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 5): a list, New,
a credential's page with Edit, Sharing and Delete; never a value on a page."""
from __future__ import annotations

import re

from flowyard.credentials import service
from tests._world import set_role, sign_in
from tests.conftest import form_token


def made(client, people, ids):
    with client.app.state.database.session() as db:
        return service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Payments",
                              type="bearer", production={"token": "prod-s3cret"}, production_hosts="api.example.com").id


def test_new_credential_from_the_page_and_its_values_never_shown(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    page = client.get("/credentials")
    assert page.status_code == 200 and 'href="/credentials"' in page.text and "New credential" in page.text
    answer = client.post("/credentials", data={
        "csrf_token": form_token(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Mail", "type": "basic",
        "production_user": "ada", "production_password": "pa55word", "production_hosts": "smtp.example.com",
        "uat_user": "", "uat_password": ""}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"].endswith("?saved=credential_created")
    shown = client.get(answer.headers["location"]).text
    assert "Credential created." in shown and "Values set: password, user" in shown and "pa55word" not in shown
    assert "smtp.example.com" in shown
    assert "pa55word" not in client.get("/credentials").text


def test_a_refused_form_says_why_at_its_fields(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    answer = client.post("/credentials", data={"csrf_token": form_token(client, "/credentials"), "project": str(ids["finance"]),
                                               "name": "", "type": "bearer", "production_token": "",
                                               "production_hosts": "http://nope"})
    assert answer.status_code == 422
    for message in ("A name has 1 to 100 characters.", "Fill this in.", "One host a line"):
        assert message in answer.text


def test_edit_keeps_a_value_left_empty_and_sharing_and_delete(world):
    client, people, ids = world
    credential = made(client, people, ids)
    sign_in(client, people["mia"])
    page = f"/credentials/{credential}"
    answer = client.post(page, data={"csrf_token": form_token(client, page), "name": "Payments", "whole_project": "on",
                                     "production_token": "",
                                     "production_hosts": "api.example.com\npay.example.com", "uat_token": "uat-s3cret",
                                     "uat_hosts": "uat.example.com"}, follow_redirects=False)
    assert answer.status_code == 303
    shown = client.get(page).text
    assert "Values set: token" in shown and "pay.example.com" in shown and "s3cret" not in shown
    answer = client.post(f"{page}/members", data={"csrf_token": form_token(client, page), "member": f"user-{people['otto'].id}",
                                                  "role": "user"}, follow_redirects=False)
    assert answer.status_code == 303
    sign_in(client, people["otto"])
    assert client.get(page).status_code == 200 and "Payments" in client.get("/credentials").text
    assert 'action="/credentials/' not in client.get(page).text  # no forms for one who only uses it
    sign_in(client, people["mia"])
    answer = client.post(f"{page}/delete", data={"csrf_token": form_token(client, page)}, follow_redirects=False)
    assert answer.status_code == 303 and client.get(page).status_code == 404


def test_a_reader_sees_the_name_an_outsider_nothing(world):
    client, people, ids = world
    credential = made(client, people, ids)
    sign_in(client, people["otto"])
    assert client.get(f"/credentials/{credential}").status_code == 404 and "Payments" not in client.get("/credentials").text
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    shown = client.get(f"/credentials/{credential}")
    assert shown.status_code == 200 and "Payments" in shown.text and "Values set" not in shown.text
    # a viewer makes none in the project: New offers his own personal project only
    assert f'<option value="{ids["finance"]}"' not in client.get("/credentials").text
    sign_in(client, people["admin"])
    assert client.get(f"/credentials/{credential}").status_code == 200


def test_a_service_credential_from_the_page(world):
    """Plan 22, Task 1: the fields of an SMTP credential, its host one of its values, no list of hosts."""
    client, people, ids = world
    sign_in(client, people["mia"])
    page = client.get("/credentials").text
    assert 'data-value-of="smtp"' in page and 'name="production_private_key"' in page
    answer = client.post("/credentials", data={
        "csrf_token": form_token(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Mail", "type": "smtp",
        "production_host": "smtp.example.com", "production_port": "587", "production_security": "starttls",
        "production_user": "ada", "production_password": "pa55word", "production_from": "ada@example.com"},
        follow_redirects=False)
    assert answer.status_code == 303
    shown = client.get(answer.headers["location"]).text
    assert "Values set: from, host, password, port, security, user" in shown and "pa55word" not in shown
    assert "Hosts it may go to" not in shown and "No hosts" not in shown


def test_a_telegram_bot_s_token_says_where_its_chat_goes(world):
    """The token is all of a bot: where the chat's and the bot's numbers go, no page said (the owner, 27. 12.)."""
    from flowyard.web.credential_form import describe_kinds

    client, people, ids = world
    sign_in(client, people["mia"])
    said = "The chat is given in the step"
    page = client.get("/credentials").text  # the field Token is one for many kinds: the words are for this one alone
    for environment in ("production", "uat"):
        assert re.search(rf'<p class="hint" id="field-{environment}_token-telegram-hint" data-value-of="telegram"'
                         rf' data-hint-of="field-{environment}_token"><noscript>[^<:]+: </noscript>[^<]*{said}', page)  # whose it is, where all show
    made = {}
    with client.app.state.database.session() as db:
        for kind, token in (("telegram", "123456789:" + "a" * 35), ("bearer", "t0ken")):
            made[kind] = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name=kind,
                                        type=kind, production={"token": token},
                                        production_hosts="api.example.com" if kind == "bearer" else "").id
    assert said in client.get(f"/credentials/{made['telegram']}").text and said not in client.get(f"/credentials/{made['bearer']}").text
    hints = {kind["kind"]: kind["fields"][0]["hint"] for kind in describe_kinds(["telegram", "bearer"])}
    assert said in hints["telegram"] and hints["bearer"] is None


def test_the_forms_of_a_service_choose_from_lists_and_remove_a_value(world):
    """Review of plan 22: security and TLS chosen from each kind's own list (the hidden ones not sent), the
    hints on Edit too, an optional value removed by a box of its own, a service's hosts not counted."""
    client, people, ids = world
    sign_in(client, people["mia"])
    page = client.get("/credentials").text
    assert re.search(r'<div data-value-of="postgres">\s*<div class="field">\s*<label for="field-production_ssl-postgres"', page)
    assert '<option value="verify-full">' in page and '<option value="verify_identity">' in page
    answer = client.post("/credentials", data={
        "csrf_token": form_token(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Db", "type": "mysql",
        "production_host": "db.example.com", "production_database": "shop", "production_user": "ada",
        "production_ssl": ["prefer", "verify_identity"]}, follow_redirects=False)  # no JavaScript: both lists sent
    assert answer.status_code == 303
    with client.app.state.database.session() as db:
        from flowyard.credentials import store
        from flowyard.models import Credential

        credential = db.get(Credential, int(answer.headers["location"].split("/")[2].split("?")[0]))
        assert store.get(client.app.state.secret_box, credential, "production")["ssl"] == "verify_identity"
    with client.app.state.database.session() as db:
        box = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="Box",
                             type="ssh", production={"host": "box.example.com", "port": "2222", "user": "ada",
                                                     "password": "pa55"})
        box_id = box.id
    shown = client.get(f"/credentials/{box_id}").text
    assert "empty: any key (not safe)" in shown and 'name="production_port__clear"' in shown
    assert 'name="production_domain__clear"' not in shown and 'name="production_host__clear"' not in shown
    client.post(f"/credentials/{box_id}", data={"csrf_token": form_token(client, f"/credentials/{box_id}"), "name": "Box",
                                                "whole_project": "on",
                                                "production_port__clear": "on"})
    assert "Values set: host, password, user" in client.get(f"/credentials/{box_id}").text
    listed = client.get("/credentials").text
    assert re.search(r'data-label="Hosts">—</td>', listed)


def test_a_discord_webhook_is_made_from_the_page_its_address_never_shown(world):
    """The owner, 3. 12.: the webhook's address holds its secret; the form asks for it as a password."""
    client, people, ids = world
    sign_in(client, people["mia"])
    page = client.get("/credentials").text
    assert re.search(r'<input[^>]*type="password"[^>]*name="production_webhook_url"|'
                     r'<input[^>]*name="production_webhook_url"[^>]*type="password"', page)
    address = "https://discord.com/api/webhooks/123/very-secret-part"
    answer = client.post("/credentials", data={
        "csrf_token": form_token(client, "/credentials"), "project": str(ids["finance"]), "whole_project": "on",
        "name": "Alerts", "type": "discord", "production_webhook_url": address}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"].endswith("?saved=credential_created")
    assert "very-secret-part" not in client.get(answer.headers["location"]).text
    assert "very-secret-part" not in client.get("/credentials").text
