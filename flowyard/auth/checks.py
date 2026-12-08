# SPDX-License-Identifier: AGPL-3.0-or-later
"""The checks of the sign-in settings (flowyard.auth.settings saves what passes them): the texts of
the problems, the limits of the fields and how a change is read. Each field gets at most one
problem (FieldProblem at its name); None in a change keeps the field, and a value of the wrong kind
is a programming error (TypeError, ValueError)."""
# Adapted from the prototype (spike/flowyard_spike/ldap_auth.py, same author): the checks of the
# address, the DNs, the filters and the attributes of the LDAP settings.
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import SplitResult, urlsplit

from ldap3.core.exceptions import LDAPException
from ldap3.utils.dn import parse_dn
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import projects
from ..i18n_keys import N_
from ..instance_settings import LDAP_DEFAULTS
from ..models import Group, OidcProvider
from ..models.oidc import DEFAULT_GROUPS_CLAIM, DEFAULT_SCOPES, MAX_CLAIM, MAX_CLIENT_ID, MAX_ISSUER, MAX_PROVIDER_NAME, \
    MAX_SCOPES
from ..projects import FieldProblem
from ..text_keys import has_control_characters

OPTION_UNKNOWN = N_("Choose one of the options.")
TOO_LONG = N_("This can have at most {max} characters.")
NOT_ALLOWED = N_("This contains characters that are not allowed.")
TOO_MANY = N_("This can have at most {max} rows.")
GROUP_GONE = N_("Choose an existing group.")
NEVER_OWNER = N_("A directory or provider can only make an account an admin or a member.")
LDAP_ADDRESS = N_("Enter the address as ldap://host or ldaps://host, a port may follow.")
LDAP_ADDRESS_MISSING = N_("Enter the directory's address before you turn LDAP on.")
LDAPS_ADDRESS = N_("LDAPS needs an ldaps:// address.")
LDAPS_SECURITY = N_("An ldaps:// address needs the security LDAPS.")
DN_INVALID = N_("Enter a DN such as {example}.")
BASE_DN_MISSING = N_("Enter the base DN before you turn LDAP on.")
USER_FILTER_MISSING = N_("Enter the user filter.")
FILTER_FORM = N_("Enter one LDAP filter in parentheses, such as {example}.")
# The placeholders of the filters are values of these texts, so a translation keeps them as they are.
USER_FILTER_PLACEHOLDER = N_("The filter must contain {username}.")
GROUP_FILTER_PLACEHOLDER = N_("The filter must contain {dn} or {username}.")
USER_FILTER_BRACES = N_("Besides {username}, the filter can have no braces.")
GROUP_FILTER_BRACES = N_("Besides {dn} and {username}, the filter can have no braces.")
ATTRIBUTE_INVALID = N_("Enter an attribute name such as {example}.")
PASSWORD_AGAIN = N_("Enter the password again: the stored one goes only to the server it was entered for.")
NAME_TEXTS = (N_("Enter a name.#of an identity provider"),
              N_("The name can have at most {max} characters.#of an identity provider"),
              N_("The name contains characters that are not allowed.#of an identity provider"))
ISSUER_FORM = N_("Enter the issuer as an https:// address.")
ISSUER_TAKEN = N_("Another provider has this issuer.")
CLIENT_ID_MISSING = N_("Enter the client ID.")
CLIENT_SECRET_MISSING = N_("Enter the client secret.")
INTERNAL_FORM = N_("Enter the internal address as http:// or https:// with the server and its port, such as "
                   "http://keycloak.auth.svc:8080, or with its path too, such as "
                   "http://keycloak.auth.svc:8080/realms/acme.")
# only the internal address given (plan 68; the owner, 8. 12.): the issuer found at the provider
ISSUER_OR_INTERNAL = N_("Give the issuer, or an internal address with its path, such as "
                        "http://keycloak:8080/realms/acme.")
ISSUER_NOT_FOUND = N_("The provider did not say its issuer at the internal address: {reason}")
ISSUER_FOUND_INTERNAL = N_("The provider names itself at the internal address ({issuer}), which people's browsers "
                           "cannot reach: give it its public address (Keycloak: its hostname).")
