# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the clients of Infisical and Vault share (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24,
Task 2): a secret as Flowyard sees it (how a credential names it, the keys it carries, the credential Flowyard
made it for), the failures in words, the names of the secrets Flowyard makes, and one HTTP call through the
runs' client and its guard, the connection's own host allowed for it only."""
from __future__ import annotations

import dataclasses
import io
import re
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

from .. import i18n
from ..i18n_keys import N_
from ..net import client as http

DID_NOT_ANSWER = N_("The vault {name} did not answer.")
REFUSED = N_("The vault {name} refused Flowyard's sign-in.")
DENIED = N_("The vault {name} does not let Flowyard do this.")
# With the vault's own words, and the step of a Test (the owner, 30. 11.: without them nobody knows what happened).
REFUSED_SAYING = N_("The vault {name} refused Flowyard's sign-in: {detail}")
DENIED_SAYING = N_("The vault {name} does not let Flowyard do this: {detail}")
SIGNING_IN = N_("Signing in")
READING_PRODUCTION = N_("Reading production ({where})")
READING_UAT = N_("Reading UAT ({where})")
STEP_FAILED = N_("{step} failed: {sentence}")
TOO_BIG = N_("The vault {name} answered with more than Flowyard reads.")
SAID = N_("The vault {name} answered {status}: {detail}")
GONE = N_("The secret {secret} is no longer in {name}.")
# An Infisical identity that may describe secrets but not read their values (no Read Value): never a stand-in sent
HIDDEN = N_("The vault {name} hides the value of {secret} from Flowyard: let its identity read secret values "
            "(Read Value) in the project.")
NOT_OURS = N_("A secret {secret} that Flowyard did not make is already in {name}.")
BAD_REF = N_("“{secret}” names no secret of {name}.")
TIMEOUT = 15
# Flowyard's own secret of a credential in one place: a mark made at random for that placing (review of plan
# 24, I2: the credential's id alone was shared by two connections to one vault, or two instances)
OWN = re.compile(r"(?<![a-z0-9-])fy-own-([a-z0-9]{1,24})(?![a-z0-9-])")
MARK = re.compile(r"[a-z0-9]{1,24}")
PART = re.compile(r"[A-Za-z0-9_.-]{1,200}")


@dataclasses.dataclass(frozen=True)
class Secret:
    ref: str  # how a credential names it (a path in the connection's folder, and in Vault "#" a key of its data)
    keys: frozenset[str]  # the keys of projects and workflows it carries
    own: str | None  # the mark of the credential's placing Flowyard made it for, None: not Flowyard's


class StoreFailed(Exception):
    """A vault that did not answer, refused, or no longer has a secret: `message` a translation key, `values`
    fill it (never a secret)."""

    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message)
        self.message, self.values = message, values
        self.step: str | None = None  # where a Test stopped (step()), a translation key, and its values
        self.step_values: dict[str, Any] = {}


@contextmanager
def step(key: str, **values: Any) -> Iterator[None]:
    """A step of a Test: a StoreFailed inside it says where it happened (the innermost step wins)."""
    try:
        yield
    except StoreFailed as failed:
        if failed.step is None:
            failed.step, failed.step_values = key, values
        raise


def words(failed: StoreFailed, language: str | None = None) -> str:
    """A failure in words of `language`: "{step} failed: {sentence}" when it happened in a step of a Test."""
    sentence = i18n.translate_with(failed.message, language, **failed.values)
    if failed.step is None:
        return sentence
    return i18n.translate_with(STEP_FAILED, language, step=i18n.translate_with(failed.step, language, **failed.step_values),
                               sentence=sentence)


def own_of(text: str) -> str | None:
    found = OWN.search((text or "").lower())
    return found.group(1) if found else None


def _word(text: str) -> str:
    """ASCII upper case, digits and _ (Infisical's names of secrets)."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"_+", "_", re.sub(r"[^A-Z0-9]", "_", ascii_text.upper())).strip("_")


def secret_folder(credential: str, mark: str) -> str:
    """The folder of a credential's own secrets (plan 28; the owner, 30. 11.): its name and its mark."""
    return "_".join(part for part in (_word(credential)[:60], mark.upper()) if part)


def field_name(field: str) -> str:
    """The name of a field's secret in its credential's folder."""
    return _word(field)[:40] or "VALUE"


def parts(ref: str) -> list[str]:
    """The parts of a path a credential names (StepFailed-free: ValueError for one that climbs or is odd)."""
    found = ref.strip("/").split("/")
    if not found or any(part in (".", "..") or not PART.fullmatch(part) for part in found):
        raise ValueError(ref)
    return found


def _allowed(url: str) -> str:
    split = urlsplit(url)
    host = f"[{split.hostname}]" if ":" in (split.hostname or "") else (split.hostname or "")
    return f"{host}:{split.port}" if split.port else host


def call(name: str, method: str, url: str, *, headers: list[tuple[str, str]], params: list[tuple[str, str]] | None = None,
         json_body: Any = None, content: bytes | None = None, data: dict[str, str] | None = None) -> http.Answer:
    """One request to a vault; StoreFailed when it does not answer or answers too much (the guard with its host
    allowed). `content`: the body's exact bytes (AWS signs them; plan 46); `data`: a form (Azure's sign-in)."""
    def no_file(*_args: Any) -> Any:
        raise StoreFailed(TOO_BIG, name=name)

    try:
        return http.send(method, url, params=params or [], headers=headers, json_body=json_body,
                         content=io.BytesIO(content) if content is not None else None, data=data, timeout=TIMEOUT,
                         allowed=[_allowed(url)], form="auto", to_file=no_file, secret_headers=("authorization",
                                                                                                 "x-vault-token"))
    except http.RequestFailed as failed:
        raise StoreFailed(TOO_BIG if failed.kind == "too_big" else DID_NOT_ANSWER, name=name) from None


def _detail(answer: http.Answer) -> str:
    """The server's own words of an answer, on one line and cut (a vault never sends a secret back in them)."""
    body = answer.body
    found = (body.get("message") or "; ".join(map(str, body.get("errors") or []))) if isinstance(body, dict) \
        else str(body or "")
    return " ".join(str(found).split())[:200]


def failed(name: str, answer: http.Answer) -> StoreFailed:
    """What an answer other than the one expected says: its status and the server's words."""
    detail = _detail(answer)
    if answer.status == 401:
        return StoreFailed(REFUSED_SAYING, name=name, detail=detail) if detail else StoreFailed(REFUSED, name=name)
    if answer.status == 403:  # signed in, but its identity may not (a policy): never "refused the sign-in"
        return StoreFailed(DENIED_SAYING, name=name, detail=detail) if detail else StoreFailed(DENIED, name=name)
    return StoreFailed(SAID, name=name, status=answer.status, detail=detail)


def answered(name: str, answer: http.Answer, *, missing: tuple[int, ...] = (404,)) -> dict[str, Any] | None:
    """The body of an answer of 200; None when its status says the thing is not there (`missing`); StoreFailed
    (failed()) for any other status, or a body that is no JSON object."""
    if answer.status in missing:
        return None
    if answer.status != 200 or not isinstance(answer.body, dict):
        raise failed(name, answer)
    return answer.body
