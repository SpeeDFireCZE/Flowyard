# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the clients of the vaults share (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 2): a secret as
Flowyard sees it (how a credential names it, the keys it carries, the credential Flowyard made it for), the failures in
words, the names of the secrets Flowyard makes, and one HTTP call through the runs' client and its guard, the
connection's own host allowed for it only.

A client is made for one thing asked of a vault (a save, a list, a run's reading) with all it needs of the database read
before: nothing of the database is held while a vault takes its time. What the clients do, each in its vault's way:
- list(environment, wanted) gives the secrets a credential can name, without their values (`cut`: there were more), and
  read(environment, ref) one with its value;
- put_own, rekey_own and delete_own write and delete the secret Flowyard keeps for a credential under its `mark`, and
  holds() says whether it is there; never one Flowyard did not make;
- test() signs in and lists both environments."""
from __future__ import annotations

import copy
import dataclasses
import io
import logging
import math
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

from .. import i18n, strict_json
from ..credentials.runtime import mask, request_failed
from ..i18n_keys import N_
from ..net import client as http
from ..whole_numbers import is_number

log = logging.getLogger("flowyard.secrets")

DID_NOT_ANSWER = N_("The vault {name} did not answer: {why_said}")
SILENT = N_("it did not answer a moment ago, so it is not asked for {seconds} seconds.")
REFUSED = N_("The vault {name} refused Flowyard's sign-in.")
DENIED = N_("The vault {name} does not let Flowyard do this.")
# With the vault's own words, and the step of a Test (the owner, 30. 11.: without them nobody knows what happened).
REFUSED_SAYING = N_("The vault {name} refused Flowyard's sign-in: {detail}")
DENIED_SAYING = N_("The vault {name} does not let Flowyard do this: {detail}")
SIGNING_IN = N_("Signing in")
READING = (("production", N_("Reading production ({where})")), ("uat", N_("Reading UAT ({where})")))
STEP_FAILED = N_("{step} failed: {sentence}")
TOO_BIG = N_("The vault {name} answered with more than Flowyard reads.")
SAID = N_("The vault {name} answered {status}: {detail}")
GONE = N_("The secret {secret} is no longer in {name}.")
# An Infisical identity that may describe secrets but not read their values (no Read Value): never a stand-in sent
HIDDEN = N_("The vault {name} hides the value of {secret} from Flowyard: let its identity read secret values "
            "(Read Value) in the project.")
NOT_OURS = N_("A secret {secret} that Flowyard did not make is already in {name}.")
BAD_REF = N_("“{secret}” names no secret of {name}.")
TIMEOUT = 15  # seconds a vault has for one answer
SECONDS = 60  # and for all that one thing asked of it takes
SILENT_FOR = 20  # how long one that did not answer in time is not asked again
# Flowyard's own secret of a credential in one place: a mark made at random for that placing (review of plan
# 24, I2: the credential's id alone was shared by two connections to one vault, or two instances)
OWN = re.compile(r"(?<![a-z0-9-])fy-own-([a-z0-9]{1,24})(?![a-z0-9-])")
MARK = re.compile(r"[a-z0-9]{1,24}")
PART = re.compile(r"[A-Za-z0-9_.-]{1,200}")
now = time.monotonic  # the clock of the waiting (tests move it)
_silent: dict[str, float] = {}  # by a vault's server: until when it is not asked
_tokens: dict[tuple[str, ...], tuple[str, float]] = {}  # what a sign-in gave, by Client.account, and until when it is good


@dataclasses.dataclass(frozen=True)
class Secret:
    ref: str  # how a credential names it (a path in the connection's folder, and in Vault "#" a key of its data)
    keys: frozenset[str]  # the keys of projects and workflows it carries
    own: str | None  # the mark of the credential's placing Flowyard made it for, None: not Flowyard's
    value: str = dataclasses.field(default="", repr=False)  # of one that was read


class StoreFailed(Exception):
    """A vault that did not answer, refused, or no longer has a secret: `message` a translation key, `values`
    fill it (never a secret)."""

    def __init__(self, message: str, **values: Any) -> None:
        super().__init__(message)
        self.message, self.values = message, values
        self.step: str | None = None  # where a Test stopped (step()), a translation key, and its values
        self.step_values: dict[str, Any] = {}

    @property
    def denied(self) -> bool:
        """It is about this one secret, or names none: another may be read."""
        return self.message in (DENIED, DENIED_SAYING, BAD_REF, GONE)

    @property
    def outage(self) -> bool:
        """The vault did not answer, refused Flowyard's own sign-in, or failed itself (5xx)."""
        return self.message in (DID_NOT_ANSWER, REFUSED, REFUSED_SAYING, TOO_BIG) \
            or self.message == SAID and int(self.values.get("status") or 0) >= 500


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


def own_in(tags: dict[str, Any] | None) -> str | None:
    """The mark in the tags or metadata of a credential's own secret; None for any other's."""
    mark = str((tags or {}).get("flowyard_own") or "")
    return mark if MARK.fullmatch(mark) else None


def fields_in(text: str | None) -> dict[str, str] | None:
    """The fields of a secret that is a JSON object, as texts; None for any other text."""
    try:
        found = strict_json.loads(text or "")
    except ValueError:
        return None
    return {str(key): str(one) for key, one in found.items()} if isinstance(found, dict) else None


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
         json_body: Any = None, content: bytes | None = None, data: dict[str, str] | None = None,
         timeout: float = TIMEOUT, hide: Iterable[str] = ()) -> http.Answer:
    """One request to a vault; StoreFailed when it does not answer or answers too much (the guard with its host
    allowed). `content`: the body's exact bytes (AWS signs them; plan 46); `data`: a form (Azure's sign-in); `hide`: what
    its words may repeat, as they may the token of the sign-in (an error page that shows the request)."""
    tokens = [value.rpartition(" ")[2] for name, value in headers if name in ("Authorization", "X-Vault-Token")]
    hidden = [one for one in [*hide, *tokens] if len(one) >= 3]
    try:
        server = http.checked_url(url).split("/")[2]
        if _silent.get(server, 0.0) > now():
            raise StoreFailed(DID_NOT_ANSWER, name=name, why_said=SILENT, seconds=SILENT_FOR)
        answer = http.send(method, url, params=params or [], headers=headers, json_body=json_body,
                           content=io.BytesIO(content) if content is not None else None, data=data, timeout=timeout,
                           allowed=[_allowed(url)], follow=False)
    except http.RequestFailed as failed:
        if failed.kind == "timeout" and timeout >= TIMEOUT:
            _silent[server] = now() + SILENT_FOR
        if failed.kind == "too_big":
            raise StoreFailed(TOO_BIG, name=name) from None
        raise StoreFailed(DID_NOT_ANSWER, name=name, **request_failed(failed, hidden).said()) from None
    if answer.status >= 300:
        answer.body = mask(answer.body, hidden)
    return answer