SECRET_AGAIN = N_("Enter the client secret again: the stored one goes only to the provider it was entered for.")
SCOPES_FORM = N_("Separate the scopes with spaces, such as {example}.")
SCOPES_OPENID = N_("The scopes must include openid.")
CLAIM_MISSING = N_("Enter the name of a claim, such as {example}.")
DOMAIN_INVALID = N_("Enter domains such as {example}.")
GROUP_VALUE_MISSING = N_("Enter the group as the provider names it.")
PUBLIC_URL_NEEDED = N_("Set FLOWYARD_PUBLIC_URL first: the provider sends people back to that address.")

SECURITY_MODES = ("starttls", "ldaps", "none")
LDAP_FIELDS = tuple(LDAP_DEFAULTS)
# Changing one of these sends the stored bind password to another server, or less protected.
LDAP_TARGET = ("server_url", "security", "verify_certificate", "bind_dn")
PROVIDER_FIELDS = ("name", "issuer", "client_id", "scopes", "groups_claim", "allowed_domains", "required_groups",
                   "mappings", "trust_email_without_verified", "enabled", "internal_url")
PROVIDER_DEFAULTS: dict[str, Any] = {"name": "", "issuer": "", "client_id": "", "scopes": DEFAULT_SCOPES,
                                     "groups_claim": DEFAULT_GROUPS_CLAIM, "allowed_domains": [],
                                     "required_groups": [], "mappings": [], "trust_email_without_verified": False,
                                     "enabled": False, "internal_url": ""}
MAX_ADDRESS = 500
MAX_DN = 1000
MAX_FILTER = 1000
MAX_SECRET = 1024
MAX_ROWS = 200
DN_EXAMPLE = "dc=example,dc=com"
GROUP_DN_EXAMPLE = "cn=staff,ou=groups,dc=example,dc=com"
ATTRIBUTE = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}")
SCOPE = re.compile(r"[\x21\x23-\x5b\x5d-\x7e]+")  # a scope-token of RFC 6749, 3.3
DOMAIN = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# An issuer on the instance's own machine may use http (a provider for tests and trials).
LOOPBACK = ("localhost", "127.0.0.1", "::1")
PLACEHOLDER = re.compile(r"\{(username|dn)\}")



# --- reading a change ------------------------------------------------------------------------------------

def check_fields(changes: dict[str, Any], allowed: Iterable[str]) -> None:
    unknown = set(changes) - set(allowed)
    if unknown:
        raise ValueError(f"unknown fields: {', '.join(sorted(unknown))}")


def taken(changes: dict[str, Any], field: str, current: Any) -> Any:
    """The changed value of a field (None: the current one), of the kind of the current one."""
    value = changes.get(field)
    if value is None:
        return current
    if not isinstance(value, type(current)):
        raise TypeError(f"{field} must be {type(current).__name__}")
    return value.strip() if isinstance(value, str) else value


def secret_of(changes: dict[str, Any], field: str) -> str:
    """A secret as typed; "" keeps the stored one."""
    value = changes.get(field) or ""
    if not isinstance(value, str):
        raise TypeError(f"{field} must be text")
    return value


def text_problem(field: str, text: str, max_length: int, *, spaces: bool = True) -> FieldProblem | None:
    if len(text) > max_length:
        return FieldProblem(field, TOO_LONG, {"max": max_length})
    if has_control_characters(text) or (not spaces and any(ch.isspace() for ch in text)):
        return FieldProblem(field, NOT_ALLOWED)
    return None


def in_order(problems: Iterable[FieldProblem | None], order: tuple[str, ...]) -> list[FieldProblem]:
    """The problems by the order of their fields, the first of each field."""
    first: dict[str | None, FieldProblem] = {}
    for problem in problems:
        if problem is not None:
            first.setdefault(problem.field, problem)
    return sorted(first.values(), key=lambda problem: order.index(problem.field))


