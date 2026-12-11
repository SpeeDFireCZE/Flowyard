# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP Request's Secret credential (plan 80; the owner, 11. 12. 2026: a password the call sends, such as a PFX's,
belongs in credentials, not in the workflow): in the step's own parameters `{{ secret }}` gives a mark of that one call
(`mark()`; elsewhere it gives engine/expressions.SECRET_MARK, which is no key: data that carries it, from a webhook or
a form, is sent as it is; security review of 1.2.0); as the step sends, the call's mark becomes the credential's value
in the address's query, the headers and the body (never in the address's host or path: a file named after it would
carry it out; security review of 1.2.0), only for a host of the credential's own list. The value is never in an
expression's result, so never in the run's records."""
from __future__ import annotations

import secrets
from typing import Any, Callable
from urllib.parse import urlsplit

from ..credentials.access import host_allowed
from ..engine import StepFailed
from ..i18n_keys import N_
from .base import StepContext

NO_SECRET = N_("The call uses secret, but no Secret credential is chosen for it.")
NOT_IN_PATH = N_("Put secret in the address's query, a header or the body: never in the address before its ?.")
REDIRECTED = N_("The call was sent on to {host}, where its secret may not go: it stopped there.")
NO_HOSTS = {"uat": N_("The secret “{name}” has no hosts for UAT: fill in where it may go, such as {host}."),
            "production": N_("The secret “{name}” has no hosts for production: fill in where it may go, such as "
                             "{host}.")}
NOT_ITS_HOST = {"uat": N_("The secret “{name}” may not go to {host}: its hosts for UAT are {hosts}."),
                "production": N_("The secret “{name}” may not go to {host}: its hosts for production are {hosts}.")}


def mark() -> str:
    """The mark of one call: what `{{ secret }}` gives in its parameters, and nothing anywhere else can."""
    return f"⟦secret·{secrets.token_urlsafe(18)}⟧"


def _holds(value: Any, mark_: str) -> bool:
    if isinstance(value, str):
        return mark_ in value
    if isinstance(value, dict):
        return any(_holds(key, mark_) or _holds(one, mark_) for key, one in value.items())
    if isinstance(value, (list, tuple)):
        return any(_holds(one, mark_) for one in value)
    return False


def _put(value: Any, mark_: str, secret: str) -> Any:
    if isinstance(value, str):
        return value.replace(mark_, secret)
    if isinstance(value, dict):
        return {_put(key, mark_, secret): _put(one, mark_, secret) for key, one in value.items()}
    if isinstance(value, list):
        return [_put(one, mark_, secret) for one in value]
    if isinstance(value, tuple):
        return tuple(_put(one, mark_, secret) for one in value)
    return value


def placed(ctx: StepContext, url: Any, headers: list[tuple[str, str]], params: list[tuple[str, str]],
           body: Any, mark_: str) -> tuple[Any, list[tuple[str, str]], list[tuple[str, str]], Any, list[str],
                                           Callable[[str], bool] | None]:
    """(url, headers, params, body) with the secret where its mark stands, the values to mask in the step's own words,
    and the hosts the call may go to on a redirect (the secret's own: a header or a body sent again never goes on to
    another host; code review of 1.2.0, I1); as they are, and None, when no mark stands anywhere."""
    if not _holds([url, headers, params, body], mark_):
        return url, headers, params, body, [], None
    if not (ctx.node.get("credentials") or {}).get("secret"):
        raise StepFailed(NO_SECRET)
    if mark_ in str(url or "").split("?", 1)[0]:  # the scheme, host or path: a file may be named after it
        raise StepFailed(NOT_IN_PATH)
    values = ctx.credential("secret")
    host = (urlsplit(str(url or "").strip()).hostname or "").lower()
    environment = "production" if getattr(values, "environment", "uat") == "production" else "uat"
    if not values.hosts:
        raise StepFailed(NO_HOSTS[environment], name=values.name, host=host[:200])
    if not host_allowed(host, values.hosts):
        raise StepFailed(NOT_ITS_HOST[environment], name=values.name, host=host[:200],
                         hosts=", ".join(values.hosts)[:500])
    secret = str(values.get("secret", ""))
    hosts = list(values.hosts)
    return (_put(url, mark_, secret), _put(headers, mark_, secret), _put(params, mark_, secret),
            _put(body, mark_, secret),
            [secret] if secret else [], lambda other: host_allowed(str(other or "").lower(), hosts))
