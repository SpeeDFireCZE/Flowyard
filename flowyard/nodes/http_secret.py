# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP Request's Secret credential (plan 80; the owner, 11. 12. 2026: a password the call sends, such as a PFX's,
belongs in credentials, not in the workflow): in the step's own parameters `{{ secret }}` gives a mark of that one call
(`mark()`; elsewhere it gives engine/expressions.SECRET_MARK, which is no key: data that carries it, from a webhook or
a form, is sent as it is; security review of 1.2.0); as the step sends, the call's mark becomes the credential's value
in the address's query (encoded, as a query parameter is), the headers and the body (never in the address's host or
path: a file named after it would carry it out; security review of 1.2.0), only for a host of the credential's own list.
The value is never in an expression's result, so never in the run's records."""
from __future__ import annotations

import functools
import secrets
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import quote, unquote

from jinja2 import TemplateError, nodes

from ..credentials.runtime import secrets_of
from ..engine import StepFailed
from ..engine.expressions import default_engine
from ..i18n_keys import N_
from ..net.hosts import host_allowed
from .base import StepContext

NO_SECRET = N_("The call uses secret, but no Secret credential is chosen for it.")
NOT_IN_PATH = N_("Put secret in the address's query, a header or the body: never in the address before its ?.")
CHANGED = N_("This expression changes secret, so the call would send something else: {expression}. Write secret by itself or "
             "beside other text.")
KEEPS = frozenset({"d", "default", "e", "escape", "safe", "string", "tojson", "trim", "urlencode"})  # filters that leave it as it is


def mark() -> str:
    """The mark of one call: what `{{ secret }}` gives in its parameters, and nothing anywhere else can. Of digits alone,
    which the filters of KEEPS leave as they are: `{{ secret | urlencode }}` sent the changed mark as the password (audit of
    24. 12. 2026)."""
    return f"{secrets.randbelow(10**40):040d}"


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, one in value.items():
            yield from _texts(key)
            yield from _texts(one)
    elif isinstance(value, (list, tuple)):
        for one in value:
            yield from _texts(one)


def _is_secret(node: Any) -> bool:
    """Whether the expression is a text with secret in it, by itself or beside other text."""
    match node:
        case nodes.Name():
            return node.name == "secret"
        case nodes.Concat():
            parts = node.nodes
        case nodes.Add():
            parts = node.left, node.right
        case nodes.CondExpr():
            parts = node.expr1, node.expr2
        case nodes.Filter():
            parts = (node.node,)
        case _:
            return False
    return any(map(_is_secret, parts))


@functools.lru_cache(maxsize=256)
def _changes(text: str) -> bool:
    """Whether an expression of the text takes a part of secret or makes something else of it. One that cannot be read says
    so in words as it is worked out."""
    try:
        tree = default_engine.env.parse(text)
    except (TemplateError, RecursionError):
        return False
    return any(one.name not in KEEPS and _is_secret(one.node) for one in tree.find_all(nodes.Filter)) \
        or any(_is_secret(one.node) for one in tree.find_all((nodes.Getitem, nodes.Getattr))) \
        or any(isinstance(one.node, nodes.Name) and any(map(_is_secret, one.args)) for one in tree.find_all(nodes.Call))


def check(ctx: StepContext) -> None:
    """StepFailed when an expression of the call changes secret: it is put in only as the call goes, so what was made of the
    mark before went as the password, and the service said it is wrong, or nothing (review of the audit's changes)."""
    if (ctx.node.get("credentials") or {}).get("secret") and "secret_checked" not in ctx.kept:  # once, not for every item
        for text in _texts([ctx.raw(name) for name in ("url", "query", "headers", "body")]):
            if "{{" in text and "secret" in text and _changes(text):  # else it is no expression, whatever signs it has
                raise StepFailed(CHANGED, expression=text[:200])
        ctx.kept["secret_checked"] = True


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
    if not any(mark_ in text for text in _texts([url, headers, params, body])):
        return url, headers, params, body, [], None
    if not (ctx.node.get("credentials") or {}).get("secret"):
        raise StepFailed(NO_SECRET)
    if mark_ in str(url or "").split("?", 1)[0]:  # the scheme, host or path: a file may be named after it
        raise StepFailed(NOT_IN_PATH)
    values = ctx.credential("secret")
    values.check_host(url)
    secret = str(values.get("secret", ""))
    # one that is kept encoded, the only way a key with & or + in it went before 1.2.3, is encoded already
    encoded = secret if "%" in secret and quote(unquote(secret), safe="").lower() == secret.lower() else quote(secret, safe="")
    return (_put(url, mark_, encoded), _put(headers, mark_, secret), _put(params, mark_, secret),
            _put(body, mark_, secret), secrets_of(values), lambda other: host_allowed(other, values.hosts))