def mapping_rows(db: Session, rows: list[Any], key: str,
                 clean: Callable[[Any], tuple[str | None, FieldProblem | None]]) -> tuple[list[dict[str, Any]],
                                                                                        FieldProblem | None]:
    """The mappings of `rows` ({key: value, "group_id": id} or {key: value, "role": "admin"}), cleaned
    and each once; or the first problem (field "mappings")."""
    if len(rows) > MAX_ROWS:
        return [], FieldProblem("mappings", TOO_MANY, {"max": MAX_ROWS})
    cleaned: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or set(row) not in ({key, "group_id"}, {key, "role"}):
            raise ValueError(f"a mapping is {{{key!r}: ..., 'group_id': ...}} or {{{key!r}: ..., 'role': ...}}")
        target = {name: value for name, value in row.items() if name != key}
        if not isinstance(target.get("group_id", 0), int) or isinstance(target.get("group_id"), bool) \
                or not isinstance(target.get("role", ""), str):
            raise TypeError("a mapping's group_id is a number and its role text")
        value, problem = clean(row[key])
        if problem is None and target.get("role", "admin") != "admin":
            problem = FieldProblem("mappings", NEVER_OWNER)
        if problem is not None:
            return [], problem
        if {key: value, **target} not in cleaned:
            cleaned.append({key: value, **target})
    ids = {row["group_id"] for row in cleaned if "group_id" in row}
    known = {group_id for group_id in ids if projects.known_id(group_id)}
    if ids - set(db.scalars(select(Group.id).where(Group.id.in_(known)))):
        return [], FieldProblem("mappings", GROUP_GONE)
    return cleaned, None


# --- LDAP ------------------------------------------------------------------------------------------------

def normalize_dn(text: str) -> str:
    """The comparable form of a DN: names and values in lower case, no spaces around them
    (mappings and the required group are kept so, S18). ValueError for text that is no DN."""
    try:
        parts = parse_dn(text.strip(), escape=False, strip=True)
    except (LDAPException, ValueError, IndexError):
        raise ValueError(f"not a DN: {text[:200]!r}") from None
    return "".join(f"{name.strip().lower()}={value.strip().lower()}{separator}" for name, value, separator in parts)


def ldap_address(url: str) -> tuple[str, str, int | None] | None:
    """(scheme, host, port or None) of ldap://host[:port] or ldaps://host[:port]; None for
    anything else (a path, a user, a query)."""
    if any(ch.isspace() for ch in url):
        return None
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("ldap", "ldaps") or not parts.hostname or parts.username is not None \
            or parts.path not in ("", "/") or "?" in url or "#" in url:
        return None
    return parts.scheme, parts.hostname, port


def _address_problems(values: dict[str, Any], *, demo: bool) -> list[FieldProblem | None]:
    url, security = values["server_url"], values["security"]
    found = [None if security in SECURITY_MODES else FieldProblem("security", OPTION_UNKNOWN)]
    if not url:
        missing = values["enabled"] and not demo  # the demo directory needs no server
        return found + [FieldProblem("server_url", LDAP_ADDRESS_MISSING) if missing else None]
    problem = text_problem("server_url", url, MAX_ADDRESS)
    address = ldap_address(url)
    if problem is None and address is None:
        problem = FieldProblem("server_url", LDAP_ADDRESS)
    elif address is not None and security in SECURITY_MODES and (address[0] == "ldaps") != (security == "ldaps"):
        found.append(FieldProblem("security", LDAPS_SECURITY if address[0] == "ldaps" else LDAPS_ADDRESS))
    return found + [problem]


def _dn_problem(field: str, text: str, example: str = DN_EXAMPLE) -> FieldProblem | None:
    if not text:
        return None
    problem = text_problem(field, text, MAX_DN)
    if problem is not None:
        return problem
    try:
        normalize_dn(text)
    except ValueError:
        return FieldProblem(field, DN_INVALID, {"example": example})
    return None


