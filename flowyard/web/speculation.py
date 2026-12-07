# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pages that open at once (the owner, 6. 12.): the speculation rules a signed-in page names in its header
Speculation-Rules (no inline script, so the CSP stays as it is). Chromium prerenders the page of a link the pointer
rests on (eagerness "moderate"): a click then shows it at once. Only pages that only read are prerendered, chosen by
their address; the editor is fetched ahead, not run (it would read runs and listen for calls unseen). Browsers that do
not know the rules go to the page as before. A change clears what was prepared (Clear-Site-Data; web/__init__.py)."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from starlette.datastructures import MutableHeaders
from starlette.types import Scope

from ..models import User
from .base import require_user

router = APIRouter()

RULES_PATH = "/speculation-rules.json"
HEADER = f'"{RULES_PATH}"'
CLEARED = '"prefetchCache", "prerenderCache"'
# a link the reader asked to open elsewhere or to download, or a page that asks not to be prepared
NOT_THESE_LINKS = "[download], [target], [data-no-prerender]"
READ_ONLY = ["/", "/account", "/groups", "/insights", "/projects", "/projects/*", "/credentials", "/credentials/*",
             "/settings", "/workflows/*", "/custom-steps"]  # Custom steps (plan 60); its drafts' pages fetch their data
EDITOR = "/workflows/*/editor"
# under those: a sign-in with a provider, secrets as JSON, downloads, the editor (fetched ahead instead)
NOT_READ_ONLY = ["/credentials/oauth2/*", "/credentials/secrets", EDITOR, "/workflows/*/runs/*/files/*",
                 "/workflows/*/export"]
RULES = {
    "prerender": [{"source": "document", "eagerness": "moderate", "where": {"and": [
        {"href_matches": READ_ONLY}, {"not": {"href_matches": NOT_READ_ONLY}},
        {"not": {"selector_matches": NOT_THESE_LINKS}}]}}],
    "prefetch": [{"source": "document", "eagerness": "moderate", "where": {"and": [
        {"href_matches": [EDITOR]}, {"not": {"selector_matches": NOT_THESE_LINKS}}]}}],
}
BODY = json.dumps(RULES)


def headers_for(scope: Scope, headers: MutableHeaders) -> None:
    """A signed-in page names the rules; a change of a signed-in person, or the sign-out, clears the pages prepared,
    so none shown is older than it."""
    signed_in = scope.get("state", {}).get("viewer") is not None
    if scope["method"] in ("GET", "HEAD"):
        if signed_in and headers.get("content-type", "").startswith("text/html"):
            headers.setdefault("Speculation-Rules", HEADER)
    elif signed_in or scope["path"] == "/logout":
        headers.setdefault("Clear-Site-Data", CLEARED)


@router.get(RULES_PATH, include_in_schema=False)
def speculation_rules(_user: User = Depends(require_user)) -> Response:
    """For a signed-in page only, as the header that names it."""
    return Response(BODY, media_type="application/speculationrules+json")
