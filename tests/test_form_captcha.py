# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 44, Tasks 2 and 3 (the owner chose it on 4. 12.: the form's author picks one): a check in the visitor's
browser with no other service (a proof of work: a hash with leading zero bits, signed by Flowyard, used once), or
Cloudflare Turnstile (its widget on the page, its answer checked with its secret key, a credential)."""
from __future__ import annotations

import hashlib
import html
import re
import time

import pytest

from flowyard import definitions
from flowyard.credentials import service
from flowyard.net.client import Answer
from flowyard.runs import form_checks
from tests._engine import definition, edge, node
from tests._world import build
from tests.test_form_pages import token
from tests.test_webhooks import deploy, runs

FIELDS = [{"kind": "text", "label": "Name", "name": "name", "required": True, "hint": "", "options": []}]


@pytest.fixture
def world(client, monkeypatch):
    monkeypatch.setattr(form_checks, "POW_BITS", 8)  # the tests solve it in a moment
    form_checks.forget()
    people, ids = build(client.app.state.database)
    return client, people, ids


def form(captcha, credential=None, **params):
    hook = node("f", "formTrigger", "Form", {"path": "contact", "fields": FIELDS, "captcha": captcha, **params})
    if credential:
        hook["credentials"] = {"turnstile": credential}
    return definition([hook, node("s", "set", "Set", {"fields": [{"name": "seen", "value": "1"}]}, 200)],
                      [edge("f", "s")])


def solve(challenge, bits):
    for nonce in range(10_000_000):
        digest = hashlib.sha256(f"{challenge}:{nonce}".encode()).digest()
        if int.from_bytes(digest, "big") >> (256 - bits) == 0:
            return str(nonce)
    raise AssertionError("no solution")


def test_a_solved_check_passes_once_and_a_wrong_one_never(world):
    client, *_ = world
    key = client.app.state.settings.secret_key
    made = form_checks.challenge(key, "production:contact")
    nonce = solve(made["challenge"], 8)
    assert form_checks.solved(key, made["challenge"], made["signature"], nonce, "production:contact")
    assert not form_checks.solved(key, made["challenge"], made["signature"], nonce, "production:contact")  # once
    other = form_checks.challenge(key, "production:contact")
    wrong = next(str(one) for one in range(1000) if not form_checks._enough(f"{other['challenge']}:{one}", 8))
    assert not form_checks.solved(key, other["challenge"], other["signature"], wrong, "production:contact")
    assert not form_checks.solved(key, other["challenge"], "0" * 64, solve(other["challenge"], 8),
                                     "production:contact")
    old = f"{int(time.time()) - 10}.abc"
    signed = form_checks._sign(key, old, "production:contact")
    assert not form_checks.solved(key, old, signed, solve(old, 8), "production:contact")  # expired


def test_the_browser_check_guards_a_send(world):
    client, people, ids = world
    deploy(client, people, ids, form("check"))
    page = client.get("/form/contact").text
    found = {name: re.search(rf'name="{name}" value="([^"]*)"', page) for name in ("pow_challenge", "pow_signature")}
    assert all(found.values()) and 'data-pow-bits="8"' in page and 'name="pow_nonce"' in page
    sent = client.post("/form/contact", data={"csrf_token": token(client, "/form/contact"), "name": "Ada"})
    assert sent.status_code == 422 and "check that a person" in html.unescape(sent.text) and runs(client) == []
    page = client.get("/form/contact").text
    challenge = re.search(r'name="pow_challenge" value="([^"]*)"', page).group(1)
    signature = re.search(r'name="pow_signature" value="([^"]*)"', page).group(1)
    sent = client.post("/form/contact", data={"csrf_token": token(client, "/form/contact"), "name": "Ada",
                                              "pow_challenge": challenge, "pow_signature": signature,
                                              "pow_nonce": solve(challenge, 8)})
    assert sent.status_code == 303 and len(runs(client)) == 1


def _secret(client, people, ids):
    with client.app.state.database.session() as db:
        return service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"],
                              name="Turnstile", type="secret", production={"secret": "0x4AAA-secret"},
                              uat={"secret": "0x4AAA-secret"}).id


def test_turnstile_shows_its_widget_and_checks_its_answer(world, monkeypatch):
    client, people, ids = world
    made = _secret(client, people, ids)
    deploy(client, people, ids, form("turnstile", made, turnstile_site_key="0x4AAA-site"))
    page = client.get("/form/contact")
    assert 'class="cf-turnstile" data-sitekey="0x4AAA-site"' in page.text
    assert "https://challenges.cloudflare.com/turnstile/v0/api.js" in page.text
    policy = page.headers["content-security-policy"]
    assert "script-src 'self' https://challenges.cloudflare.com" in policy and "frame-src https://challenges.cloudflare.com" in policy
    asked = []

    def fake(method, url, **given):
        asked.append((url, dict(given["data"])))
        return Answer(200, {}, {"success": given["data"]["response"] == "good-token"})

    monkeypatch.setattr(form_checks, "_send", fake)
    sent = client.post("/form/contact", data={"csrf_token": token(client, "/form/contact"), "name": "Ada",
                                              "cf-turnstile-response": "bad-token"})
    assert sent.status_code == 422 and runs(client) == []
    sent = client.post("/form/contact", data={"csrf_token": token(client, "/form/contact"), "name": "Ada",
                                              "cf-turnstile-response": "good-token"})
    assert sent.status_code == 303 and len(runs(client)) == 1
    assert asked[-1][0] == "https://challenges.cloudflare.com/turnstile/v0/siteverify"
    assert asked[-1][1]["secret"] == "0x4AAA-secret"


def test_turnstile_without_its_keys_is_unfinished():
    problems = definitions.check(form("turnstile"), full=True)[0]
    assert {problem.field for problem in problems if problem.node_id == "f"} >= {"turnstile_site_key", "turnstile"}
    assert not definitions.check(form("check"), full=True)[0]