def _one_filter(text: str) -> bool:
    """Whether the text is one filter in parentheses: the first one closes at the end."""
    depth, escaped = 0, False
    for position, char in enumerate(text):
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char in "()":
            depth += 1 if char == "(" else -1
            if depth < 0 or (depth == 0 and position != len(text) - 1):
                return False
    return text.startswith("(") and depth == 0


def _filter_problem(field: str, text: str, allowed: tuple[str, ...]) -> FieldProblem | None:
    """The user filter (allowed: {username}) or the group filter ({dn}, {username})."""
    user = allowed == ("username",)
    names = {name: "{" + name + "}" for name in allowed}
    if not text:
        return FieldProblem(field, USER_FILTER_MISSING) if user else None
    problem = text_problem(field, text, MAX_FILTER)
    if problem is not None:
        return problem
    if not _one_filter(text):
        return FieldProblem(field, FILTER_FORM, {"example": "(uid={username})" if user else "(member={dn})"})
    if not any(placeholder in text for placeholder in names.values()):
        return FieldProblem(field, USER_FILTER_PLACEHOLDER if user else GROUP_FILTER_PLACEHOLDER, names)
    left = PLACEHOLDER.sub(lambda match: "" if match[1] in allowed else match[0], text)
    if "{" in left or "}" in left:
        return FieldProblem(field, USER_FILTER_BRACES if user else GROUP_FILTER_BRACES, names)
    return None


def _group_dn(text: Any) -> tuple[str | None, FieldProblem | None]:
    if not isinstance(text, str):
        raise TypeError("a mapping's group is text")
    problem = _dn_problem("mappings", text.strip() or "?", GROUP_DN_EXAMPLE)
    return (None, problem) if problem is not None else (normalize_dn(text), None)


def ldap_values(db: Session, before: dict[str, Any], changes: dict[str, Any], *,
                demo: bool) -> tuple[dict[str, Any], list[FieldProblem | None]]:
    """The LDAP settings after `changes` (cleaned) and their problems; `before`: as stored."""
    values = {field: taken(changes, field, before[field]) for field in LDAP_FIELDS}
    found = _address_problems(values, demo=demo)
    found += [_dn_problem(field, values[field]) for field in ("bind_dn", "base_dn", "group_base_dn")]
    if values["enabled"] and not values["base_dn"]:
        found.append(FieldProblem("base_dn", BASE_DN_MISSING))
    found.append(_dn_problem("required_group", values["required_group"], GROUP_DN_EXAMPLE))
    if values["required_group"] and found[-1] is None:
        values["required_group"] = normalize_dn(values["required_group"])
    found.append(_filter_problem("user_filter", values["user_filter"], ("username",)))
    found.append(_filter_problem("group_filter", values["group_filter"], ("dn", "username")))
    for field, example in (("email_attribute", "mail"), ("name_attribute", "cn")):
        if not ATTRIBUTE.fullmatch(values[field]):
            found.append(FieldProblem(field, ATTRIBUTE_INVALID, {"example": example}))
    if changes.get("mappings") is not None:
        values["mappings"], problem = mapping_rows(db, values["mappings"], "group", _group_dn)
        found.append(problem)
    return values, found


# --- OpenID Connect providers -------------------------------------------------------------------------

def _secure(parts: SplitResult) -> bool:
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK)


def _issuer_problem(db: Session, issuer: str, provider: OidcProvider | None) -> FieldProblem | None:
    if len(issuer) > MAX_ISSUER:
        return FieldProblem("issuer", TOO_LONG, {"max": MAX_ISSUER})
    parts = urlsplit(issuer)
    try:
        parts.port  # noqa: B018 - checks the port
    except ValueError:
        return FieldProblem("issuer", ISSUER_FORM)
    # "|" separates the issuer from the subject in an account's external_id.
    if not _secure(parts) or not parts.hostname or parts.username is not None or any(char in issuer for char in "?#|") \
            or any(char.isspace() for char in issuer) or has_control_characters(issuer):
        return FieldProblem("issuer", ISSUER_FORM)
    other = select(OidcProvider.id).where(OidcProvider.issuer == issuer)
    if provider is not None:
        other = other.where(OidcProvider.id != provider.id)
    return FieldProblem("issuer", ISSUER_TAKEN) if db.scalar(other) is not None else None


