# SPDX-License-Identifier: AGPL-3.0-or-later
"""Secrets somebody typed into a node of n8n (plan 80; the owner, 11. 12. 2026): they belong into a credential, never into the
workflow nor into a note. One is known by the name it stands under ("password": , token= , --password , a header
Authorization), by its place (a sign-in in an address) or by its look (a private key, a bot's token). What an expression
gives is none; a text in quotes inside one is typed too.

A file is anybody's: every pattern here takes time with the length of the text and nothing else."""
from __future__ import annotations

import itertools
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from ..masking import MASK
from . import in_code
from .texts import MARK, marked

_NAMES = re.compile(r"passw|passphrase|passcode|(?<!by)(?<!com)pass(?![a-z])|pwd|secret|token(?![a-z])|api[\s_-]?key|authorization"
                    r"|cookies?(?![a-z])|(?:private|access|auth|account|client|consumer|encryption|licen[cs]e|master|service|shared"
                    r"|signing|subscription)[\s_-]?key(?![a-z])|(?<![a-z])x-(?:auth|session(?:-id)?)(?![\w-])"
                    r"|heslo(?![a-z])|kennwort|contrase[nñ]a|mot[\s_-]de[\s_-]passe|has[lł]o(?![a-z])|senha(?![a-z])", re.IGNORECASE)
# no passengers, tokenize or max_tokens
_NO_NAMES = re.compile(r"(?:page|next|prev(?:ious)?|continuation|sync)[_-]?token", re.IGNORECASE)  # where a list goes on
_ADDRESS_IS_ONE = re.compile(r"webhook_?ur[il]", re.IGNORECASE)  # whoever knows it may write there
_LINES = re.compile(r"authorization|cookie", re.IGNORECASE)  # a header whose value has blanks in it

_ENDS = {sign: re.compile(said + sign, re.DOTALL) for sign, said in in_code.IN_QUOTES.items()}
_TO_THE_END = re.compile(r"[^\n\r\"'`]*")  # of the line
_WORD, _WORDS = re.compile(r"[^\s\"'`&,;{}]*"), re.compile(r"[^\n\r\"'`,;{}]*")
_FLAG = re.compile(r"(?<![\w-])--?([\w-]{2,40})[ \t]{1,9}(?=[^\s-])")
# what a command or a query signs in with
_SIGNED_IN = re.compile(r"""(?<![\w-])(?:-u|--user|--proxy-user)[ \t=]{0,9}["']?[^\s"':]{1,200}:([^\s"']{1,500})  # of curl
    |\bmysql\w{0,9}\b[^\n|;&]{0,100}?[ \t]-p["']?([^\s"']{1,500})
    |\b(?:sshpass[ ]{1,9}-p|(?:docker|podman)[ ]{1,9}login\b[^\n|;&]{0,100}?[ ]-p|redis-cli\b[^\n|;&]{0,100}?[ ]-a|ldap\w{1,9}\b[^\n|;&]{0,200}?[ ]-w)[ \t]{0,9}["']?([^\s"']{1,500})
    |(?<![\w-])-U[ \t]{0,9}["']?[^\s%"']{1,100}%([^\s"']{1,500})  # of smbclient
    |\becho[ \t]{1,9}(?:-n[ \t]{1,9})?["']?([^\s"'|]{1,500})["']?[ \t]{0,9}\|[ \t]{0,9}(?:sudo|chpasswd|passwd|docker|podman|kinit)\b
    |\b(?i:password|identified[ \t]{1,9}by(?:[ \t]{1,9}password)?)[ \t]{1,9}'([^'\n]{1,500})'""", re.VERBOSE)
