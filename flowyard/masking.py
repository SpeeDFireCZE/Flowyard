# SPDX-License-Identifier: AGPL-3.0-or-later
"""A secret hidden in a text, in whatever form it stands there. Whoever repeats a call writes it their own way: escaped in
JSON (also a JSON text in another), encoded in an address (also an address in another), written into a page, as a
program's own language quotes it. One replaced only in the forms Flowyard sends it in stood readable in a server's error
page.

So the text is read as each of them reads it, one layer of escapes under another, and the secret is looked for in every
layer; what is found there is hidden where it stands in the text. It takes time with the length of the text and nothing
else: one pattern of all the forms of a secret took the square of a run of backslashes, and the whole server waited."""
from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable, Iterator

MASK = "••••"
LAYERS = 10  # of escapes at most: an address in an address in JSON in JSON in a page are five
SHORTEST = 3  # letters of what a secret itself reads as; a shorter one would be found anywhere
MOST = 100_000  # places: a text that holds more is made of the secret
_AS_THEY_ARE = re.compile(r"[A-Za-z0-9]+")  # what everybody writes as it is

_KNOWN = {r"\\": "\\", r"\"": '"', r"\'": "'", r"\/": "/", r"\n": "\n", r"\r": "\r", r"\t": "\t", r"\b": "\b", r"\f": "\f",
          r"\v": "\v", "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&apos;": "'"}
_HEX, _MORE = "[0-9A-Fa-f]", "[89ABab][0-9A-Fa-f]"


def _encoded(sign: str) -> str:
    """A character of UTF-8, each of its bytes after `sign`; any other byte by itself."""
    return rf"{sign}[CDcd]{_HEX}{sign}{_MORE}|{sign}[Ee]{_HEX}(?:{sign}{_MORE}){{2}}|{sign}[Ff][0-4](?:{sign}{_MORE}){{3}}|{sign}{_HEX}{{2}}"


# Each stands for one character. None looks further than its own few letters
_ESCAPE = re.compile("|".join((
    r"\\[\\\"'/nrtbfv]", _encoded("%"), _encoded(r"\\x"),
    rf"\\u[Dd][89ABab]{_HEX}{{2}}\\u[Dd][C-Fc-f]{_HEX}{{2}}", rf"\\u{_HEX}{{4}}", rf"\\U{_HEX}{{8}}",
    rf"&(?:amp|lt|gt|quot|apos|#[0-9]{{1,12}}|#[Xx]{_HEX}{{1,12}});")))


def _read(escape: re.Match[str]) -> str:
    """The character an escape stands for; � for one that stands for none."""
    said = escape[0]
    if (known := _KNOWN.get(said)) is not None:
        return known
    try:
        if said[0] == "&":
            return chr(int(said[3:-1], 16) if said[2] in "Xx" else int(said[2:-1]))
        if said[1] in "uU":  # two halves are one character
            return bytes.fromhex(said.replace("\\u", "")).decode("utf-16-be") if len(said) == 12 else chr(int(said[2:], 16))
        raw = bytes.fromhex(said.replace("%", "").replace("\\x", ""))
        return raw.decode("utf-8", "surrogatepass") if len(raw) > 1 else chr(raw[0])
    except (ValueError, OverflowError):
        return "�"


def _layers(text: str) -> list[str]:
    """The text, and what is read in it, one under another."""
    found = [text]
    while len(found) <= LAYERS:
        read, escapes = _ESCAPE.subn(_read, found[-1])
        if not escapes:
            break
        found.append(read)
    return found


class _Secret:
    def __init__(self, text: str) -> None:
        self.text = text
        self.part = max(_AS_THEY_ARE.findall(text), key=len, default="")  # in any of its forms: looked for first
        self.spaced = " " in text or "+" in text  # a form writes one as the other, and reads the other as one

    @functools.cached_property
    def layers(self) -> list[str]:
        """What it reads as itself, where it holds what looks like escapes: a layer of a text may hold that."""
        return [one.replace("+", " ") if self.spaced else one for one in _layers(self.text) if len(one) >= SHORTEST or one is self.text]

    def places(self, text: str, depth: int) -> Iterator[tuple[int, int]]:
        """Where the layer `depth` of a text holds it."""
        for one in self.layers[:depth + 1]:
            at = text.find(one)
            while at >= 0:
                yield at, at + len(one)
                at = text.find(one, at + len(one))


def _above(text: str, places: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The places of a layer in `text`, the one above it."""
    edges = [edge for place in places for edge in place]
    found, shorter = [], 0  # by how many letters what is read is, up to here
    for escape in _ESCAPE.finditer(text):
        while len(found) < len(edges) and edges[len(found)] <= escape.start() - shorter:
            found.append(edges[len(found)] + shorter)
        if len(found) == len(edges):
            break
        shorter += len(escape[0]) - 1
    found += [edge + shorter for edge in edges[len(found):]]
    return list(zip(found[::2], found[1::2], strict=True))


def _joined(places: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """In order, and those that overlap as one."""
    found: list[tuple[int, int]] = []
    for start, end in sorted(places):
        if found and start < found[-1][1]:
            found[-1] = found[-1][0], max(end, found[-1][1])
        else:
            found.append((start, end))
    return found


def _places(text: str, secrets: list[_Secret]) -> list[tuple[int, int]]:
    """Where the text holds one of the secrets, in any of their forms."""
    layers, places = _layers(text), []
    for depth in range(len(layers) - 1, -1, -1):
        layer = layers[depth]
        if places:
            places = _above(layer, places)
        spaced = layer.replace("+", " ") if any(one.spaced for one in secrets) else layer
        places = _joined([*places, *(place for one in secrets for place in one.places(spaced if one.spaced else layer, depth))])
    return places


def hider(secrets: Iterable[str], mark: str = MASK) -> Callable[[str], str]:
    """What puts `mark` in place of every secret in a text; the longest first: "abc" never leaves "def" of "abcdef"."""
    sought = [_Secret(one) for one in sorted(secrets, key=len, reverse=True) if one]

    def hide(text: str) -> str:
        here = [one for one in sought if one.part in text]
        if not here:
            return text
        if not any(sign in text for sign in "\\%&") and not any(one.spaced for one in here):
            for one in here:
                text = text.replace(one.text, mark)
            return text
        places = _places(text, here)
        if len(places) > MOST:
            return mark
        between = zip([0, *(end for _start, end in places)], [*(start for start, _end in places), len(text)], strict=True)
        return mark.join(text[start:end] for start, end in between)

    return hide


def hide(text: str, secrets: Iterable[str]) -> str:
    return hider(secrets)(text)