def _scopes(values: dict[str, Any]) -> FieldProblem | None:
    """Check the scopes and keep them with one space between each two."""
    tokens = list(dict.fromkeys(values["scopes"].split()))
    if len(values["scopes"]) > MAX_SCOPES:
        return FieldProblem("scopes", TOO_LONG, {"max": MAX_SCOPES})
    if not all(SCOPE.fullmatch(token) for token in tokens):
        return FieldProblem("scopes", SCOPES_FORM, {"example": DEFAULT_SCOPES})
    values["scopes"] = " ".join(tokens)
    return None if "openid" in tokens else FieldProblem("scopes", SCOPES_OPENID)


def _texts(rows: list[Any], field: str, clean: Callable[[str], str]) -> list[str]:
    """The texts of a list, cleaned, without the empty ones and each once."""
    if not all(isinstance(row, str) for row in rows):
        raise TypeError(f"{field} is a list of texts")
    return list(dict.fromkeys(text for row in rows if (text := clean(row))))


def _list_problem(values: dict[str, Any], field: str, given: list[Any]) -> FieldProblem | None:
    """Clean allowed_domains or required_groups as changed; the first problem."""
    if len(given) > MAX_ROWS:
        return FieldProblem(field, TOO_MANY, {"max": MAX_ROWS})
    if field == "allowed_domains":
        values[field] = _texts(given, field, lambda row: row.strip().lower().removeprefix("@"))
        wrong = [domain for domain in values[field] if not DOMAIN.fullmatch(domain)]
        return FieldProblem(field, DOMAIN_INVALID, {"example": "example.com"}) if wrong else None
    values[field] = _texts(given, field, str.strip)
    return next(filter(None, (text_problem(field, group, MAX_CLAIM) for group in values[field])), None)


def _claim_value(text: Any) -> tuple[str | None, FieldProblem | None]:
    if not isinstance(text, str):
        raise TypeError("a mapping's claim is text")
    text = text.strip()
    if not text:
        return None, FieldProblem("mappings", GROUP_VALUE_MISSING)
    problem = text_problem("mappings", text, MAX_CLAIM)
    return (None, problem) if problem is not None else (text, None)


def _internal_problem(values: dict[str, Any]) -> FieldProblem | None:
    """The internal address (the owner, 3. 12.): empty, or http(s)://host[:port], kept without a trailing slash; a path
    may follow (plan 68), which only finds the issuer (_found_issuer_problem) and is not kept."""
    text = values["internal_url"].rstrip("/")
    values["internal_url"] = text
    if not text:
        return None
    parts = urlsplit(text)
    try:
        parts.port  # noqa: B018 - checks the port
    except ValueError:
        return FieldProblem("internal_url", INTERNAL_FORM)
    if len(text) > MAX_ISSUER or parts.scheme not in ("http", "https") or not parts.hostname \
            or parts.query or parts.fragment or "?" in text or "#" in text or parts.username is not None \
            or any(char.isspace() for char in text) or has_control_characters(text):
        return FieldProblem("internal_url", INTERNAL_FORM)
    values["internal_url"] = f"{parts.scheme}://{parts.netloc.lower()}"
    return None


# names only a network's inside resolves (a cluster, a home or an office network), never people's browsers
INSIDE_SUFFIXES = (".svc", ".cluster.local", ".local", ".internal", ".lan", ".localdomain", ".home.arpa")
DEFAULT_PORTS = {"http": 80, "https": 443}


def _of_the_inside(found: SplitResult, internal: SplitResult) -> bool:
    """Whether an issuer found at the internal address names the inside (review of plan 68, I2): the internal host and
    port whatever the scheme (Keycloak turning the request's scheme into https), a name without a dot, or a name of a
    network's inside. This computer (loopback) stays allowed, as for an issuer typed."""
    host = (found.hostname or "").lower()
    if host in LOOPBACK:
        return False
    port = found.port or DEFAULT_PORTS.get(found.scheme)
    same = host == (internal.hostname or "").lower() and port == (internal.port or DEFAULT_PORTS.get(internal.scheme))
    return same or "." not in host or host.endswith(INSIDE_SUFFIXES)