_IN_XML = re.compile(r"<(?:[\w.-]{1,40}:)?([\w.-]{1,60})(?:\s[^<>]{0,300})?>(?:<!\[CDATA\[)?([^<>]{1,4000})(?=</|\]\]>)")
SIGN_IN = re.compile(r"(?<=://)[^/?#\s\"'<>`\\]{1,600}@")  # bob:password@ : it ends where a path, a query or a fragment begins
_LOOKS = re.compile(r"""(?<![\w-])eyJ[\w-]{10,2000}\.[\w-]{10,4000}\.[\w-]{0,2000}
    |(?<![\w-])(?:sk-|gh[opsur]_|github_pat_|glpat-|xox[a-z]-|AKIA|ASIA|AIza|SG\.|shpat_|hf_|npm_|dop_v1_)[\w.-]{16,400}
    |(?<=[Bb]earer[ ])(?=[\w.~+/-]{0,200}[0-9])[\w.~+/-]{20,4000}
    |(?<=/bot)[0-9]{5,15}:[\w-]{20,60}  # of Telegram, in the address of its calls
    |(?<=hooks\.slack\.com/)(?:services|workflows|triggers)/[\w/-]{10,200}
    |(?<=/api/webhooks/)[0-9]{5,25}/[\w-]{10,200}
    |(?<=webhook\.office\.com/)[^\s"'<>]{20,600}""", re.VERBOSE)
_IN_A_QUERY = re.compile(r"(?<=[?&])([\w.%-]{1,60})=([^&#\s\"'`]{1,4000})")
# in a query, when its value looks like one
_MAY_BE_ONE = re.compile(r"(?:x-(?:amz|goog|ms)-)?(?:key|sig|signature|code|sid|hash|auth|app_?id)", re.IGNORECASE)
_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_SCHEME = re.compile(r"(?:Bearer|Basic|Token|Digest|Splunk|ApiKey|Key)(?:\s+|\Z)", re.IGNORECASE)  # at the beginning of a value
_LABEL = r"(?:[\w.-]{1,20}\s){0,2}[\w.-]{1,15}[:=]\s?[\"']?"  # key= before what an expression gives
_LABELLED = re.compile(rf"\A{_LABEL}(?=\x00)")
_ELSEWHERE = re.compile(r"\$[\w{(].*|%s|%\(.*|\?|:\w+", re.DOTALL)  # a variable of a shell, a parameter of a query


def names_a_secret(name: Any) -> bool:
    return bool(_NAMES.search(str(name))) and not _NO_NAMES.search(str(name))


@dataclass(frozen=True)
class Typed:
    """A secret as it was typed, and the name it stands under ("" when it is known by its place or its look). `code`: a whole
    text in quotes inside an expression; `part`: more stands beside it, which nothing can take the place of."""
    name: str
    value: str
    code: bool = False
    part: bool = False


Put = Callable[[Typed], str | None]  # what takes its place; None: it stays


def _typed(value: str) -> bool:
    """Whether some of a value was typed: more than how it signs in, or the name of what holds it."""
    value = value.strip()
    scheme = _SCHEME.match(value)
    value = _LABELLED.sub("", value[scheme.end():] if scheme else value).strip()
    return any(re.search(r"\w", piece) for piece in MARK.split(value)[::2]) and not _ELSEWHERE.fullmatch(value)


def _by_machine(value: str) -> bool:
    return len(value) >= 16 and any(map(str.isdigit, value)) and any(map(str.isalpha, value))


# --- where they stand -------------------------------------------------------------------------------------------------

Span = tuple[int, int, str]  # from, to, the name


def _quote_at(text: str, at: int, around: str) -> str:
    """The quote a value begins with, "" for none: with as many backslashes as the one `around` its name has, in a text of a text;
    a backslash alone behind a name without any."""
    quote = around if around.startswith("\\") else text[at:at + 1]
    return quote if quote in _ENDS or quote.startswith("\\") and text.startswith(quote, at) else ""


def _closing(text: str, start: int, quote: str) -> int:
    """Where the quote ends the value that begins at `start`; -1: nowhere."""
    if quote not in _ENDS:
        return text.find(quote, start)
    closed = _ENDS[quote].match(text, start)
    return closed.end() - 1 if closed else -1


def _reach(name: str, sign: str) -> re.Pattern[str]:
    """How far a value without quotes goes: a header's to the end of the line, one behind a colon over several words."""
    if _LINES.search(name):
        return _TO_THE_END
    return _WORDS if ":" in sign else _WORD


