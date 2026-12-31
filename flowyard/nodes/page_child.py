# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the steps HTML and Markdown do with a page, in a process of its own (nodes/apart.py), run as a script that imports
nothing of Flowyard: a stranger writes the page, and these libraries take many times its memory and time by the square
of it (120 KB of nested HTML: a minute and a gigabyte; audit of 24. 12. 2026).

Each line of stdin is a message in JSON, each of stdout its answer, {"made": <the value>} or {"failed": <a kind>, and what
fills its sentence}:

- {"what": "read", "text", "pairs": [[a field, a CSS selector], ...], "give": "text" | "attribute" | "html", "attribute",
  "every"} -> [[the field, its value or the list of them], ...]
- {"what": "to_markdown", "text"} and {"what": "to_html", "text"} -> the text"""
import json
import sys

MOST = 10 * 2**20  # characters that the values of one page may hold together
# the tags that begin on a line of their own, so what stands on both sides of them is not one word
BREAKS = frozenset("""address article aside blockquote body br caption center dd details dialog div dl dt fieldset
    figcaption figure footer form h1 h2 h3 h4 h5 h6 head header hr li legend main menu nav ol optgroup option p pre
    section select summary table tbody td tfoot th thead title tr ul""".split())


class Refused(Exception):
    def __init__(self, kind, **values):
        super().__init__(kind)
        self.answer = {"failed": kind, **values}


def _text(found):
    """The text of an element as a page shows it: a space only where a tag begins a line, so 10<span>,50</span> is one
    number and two cells of a table are two."""
    from bs4 import Tag

    wanted = found.interesting_string_types  # a script's own text only when the script itself was chosen
    wanted = wanted if isinstance(wanted, (tuple, set, frozenset)) else (wanted,)
    lines, pieces, last, broken = {}, [], None, False

    def line(tag):
        """The element that began the line the tag is on."""
        way = []
        while id(tag) not in lines and tag is not found and tag.name not in BREAKS:
            way.append(id(tag))
            tag = tag.parent
        first = lines.get(id(tag), id(tag))
        lines.update(dict.fromkeys(way, first))
        return first

    for one in found.descendants:
        if isinstance(one, Tag):
            broken = broken or one.name in BREAKS
        elif type(one) in wanted:
            here = line(one.parent)
            pieces += [" ", one] if broken or here != last else [one]
            last, broken = here, False
    return " ".join("".join(pieces).split())


def read(text, pairs, give, attribute, every):
    from bs4 import BeautifulSoup
    from soupsieve import SelectorSyntaxError

    page, left = BeautifulSoup(text, "html.parser"), MOST

    def value(found):
        nonlocal left
        made = str(found) if give == "html" else found.get(attribute) if give == "attribute" else _text(found)
        if give == "attribute" and isinstance(made, str):  # a list of names for class
            made = made.strip()
        left -= len(made or "")
        if left < 0:
            raise Refused("much")
        return made

    made = []
    for field, selector in pairs:
        try:
            matches = page.select(selector, limit=0 if every else 1)
        except SelectorSyntaxError as error:
            raise Refused("selector", selector=selector, detail=str(error).splitlines()[0]) from None
        made.append([field, [value(one) for one in matches] if every else value(matches[0]) if matches else None])
    return made


def to_markdown(text):
    from markdownify import MarkdownConverter

    class Converter(MarkdownConverter):
        def convert_li(self, el, text, parent_tags):
            """An item of a numbered list by the number after the one before it: the library counts from the list's start
            for each of them."""
            if el.parent is None or el.parent.name != "ol":
                return super().convert_li(el, text, parent_tags)
            start = str(el.parent.get("start") or "")
            before = self.numbers.get(id(el.parent), int(start) - 1 if start.isascii() and start.isdigit() else 0)
            self.numbers[id(el.parent)] = before + 1
            return super().convert_li(_Item(before + 1), text, parent_tags)

    converter = Converter(heading_style="ATX")
    converter.numbers = {}
    return converter.convert(text).strip()


class _Item:
    """The first item of a list that starts with its number."""

    name = "ol"

    def __init__(self, number):
        self.parent, self.number = self, number

    def get(self, _name):
        return str(self.number)

    def find_previous_siblings(self, _name):
        return []


def to_html(text):
    from markdown_it import MarkdownIt

    return MarkdownIt("commonmark").enable(["table", "strikethrough"]).render(text).rstrip()


def main():
    for line in sys.stdin:
        given = json.loads(line)
        try:
            answer = {"made": {"read": read, "to_markdown": to_markdown, "to_html": to_html}[given.pop("what")](**given)}
        except Refused as refused:
            answer = refused.answer
        except RecursionError:
            answer = {"failed": "deep"}
        except MemoryError:
            answer = {"failed": "memory"}
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