def _found_issuer_problem(values: dict[str, Any], typed_internal: str) -> FieldProblem | None:
    """With the issuer empty, the one the provider names at the internal address as typed, with its path, becomes it;
    refused when there is no such path, the provider does not say, or it names an address of the inside (the owner,
    8. 12.: the internal address as the only thing to fill in)."""
    from . import oidc  # oidc reads LOOPBACK from here

    if not urlsplit(typed_internal).path.strip("/"):
        return FieldProblem("issuer", ISSUER_OR_INTERNAL)
    try:
        issuer = oidc.issuer_at(typed_internal)
    except (oidc.Unavailable, oidc.Invalid) as error:
        return FieldProblem("issuer", ISSUER_NOT_FOUND, {"reason": str(error)[:300]})
    if _of_the_inside(urlsplit(issuer), urlsplit(values["internal_url"])) or not _secure(urlsplit(issuer)):
        return FieldProblem("issuer", ISSUER_FOUND_INTERNAL, {"issuer": issuer[:MAX_ISSUER]})
    values["issuer"] = issuer
    return None


def provider_problems(db: Session, provider: OidcProvider | None, values: dict[str, Any], changes: dict[str, Any],
                      *, public_origin: str | None) -> list[FieldProblem | None]:
    """Check and clean `values`, the provider's fields after `changes`."""
    found: list[FieldProblem | None] = list(projects.name_problems(
        values["name"], max_length=MAX_PROVIDER_NAME, max_key_length=4 * MAX_PROVIDER_NAME, texts=NAME_TEXTS))
    typed_internal = values["internal_url"]  # the cleaning keeps only its server; its path finds an empty issuer
    internal = _internal_problem(values)
    found.append(internal)
    if values["issuer"].strip() or internal is not None:
        found.append(_issuer_problem(db, values["issuer"], provider))
    else:  # only the internal address: the issuer found at the provider (plan 68)
        found.append(_found_issuer_problem(values, typed_internal) or _issuer_problem(db, values["issuer"], provider))
    found.append(FieldProblem("client_id", CLIENT_ID_MISSING) if not values["client_id"] else
                 text_problem("client_id", values["client_id"], MAX_CLIENT_ID))
    found.append(_scopes(values))
    found.append(FieldProblem("groups_claim", CLAIM_MISSING, {"example": DEFAULT_GROUPS_CLAIM})
                 if not values["groups_claim"] else
                 text_problem("groups_claim", values["groups_claim"], MAX_CLAIM, spaces=False))
    for field in ("allowed_domains", "required_groups"):
        if changes.get(field) is not None:
            found.append(_list_problem(values, field, values[field]))
    if changes.get("mappings") is not None:
        values["mappings"], problem = mapping_rows(db, values["mappings"], "claim", _claim_value)
        found.append(problem)
    if values["enabled"] and not public_origin:
        found.append(FieldProblem("enabled", PUBLIC_URL_NEEDED))
    return found


def client_secret_problem(provider: OidcProvider | None, before: dict[str, Any], values: dict[str, Any],
                          secret: str) -> FieldProblem | None:
    """The new secret is too long, or none is given though none is stored or the issuer changes (S11)."""
    if len(secret) > MAX_SECRET:
        return FieldProblem("client_secret", TOO_LONG, {"max": MAX_SECRET})
    stored = provider is not None and provider.client_secret is not None
    if not secret and not stored:
        return FieldProblem("client_secret", CLIENT_SECRET_MISSING)
    if not secret and (values["issuer"] != before["issuer"]
                       or (values["internal_url"] and values["internal_url"] != before["internal_url"])):
        return FieldProblem("client_secret", SECRET_AGAIN)  # or a new internal address (3. 12.)
    return None