def _named(text: str, strict: bool) -> Iterator[Span]:
    """What stands under a secret's name; `strict`: only in quotes under a name in quotes, as JSON has it: "Password: ask
    Joe" is none."""
    endless: set[str] = set()  # the quotes no text ends with from here on
    at = 0
    for found in in_code.NAMED.finditer(text):
        name, start = found["name"], found.end()
        if found.start() < at or not names_a_secret(name) or strict and not found["quote"]:
            continue
        if quote := _quote_at(text, start, found["quote"]):
            start += len(quote)
            end = -1 if quote in endless else _closing(text, start, quote)
            if end < 0:
                endless.add(quote)
                end = _TO_THE_END.match(text, start).end()
        elif strict:
            continue
        else:
            end = _reach(name, text[found.end("name"):start]).match(text, start).end()
        if _typed(text[start:end]):
            yield start, end, name
            at = end


def _named_marks(plain: str, strict: bool) -> Iterator[tuple[int, str]]:
    """(the number of a {{ }}, the secret's name it stands right behind): a text in quotes inside it is one."""
    for found in in_code.NAMED.finditer(plain):
        if names_a_secret(found["name"]) and (found["quote"] or not strict):
            start = found.end() + len(_quote_at(plain, found.end(), found["quote"]))
            scheme = _SCHEME.match(plain, start)
            if mark := MARK.match(plain, scheme.end() if scheme else start):
                yield int(mark[1]), found["name"]


def _flags(text: str) -> Iterator[Span]:
    """What a command is given: --password x, curl -u bob:x, sshpass -p x."""
    for found in _FLAG.finditer(text):
        if names_a_secret(found[1]):
            start = found.end() + (text[found.end()] in "\"'")
            end = _WORD.match(text, start).end()
            if _typed(text[start:end]):
                yield start, end, found[1]
    for found in _SIGNED_IN.finditer(text):
        if _typed(found[found.lastindex]):
            yield *found.span(found.lastindex), ""


def _queried(text: str, every: bool) -> Iterator[Span]:
    """In the query of an address; `every`: also those a secret's name says (elsewhere _named finds them)."""
    for found in _IN_A_QUERY.finditer(text):
        name = unquote(found[1])
        if (every or name != found[1]) and names_a_secret(name) and _typed(found[2]) or _MAY_BE_ONE.fullmatch(name) and _by_machine(found[2]):
            yield *found.span(2), name


def _tagged(text: str) -> Iterator[Span]:
    """<password>x</password>"""
    for found in _IN_XML.finditer(text):
        if names_a_secret(found[1]) and _typed(found[2]):
            yield *found.span(2), found[1]


def _signed_in(text: str) -> Iterator[Span]:
    """Each name and password (or a token alone) in an address, when what signs in was typed."""
    for found in SIGN_IN.finditer(text):
        name, _sign, password = found[0][:-1].partition(":")
        if _typed(password or name):
            yield found.start(), found.end() - 1, ""


def _keys(text: str) -> Iterator[Span]:
    at = 0
    while found := _KEY.search(text, at):
        end = text.find("-----END", found.end())
        at = len(text) if end < 0 else _TO_THE_END.match(text, end).end()
        yield found.start(), at, ""


def _places(text: str, how: str) -> list[Span]:
    """In order, none over another."""
    found = [*_signed_in(text), *_keys(text), *((*one.span(), "") for one in _LOOKS.finditer(text)), *_queried(text, how == "url")]
    if how != "url":
        found += [*_named(text, how == "json"), *_tagged(text)]
    if how == "text":
        found += _flags(text)
    places: list[Span] = []
    for one in sorted(found, key=lambda one: (one[0], -one[1])):
        if not places or one[0] >= places[-1][1]:
            places.append(one)
    return places


# --- what takes their place -------------------------------------------------------------------------------------------

def _changed(text: str, places: list[Span], put: Put, part: bool = False) -> str:
    made, at = [], 0
    for start, end, name in places:
        value = text[start:end]
        if (new := put(Typed(name, value, part=part or bool(MARK.search(value))))) is not None:
            made += [text[at:start], new]
            at = end
    return "".join([*made, text[at:]])


def _in_code(source: str, put: Put, under: str = "") -> str:
    """The same in an expression or in JavaScript: only its texts in quotes are typed. `under`: the name all of it stands under."""
    made, at = [], 0
    for one in in_code.texts(source, names_a_secret):
        if name := one.name or (under if one.given else ""):
            new = put(Typed(name, one.says, code=True)) if _typed(one.says) and not re.fullmatch(_LABEL, one.says) else None
        else:  # what stands beside it in the quotes nothing can take the place of
            inside = _changed(one.says, _places(one.says, "text"), put, part=True)
            new = one.quote + inside + one.quote if inside != one.says else None
        if new is not None:
            made += [source[at:one.start], new]
            at = one.end
    return "".join([*made, source[at:]])


