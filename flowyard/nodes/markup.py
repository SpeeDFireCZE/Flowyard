# SPDX-License-Identifier: AGPL-3.0-or-later
"""XML, HTML and Markdown (spec 2026-11-29-flowyard-run-to-a-step-and-data-steps-design.md; plan 19, Task 8): texts of a
field taken apart and made. Designed for Flowyard."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ElementTree
import xml.parsers.expat as expat
from pathlib import Path
from typing import Any

from ..engine import StepFailed
from ..engine.fields import MISSING, at
from ..i18n_keys import N_
from .apart import Apart
from .base import NodeType, StepContext
from .data import data_of, with_fields
from .values import pairs, text

XML_REFUSED = N_("XML with a DOCTYPE or entities is refused.")
NO_XML = N_("This is no XML: {detail}")
XML_TOO_BIG = N_("The XML is larger than 10 MB.")
NO_XML_NAME = N_("“{name}” is no XML name.")
XML_TOO_DEEP = N_("The XML is nested too deep.")
MAX_XML = 10 * 2**20
# A name as XML 1.0 has it (letters of every script), with a prefix, or with the address of its namespace before it, as
# the parser gives one: {http://www.w3.org/2005/Atom}feed
_START = ("A-Z_a-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u02ff\u0370-\u037d\u037f-\u1fff\u200c\u200d\u2070-\u218f\u2c00-\u2fef"
          "\u3001-\ud7ff\uf900-\ufdcf\ufdf0-\ufffd\U00010000-\U000effff")
_NAME = f"[{_START}][{_START}0-9.\u00b7\u0300-\u036f\u203f\u2040-]*"
XML_NAME = re.compile(rf"(\{{[^{{}}]+\}})?({_NAME}:)?{_NAME}")
NOT_IN_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")  # what no XML can hold


def _source(ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
    """What the step reads, From the field; nothing where the item has no such field."""
    found = at(data_of(item), ctx.text("field", index, "data"))
    return None if found is MISSING else found


def _xml_name(name: str) -> str:
    """A key as a tag or an attribute: only an XML name, never text that adds its own tags (review I3)."""
    if not XML_NAME.fullmatch(name):
        raise StepFailed(NO_XML_NAME, name=name)
    return name


def _from_element(element: Any) -> Any:
    """An element as JSON: attributes as "@name", text as "#text" (or the value alone), children by tag
    (a list when a tag repeats)."""
    found: dict[str, Any] = {f"@{name}": value for name, value in element.attrib.items()}
    repeated: set[str] = set()
    for child in element:
        value = _from_element(child)
        if child.tag in repeated:
            found[child.tag].append(value)
        elif child.tag in found:
            found[child.tag] = [found[child.tag], value]
            repeated.add(child.tag)
        else:
            found[child.tag] = value
    said = [one.strip() for one in (element.text, *(child.tail for child in element)) if one and one.strip()]
    if not found:
        return " ".join(said)
    if said:
        found["#text"] = " ".join(said)
    return found


def _as_written(content: str) -> Any:
    """The element on top, its names as they are written: soap:Envelope, where the parser has {http://…}Envelope."""
    builder, parser = ElementTree.TreeBuilder(), expat.ParserCreate()
    parser.buffer_text = True
    parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = builder.start, builder.end, builder.data
    try:
        parser.Parse(content, True)
    except expat.ExpatError as error:
        raise ElementTree.ParseError(str(error)) from None
    return builder.close()


def _to_element(tag: str, value: Any) -> Any:
    element = ElementTree.Element(_xml_name(tag))
    if isinstance(value, dict):
        for key, inner in value.items():
            if key.startswith("@"):
                element.set(_xml_name(key[1:]), NOT_IN_XML.sub("", text(inner)))
            elif key == "#text":
                element.text = NOT_IN_XML.sub("", text(inner))
            else:
                element.extend(_to_element(key, one) for one in (inner if isinstance(inner, list) else [inner]))
    elif value is not None:
        element.text = NOT_IN_XML.sub("", text(value))
    return element


class Xml(NodeType):
    """XML text of a field into JSON, or JSON into XML text. A DOCTYPE or an entity is refused, so
    nothing expands (no billion laughs, no outside files)."""
    type = "xml"
    label = N_("XML")
    description = N_("Turns XML into JSON and back.")
    group = "data"
    params = [
        {"name": "mode", "label": N_("Turn"), "kind": "choice", "choices": ["to_json", "to_xml"],
         "choice_labels": {"to_json": N_("XML into JSON"), "to_xml": N_("JSON into XML")}, "default": "to_json"},
        {"name": "field", "from_input": "field", "label": N_("From the field"), "kind": "text", "default": "data"},
        {"name": "into", "label": N_("Into the field"), "kind": "text", "names_fields": True, "default": "data"},
        {"name": "names", "label": N_("Names with a namespace"), "kind": "choice", "choices": ["full", "written"],
         "choice_labels": {"full": N_("With the address of the namespace before the name"),
                           "written": N_("As they are written, e.g. soap:Envelope")}, "default": "full",
         "shown_when": {"mode": ["to_json"]}},  # plan 89, task 8
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        source = _source(ctx, index, item)
        try:
            if ctx.param("mode", index) == "to_xml":
                tag = next(iter(source)) if isinstance(source, dict) and len(source) == 1 else ""
                if not tag or tag.startswith(("@", "#")) or isinstance(source[tag], list):  # an XML has one element on top
                    tag, source = "root", {"root": source}
                result: Any = ElementTree.tostring(_to_element(tag, source[tag]), encoding="unicode")
            else:
                content = text(source)
                if len(content.encode()) > MAX_XML:
                    raise StepFailed(XML_TOO_BIG)
                if "<!doctype" in content.lower() or "<!entity" in content.lower():
                    raise StepFailed(XML_REFUSED)
                root = _as_written(content) if ctx.param("names", index) == "written" else ElementTree.fromstring(content)
                result = {root.tag: _from_element(root)}
        except ElementTree.ParseError as error:
            raise StepFailed(NO_XML, detail=str(error)) from None
        except RecursionError:
            raise StepFailed(XML_TOO_DEEP) from None
        return {"main": [with_fields(item, (ctx.text("into", index, "data"), result))]}


# HTML and Markdown are taken apart in a process of their own (page_child.py)
PAGE_CHILD = Path(__file__).with_name("page_child.py")
PAGE_SECONDS = 60
PAGE_LATE = N_("The page took longer than 60 s to read.")
PAGE_MEMORY = N_("The page takes more memory than a gigabyte.")
PAGE_FAILED = {"selector": N_("The CSS selector “{selector}” is not valid: {detail}"),
               "much": N_("What the selectors give is larger than 10 MB: choose fewer elements."),
               "deep": N_("The page is nested too deep."), "memory": PAGE_MEMORY}


def _page(ctx: StepContext, what: str, **given: Any) -> Any:
    """What page_child.py makes of a page, its process kept for the run: a loop would begin one for each batch."""
    apart = ctx.run.shared.get("pages")
    if apart is None or not apart.ended.alive:
        apart = ctx.run.shared["pages"] = Apart(PAGE_CHILD, late=PAGE_LATE, gone=PAGE_MEMORY, large=PAGE_FAILED["much"])
    answer = apart.ask({"what": what, **given}, PAGE_SECONDS, ctx.pause)
    if "failed" in answer:
        raise StepFailed(PAGE_FAILED[answer.pop("failed")], **answer)
    return answer["made"]


class Html(NodeType):
    """Values from HTML in a field, each by a CSS selector: the text, an attribute or the HTML of the
    first match, or of all of them as a list; into fields named."""
    type = "html"
    label = N_("HTML")
    description = N_("Reads values from HTML by CSS selectors.")
    group = "data"
    params = [
        {"name": "field", "from_input": "field", "label": N_("From the field"), "kind": "text", "default": "data"},
        {"name": "pairs", "label": N_("Field → CSS selector"), "kind": "pairs", "default": [], "required": True, "plain_values": True,
         "names_fields": True},
        {"name": "return", "label": N_("Give"), "kind": "choice", "choices": ["text", "attribute", "html"],
         "choice_labels": {"text": N_("The text"), "attribute": N_("An attribute"), "html": N_("The HTML")},
         "default": "text"},
        {"name": "attribute", "label": N_("Attribute"), "kind": "text", "default": "", "hint": N_("E.g. href."),
         "shown_when": {"return": ["attribute"]}},
        {"name": "all", "label": N_("All matches as a list"), "kind": "switch", "default": False},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        found = _page(ctx, "read", text=text(_source(ctx, index, item)), pairs=pairs(ctx.param("pairs", index)),
                      give=ctx.param("return", index), attribute=ctx.text("attribute", index),
                      every=ctx.param("all", index) is True)
        return {"main": [with_fields(item, *found)]}


class Markdown(NodeType):
    """Markdown of a field (tables too) into HTML, or HTML into Markdown. The HTML is a value: Flowyard never shows it as
    a page."""
    type = "markdown"
    label = N_("Markdown")
    description = N_("Turns Markdown into HTML and back.")
    group = "data"
    params = [
        {"name": "mode", "label": N_("Turn"), "kind": "choice", "choices": ["to_html", "to_markdown"],
         "choice_labels": {"to_html": N_("Markdown into HTML"), "to_markdown": N_("HTML into Markdown")},
         "default": "to_html"},
        {"name": "field", "from_input": "field", "label": N_("From the field"), "kind": "text", "default": "data"},
        {"name": "into", "label": N_("Into the field"), "kind": "text", "names_fields": True, "default": "data"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        what = "to_markdown" if ctx.param("mode", index) == "to_markdown" else "to_html"
        made = _page(ctx, what, text=text(_source(ctx, index, item)))
        return {"main": [with_fields(item, (ctx.text("into", index, "data"), made))]}


STEPS: tuple[type[NodeType], ...] = (Xml, Html, Markdown)
