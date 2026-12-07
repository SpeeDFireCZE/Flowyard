# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pages that open at once (the owner, 6. 12.: fetched ahead, opened at once, without a blink between pages): a
signed-in page names speculation rules in a header (no inline script: the CSP stays as it is); Chromium prerenders
the page of a link the pointer rests on, so a click shows it at once. Only pages that only read are prerendered; the
editor is fetched ahead, not run. A change (any POST, PUT, PATCH, DELETE) clears what was prepared, so a page shown
is never older than it."""
import json
import re

import pytest

from tests.conftest import sign_in_cookie
from tests.test_glass import CSS

RULES = "/speculation-rules.json"
READ_ONLY = ["/", "/account", "/groups", "/insights", "/projects", "/projects/3", "/credentials", "/credentials/4",
             "/settings", "/workflows/7", "/workflows/7/runs/9"]
NEVER = ["/logout", "/login", "/setup", "/auth/oidc/1/start", "/auth/oidc/1/callback", "/credentials/oauth2/callback",
         "/credentials/secrets", "/settings/backups/a.zip", "/settings/log/download", "/settings/log/api/download",
         "/workflows/7/editor", "/workflows/7/runs/9/files/1", "/api/v1/workflows", "/webhook/x", "/form/x",
         "/fill/x", "/approval/x", "/password/forgot", "/static/css/app.css"]


def _matches(pattern: str, path: str) -> bool:
    """A URL pattern's pathname as speculation rules read it here: literal, "*" any run of characters."""
    return re.fullmatch(".*".join(map(re.escape, pattern.split("*"))), path) is not None


def _chosen(rule: dict, path: str) -> bool:
    where = rule["where"]["and"]
    wanted = next(part["href_matches"] for part in where if "href_matches" in part)
    refused = [part["not"]["href_matches"] for part in where if "href_matches" in part.get("not", {})]
    return any(_matches(one, path) for one in wanted) and not any(_matches(one, path) for one in sum(refused, []))


@pytest.fixture
def rules(client, owner):
    assert client.get(RULES).status_code in (401, 303)  # for a signed-in page only
    sign_in_cookie(client, owner[0].id)
    answer = client.get(RULES)
    assert answer.status_code == 200
    assert answer.headers["content-type"].split(";")[0] == "application/speculationrules+json"
    return answer.json()


def test_only_pages_that_only_read_are_prerendered(rules):
    [prerender] = rules["prerender"]
    assert prerender["eagerness"] == "moderate"  # the pointer resting on a link (or pressing it)
    assert [path for path in READ_ONLY if not _chosen(prerender, path)] == []
    assert [path for path in NEVER if _chosen(prerender, path)] == []
    refused = next(part["not"]["selector_matches"] for part in prerender["where"]["and"]
                   if "selector_matches" in part.get("not", {}))
    assert all(selector in refused for selector in ("[download]", "[target]", "[data-no-prerender]"))


def test_the_editor_is_fetched_ahead_not_run(rules):
    [prefetch] = rules["prefetch"]
    assert _chosen(prefetch, "/workflows/7/editor") and not _chosen(prefetch, "/workflows/7")


def test_a_signed_in_page_names_the_rules_and_an_anonymous_one_does_not(client, owner):
    assert "speculation-rules" not in {name.lower() for name in client.get("/login").headers}
    sign_in_cookie(client, owner[0].id)
    page = client.get("/")
    assert page.headers["speculation-rules"] == f'"{RULES}"'
    assert "speculation-rules" not in {name.lower() for name in client.get("/static/css/app.css").headers}


def test_a_change_clears_the_pages_prepared(client, owner):
    from tests.test_forms import Page

    sign_in_cookie(client, owner[0].id)
    page = client.get("/account")
    token = Page(page.text).find("input", name="csrf_token")[0].attrs["value"]
    changed = client.post("/account/theme", data={"csrf_token": token, "theme": "light"})
    assert changed.headers["clear-site-data"] == '"prefetchCache", "prerenderCache"'
    assert "clear-site-data" not in {name.lower() for name in page.headers}


def test_the_pages_script_waits_until_a_prerendered_page_is_shown():
    """app.js takes the place kept, drops ?saved= from the address and starts its toasts: only once the page is
    shown, not while it is prepared unseen."""
    source = (CSS.parent / "js" / "app.js").read_text(encoding="utf-8")
    assert "document.prerendering" in source and '"prerenderingchange"' in source
    assert json.dumps("prerenderingchange") in source