def replaced(text: str, put: Put, *, under: str = "", how: str = "text") -> str:
    """The text with each secret typed into it as `put` gives it. `under`: the name it stands under itself. `how`: a "text", an
    "url", "json" (only what stands in quotes under a name in quotes) or "code" (JavaScript)."""
    secret = under if names_a_secret(under) else ""
    if how == "code":
        return _in_code(text, put, secret)
    behind, number = dict(_named_marks(marked(text)[0], how == "json")), itertools.count()
    plain, back = marked(text, lambda source: _in_code(source, put, secret or behind.get(next(number), "")))
    if secret or _MAY_BE_ONE.fullmatch(under) and _by_machine(MARK.sub("", plain)):  # all of it is one
        lead = len(plain) - len(plain.removeprefix("="))  # n8n's mark of an expression
        places = [(lead, len(plain), under)] if _typed(plain[lead:]) else []
    else:
        places = _places(plain, how)
    return back(_changed(plain, places, put))


def without_sign_in(text: str) -> tuple[str, bool]:
    """(the address without a name and a password typed into it, whether there was one)."""
    plain, back = marked(text)
    places = [(start, end + 1, name) for start, end, name in _signed_in(plain)]  # and the @ behind them
    return back(_changed(plain, places, lambda _one: "")), bool(places)


# --- a note, a step -----------------------------------------------------------------------------------------------------

_HOLDS = re.compile(r"(?:value|val|content|text|data|default)\Z", re.IGNORECASE)  # the setting of a row whose name stands beside it
_A_NAME = re.compile(r"=?[\w.-]{1,60}(?: [\w.-]{1,20})?")


def _tells(name: str) -> bool:
    return names_a_secret(name) or bool(_ADDRESS_IS_ONE.search(name))


def named_in(data: dict[str, Any], name: str = "") -> Iterator[tuple[str, Any, str]]:
    """(its key, its value, the name it stands under) of each in an object that stands under a `name` itself: {"key": "password",
    "value": "x"} is a row, and "x" a password."""
    row = next((one.removeprefix("=") for key, one in data.items()
                if isinstance(one, str) and not _HOLDS.search(key) and _A_NAME.fullmatch(one) and _tells(one)), name if _tells(name) else "")
    for key, one in data.items():
        yield key, one, row if row and _HOLDS.search(key) else str(key)


def _mask(one: Typed) -> str:
    """What was typed hidden: neither a {{ }} beside it nor how it signs in (Bearer )."""
    if one.code:
        return f'"{MASK}"'
    pieces = re.split("(\x00[0-9]+\x00)", one.value)  # each second one is the MARK of a {{ }}
    pieces[::2] = [piece if not re.search(r"\w", piece) or _SCHEME.fullmatch(piece.lstrip()) else MASK for piece in pieces[::2]]
    return "".join(pieces)


def hidden(value: Any, name: str = "") -> Any:
    """A node's settings for its note, each typed secret hidden: one under a secret's name, in a row of a name and a value too, as a
    header Authorization is, one chosen in a list, one inside a text."""
    if isinstance(value, dict):
        return {key: hidden(one, under) for key, one, under in named_in(value, name)}
    if isinstance(value, list):
        return [hidden(one, name) for one in value]
    if isinstance(value, str):
        return MASK if value and _ADDRESS_IS_ONE.search(name) and _typed(value) else replaced(value, _mask, under=name)
    return MASK if value not in (None, False) and names_a_secret(name) else value


# the settings of steps that hold a command or a program; any other is data or words
_HOWS = {"command": "text", "query": "text", "code": "code"}


def names_in(value: Any, name: str = "") -> list[str]:
    """Where the settings of a step hold typed secrets: the names they stand under, else the setting's."""
    if isinstance(value, dict):
        return [found for _key, one, under in named_in(value, name) for found in names_in(one, under)]
    if isinstance(value, list):
        return [found for one in value for found in names_in(one, name)]
    typed: list[Typed] = []
    if isinstance(value, str):
        replaced(value, typed.append, under=name, how=_HOWS.get(name, "json"))  # append gives None: each stays
    return [name] if typed else []