def ask_again() -> None:
    """A vault that did not answer is asked at once (an admin's Test)."""
    _silent.clear()


def _detail(answer: http.Answer) -> str:
    """The server's own words of an answer, on one line and cut."""
    body = answer.body
    found = (body.get("message") or "; ".join(map(str, body.get("errors") or []))) if isinstance(body, dict) \
        else str(body or "")
    return " ".join(str(found).split())[:200]


class Client:
    """A vault of a connection: `secret` is how Flowyard signs in there."""

    def __init__(self, name: str, secret: dict[str, str]) -> None:
        self.name, self.secret, self.cut = name, secret, False
        self.ends = now() + SECONDS
        self._seen: dict[Any, Any] = {}  # what was read: a credential's values are often keys of one secret

    account: tuple[str, ...] = ()  # where and as whom Flowyard signs in, for a vault whose sign-in gives a token
    renews = False  # whether what Flowyard signs in with ends unless it is renewed (keep_alive)

    def keep_alive(self) -> float | None:
        """What Flowyard signs in with renewed; the seconds it has left, None for what does not end."""
        return None

    def _call(self, method: str, url: str, *, hide: Iterable[str] = (), **request: Any) -> http.Answer:
        left = self.ends - now()
        if left <= 0:
            raise StoreFailed(DID_NOT_ANSWER, name=self.name, why_said=http.MESSAGES["timeout"], seconds=SECONDS)
        return call(self.name, method, url, timeout=min(TIMEOUT, math.ceil(left)), hide=[*self.secret.values(), *hide], **request)

    def anew(self) -> Any:
        """The same client for another thing asked of the vault, with a time of its own."""
        other = copy.copy(self)
        other.ends, other.cut, other._seen = now() + SECONDS, False, {}
        return other

    def _sign_in(self) -> tuple[str, Any]:
        """A new token, and the seconds it lasts."""
        raise NotImplementedError(type(self).__name__)

    def _token(self, again: bool = False) -> tuple[str, bool]:
        """(the token, whether it was just made): one is kept for most of its time; `again`: a new one."""
        token, until = _tokens.get(self.account, ("", 0.0))
        if until > time.monotonic() and not again:
            return token, False
        token, lasts = self._sign_in()
        _tokens[self.account] = token, time.monotonic() + max(1.0, (lasts if is_number(lasts) else 300) * 0.8)
        return token, True

    def _with_token(self, ended: int, ask: Callable[[str], http.Answer]) -> http.Answer:
        """What `ask` gives with the token, asked once more with a new one when a kept one ended early. The vault says it
        with the status `ended`, as it does of a policy: with a token just made that is no reason to sign in again."""
        token, fresh = self._token()
        answer = ask(token)
        return answer if fresh or answer.status != ended else ask(self._token(again=True)[0])

    def _once(self, key: Any, ask: Callable[[], Any]) -> Any:
        if key not in self._seen:
            self._seen[key] = ask()
        return self._seen[key]

    def _failed(self, answer: http.Answer) -> StoreFailed:
        """What an answer other than the one expected says: its status and the server's words."""
        detail = _detail(answer)
        if answer.status == 401:
            return self._refused(answer)
        if answer.status == 403:  # signed in, but its identity may not (a policy): never "refused the sign-in"
            return StoreFailed(DENIED_SAYING, name=self.name, detail=detail) if detail \
                else StoreFailed(DENIED, name=self.name)
        return StoreFailed(SAID, name=self.name, status=answer.status, detail=detail)

    def _refused(self, answer: http.Answer) -> StoreFailed:
        """A sign-in the vault refused, whatever the status it says so with."""
        detail = _detail(answer)
        return StoreFailed(REFUSED_SAYING, name=self.name, detail=detail) if detail else StoreFailed(REFUSED, name=self.name)

    def _answered(self, answer: http.Answer, *, missing: tuple[int, ...] = (404,)) -> dict[str, Any] | None:
        """The body of an answer of 200; None when its status says the thing is not there (`missing`); StoreFailed
        (_failed) for any other status, or a body that is no JSON object."""
        if answer.status in missing:
            return None
        if answer.status != 200 or not isinstance(answer.body, dict):
            raise self._failed(answer)
        return answer.body

    def _offered(self, names: Iterable[str], look: Callable[[str], list[Secret]]) -> list[Secret]:
        """What `look` finds of each name; one a credential could not name, or Flowyard may not read, is left out and
        counted in the log: it stopped every save and deletion in the vault (audit of 24. 12. 2026)."""
        found, left_out = [], 0
        for name in names:
            if now() > self.ends - 1:
                self.cut = True
                break
            try:
                found += look(name)
            except StoreFailed as failed:
                if not failed.denied:
                    raise
                left_out += 1
        if left_out:
            log.info("%s secrets of the vault %s are not offered: Flowyard may not read them, or no credential could "
                     "name them", left_out, self.name)
        return sorted(found, key=lambda one: one.ref)
