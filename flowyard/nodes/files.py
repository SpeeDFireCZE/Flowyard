# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of files and formats (spec 2026-11-29-flowyard-run-to-a-step-and-data-steps-design.md;
plan 19): Convert to file and Extract from file (Task 7); XML, HTML and Markdown (Task 8); Compression
(Task 9). Files go through the run's caps (RunContext.save_file, open_file). Designed for Flowyard."""
from __future__ import annotations

import base64
import binascii
import copy
import csv
import gzip
import io
import json
import mimetypes
import re
import xml.etree.ElementTree as ElementTree
import zipfile
import zlib
from typing import Any

from ..engine import StepFailed
from ..files import FileRef, FileTooLarge, RunFilesFull
from ..i18n_keys import N_
from .base import NodeType, StepContext
from .data import _MISSING, _names, at
from .steps import FILE_GONE, FILE_TOO_LARGE, NO_FILE, RUN_FILES_FULL, _pairs, _set_path

NO_JSON = N_("The file is no JSON: {detail}")
NO_BASE64 = N_("The field {field} holds no base64 text.")  # plan 80
BASE64_TOO_BIG = N_("A file to read as base64 is larger than {mb} MB.")
NO_CSV = N_("The file is no CSV: {detail}")
JSON_TOO_BIG = N_("A JSON file to read is larger than {mb} MB.")
MAX_ITEMS = 100_000
MAX_JSON = 10 * 2**20  # JSON is read whole: its memory is many times its size (review of plan 19, C1)
ENCODINGS = ["utf-8", "windows-1250", "iso-8859-2", "windows-1252", "utf-16"]
TOO_MANY = N_("The file gives more than 100 000 items.")
MAX_READ = 64 * 2**20  # what a step reads of a file into memory
TOO_BIG_TO_READ = N_("The file is larger than 64 MB to read.")
MIMES = {"csv": "text/csv", "json": "application/json", "json_lines": "application/x-ndjson", "text": "text/plain"}


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def save(ctx: StepContext, content: bytes, name: str, mime: str) -> dict[str, Any]:
    """A file of the run (its caps) as the item's file reference."""
    try:
        return ctx.run.save_file(io.BytesIO(content), name, mime).to_json()
    except FileTooLarge as large:
        raise StepFailed(FILE_TOO_LARGE, mb=large.limit // 2**20) from None
    except RunFilesFull:
        raise StepFailed(RUN_FILES_FULL) from None


def read(ctx: StepContext, item: dict[str, Any], name: str) -> tuple[dict[str, Any], bytes]:
    """The item's file `name` (its reference and its content, at most MAX_READ)."""
    ref = (item.get("binary") or {}).get(name)
    if not isinstance(ref, dict):
        raise StepFailed(NO_FILE, name=name)
    try:
        with ctx.run.open_file(FileRef.from_json(ref)) as opened:
            content = opened.read(MAX_READ + 1)
    except FileNotFoundError:
        raise StepFailed(FILE_GONE, name=name) from None
    if len(content) > MAX_READ:
        raise StepFailed(TOO_BIG_TO_READ)
    return ref, content


def _decoded(content: bytes, encoding: Any = "utf-8") -> str:
    encoding = encoding if encoding in ENCODINGS else "utf-8"
    return content.decode("utf-8-sig" if encoding == "utf-8" else encoding, "replace")


def _csv_rows(text: str, delimiter: str, header: bool) -> list[dict[str, str]]:
    """The rows of a CSV as items, read one at a time: past MAX_ITEMS it stops (review of plan 19, C1);
    a field may be as long as the file."""
    csv.field_size_limit(MAX_READ)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows: list[dict[str, str]] = []
    names: list[str] | None = None
    try:
        for line in reader:
            if names is None and header:
                names = line
                continue
            if not line:
                continue
            if len(rows) >= MAX_ITEMS:
                raise StepFailed(TOO_MANY)
            columns = names if names is not None else [f"column{number + 1}" for number in range(len(line))]
            row = {column: (line[number] if number < len(line) else "") for number, column in enumerate(columns)}
            for number in range(len(columns), len(line)):  # more cells than names
                row[f"column{number + 1}"] = line[number]
            rows.append(row)
    except csv.Error as error:
        raise StepFailed(NO_CSV, detail=str(error)[:200]) from None
    return rows


# -- Task 7 -------------------------------------------------------------------------------------------------
# A CSV's separators offered by name (plan 64): a tab is never shown as an invisible character
SEPARATORS = {"suggestions": [",", ";", "\t", "|"],
              "suggestion_labels": {",": N_("Comma (,)"), ";": N_("Semicolon (;)"), "\t": N_("Tab"),
                                    "|": N_("Vertical bar (|)")}}


class ToFile(NodeType):
    """Writes the items into one file: CSV (the fields of the first items as columns), JSON (a list, or
    one item a line), or text (a field of each item, a line each)."""
    type = "toFile"
    label = N_("Convert to file")
    description = N_("Writes the items into a CSV, JSON or text file.")
    group = "data"
    params = [
        {"name": "format", "label": N_("Format"), "kind": "choice",
         "choices": ["csv", "json", "json_lines", "text", "base64"],
         "choice_labels": {"csv": N_("CSV"), "json": N_("JSON list"), "json_lines": N_("JSON, an item a line"),
                           "text": N_("Text"), "base64": N_("From base64 text, a file an item")}, "default": "csv"},
        {"name": "file_name", "label": N_("File name"), "kind": "text", "default": "data.csv"},
        {"name": "delimiter", "label": N_("Separator"), "kind": "text", "default": ",", "shown_when": {"format": ["csv"]},
         **SEPARATORS},
        {"name": "field", "from_input": "field",
         "label": N_("Field"), "kind": "text", "default": "", "shown_when": {"format": ["text", "base64"]},
         "hint": N_("Text: its value, a line an item. Base64: the file's content, the item kept.")},
        {"name": "into", "label": N_("Name of the file in the item"), "kind": "text", "default": "data"},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        kind = ctx.param("format", 0)
        if kind == "base64":
            return {"main": [_from_base64(ctx, index, one) for index, one in enumerate(ctx.items)]}
        data = [one.get("json", {}) for one in ctx.items]
        if kind == "csv":
            columns: list[str] = []
            for one in data[:20]:
                columns += [key for key in one if key not in columns]
            out = io.StringIO()
            writer = csv.writer(out, delimiter=(str(ctx.param("delimiter", 0) or ",") + ",")[0], lineterminator="\n")
            writer.writerow(columns)
            writer.writerows([[_text_of(one.get(column)) for column in columns] for one in data])
            content = out.getvalue()
        elif kind == "json_lines":
            content = "".join(json.dumps(one, ensure_ascii=False) + "\n" for one in data)
        elif kind == "text":
            field = str(ctx.param("field", 0) or "").strip()
            content = "\n".join(_text_of(found) for found in (at(one, field) for one in data)
                                if found is not None and found is not _MISSING)
        else:
            content = json.dumps(data, ensure_ascii=False, indent=2)
        name = str(ctx.param("file_name", 0) or "data").strip() or "data"
        ref = save(ctx, content.encode("utf-8"), name, MIMES.get(kind, "application/json"))
        return {"main": [{"json": {"file": name, "items": len(data)},
                          "binary": {str(ctx.param("into", 0) or "data").strip() or "data": ref}}]}


def _from_base64(ctx: StepContext, index: int, item: dict[str, Any]) -> dict[str, Any]:
    """An item's field of base64 text as a file of its own, the item kept (plan 80: n8n's Move Base64 String to File)."""
    field = str(ctx.param("field", index) or "").strip()
    found = at(item.get("json", {}), field)
    try:
        if not isinstance(found, str):
            raise ValueError
        content = base64.b64decode("".join(found.split()), validate=True)
    except (ValueError, binascii.Error):
        raise StepFailed(NO_BASE64, field=field[:100]) from None
    name = str(ctx.param("file_name", index) or "data").strip() or "data"
    ref = save(ctx, content, name, mimetypes.guess_type(name)[0] or "application/octet-stream")
    into = str(ctx.param("into", index) or "data").strip() or "data"
    return {"json": copy.deepcopy(item.get("json", {})), "binary": {**copy.deepcopy(item.get("binary") or {}), into: ref}}


class FromFile(NodeType):
    """Reads a file of the item into items: CSV (the first row as names, or not), JSON (a list, or one
    object) or text (into a field)."""
    type = "fromFile"
    label = N_("Extract from file")
    description = N_("Reads the items of a CSV, JSON or text file.")
    group = "data"
    params = [
        {"name": "file", "from_input": "file",
         "label": N_("Name of the file in the item"), "kind": "text", "default": "data"},
        {"name": "format", "label": N_("Format"), "kind": "choice", "choices": ["csv", "json", "text", "base64"],
         "choice_labels": {"csv": N_("CSV"), "json": N_("JSON"), "text": N_("Text"),
                           "base64": N_("Base64 text")}, "default": "csv"},
        {"name": "header", "label": N_("The first row names the columns"), "kind": "switch", "default": True,
         "shown_when": {"format": ["csv"]}},
        {"name": "delimiter", "label": N_("Separator"), "kind": "text", "default": ",", "shown_when": {"format": ["csv"]},
         **SEPARATORS},
        {"name": "into", "label": N_("Into the field"), "kind": "text", "default": "text",
         "shown_when": {"format": ["text", "base64"]}},
        {"name": "encoding", "label": N_("Encoding"), "kind": "choice", "choices": ENCODINGS, "default": "utf-8",
         "shown_when": {"format": ["csv", "json", "text"]},
         "hint": N_("Of the file's text, e.g. windows-1250 for a CSV from a Czech Excel.")},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        name = str(ctx.param("file", index) or "data").strip() or "data"
        _ref, content = read(ctx, item, name)
        kind = ctx.param("format", index)
        if kind == "json" and len(content) > MAX_JSON:
            raise StepFailed(JSON_TOO_BIG, mb=MAX_JSON // 2**20)
        if kind == "base64":  # the file's bytes as text (plan 80: n8n's Move File to Base64 String)
            if len(content) > MAX_JSON:
                raise StepFailed(BASE64_TOO_BIG, mb=MAX_JSON // 2**20)
            data = {}
            _set_path(data, str(ctx.param("into", index) or "text").strip() or "text", base64.b64encode(content).decode())
            return {"main": [{"json": data, "binary": copy.deepcopy(item.get("binary") or {})}]}
        text = _decoded(content, ctx.param("encoding", index))
        if kind == "text":
            data = {}
            _set_path(data, str(ctx.param("into", index) or "text").strip() or "text", text)
            return {"main": [{"json": data, "binary": copy.deepcopy(item.get("binary") or {})}]}
        if kind == "json":
            try:
                found = json.loads(text)
            except ValueError as error:
                raise StepFailed(NO_JSON, detail=str(error)[:200]) from None
            rows = found if isinstance(found, list) else [found]
        else:
            rows = _csv_rows(text, (str(ctx.param("delimiter", index) or ",") + ",")[0],
                             ctx.param("header", index) not in (False, "false"))
        if len(rows) > MAX_ITEMS:
            raise StepFailed(TOO_MANY)
        return {"main": [{"json": row if isinstance(row, dict) else {"value": row}} for row in rows]}


# -- Task 8 -------------------------------------------------------------------------------------------------
XML_REFUSED = N_("XML with a DOCTYPE or entities is refused.")
NO_XML = N_("This is no XML: {detail}")
XML_TOO_BIG = N_("The XML is larger than 10 MB.")
NO_XML_NAME = N_("“{name}” is no XML name.")
XML_TOO_DEEP = N_("The XML is nested too deep.")
XML_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9._-]*(:[A-Za-z_][A-Za-z0-9._-]*)?")


def _xml_name(name: str) -> str:
    """A key as a tag or an attribute: only an XML name, never text that adds its own tags (review I3)."""
    if not XML_NAME.fullmatch(name) or name.lower().startswith("xml"):
        raise StepFailed(NO_XML_NAME, name=name[:80])
    return name
MAX_XML = 10 * 2**20


def _from_element(element: Any) -> Any:
    """An element as JSON: attributes as "@name", text as "#text" (or the value alone), children by tag
    (a list when a tag repeats)."""
    found: dict[str, Any] = {f"@{name}": value for name, value in element.attrib.items()}
    for child in element:
        value = _from_element(child)
        if child.tag in found:
            found[child.tag] = (found[child.tag] if isinstance(found[child.tag], list) else [found[child.tag]]) + [value]
        else:
            found[child.tag] = value
    text = (element.text or "").strip()
    if not found:
        return text
    if text:
        found["#text"] = text
    return found


def _to_element(tag: str, value: Any) -> Any:
    element = ElementTree.Element(_xml_name(tag))
    if isinstance(value, dict):
        for key, inner in value.items():
            if key.startswith("@"):
                element.set(_xml_name(key[1:]), _text_of(inner))
            elif key == "#text":
                element.text = _text_of(inner)
            else:
                for one in inner if isinstance(inner, list) else [inner]:
                    element.append(_to_element(key, one))
    elif value is not None:
        element.text = _text_of(value)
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
        {"name": "into", "label": N_("Into the field"), "kind": "text", "default": "data"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        data = copy.deepcopy(item.get("json", {}))
        source = at(data, str(ctx.param("field", index) or "data").strip())
        source = None if source is _MISSING else source
        if ctx.param("mode", index) == "to_xml":
            if isinstance(source, dict) and len(source) == 1 and not next(iter(source)).startswith(("@", "#")):
                tag, value = next(iter(source.items()))
            else:
                tag, value = "root", source
            try:
                result: Any = ElementTree.tostring(_to_element(tag, value), encoding="unicode")
            except RecursionError:
                raise StepFailed(XML_TOO_DEEP) from None
        else:
            text = _text_of(source)
            if len(text.encode()) > MAX_XML:
                raise StepFailed(XML_TOO_BIG)
            if "<!doctype" in text.lower() or "<!entity" in text.lower():
                raise StepFailed(XML_REFUSED)
            try:
                root = ElementTree.fromstring(text)
                result = {root.tag: _from_element(root)}
            except ElementTree.ParseError as error:
                raise StepFailed(NO_XML, detail=str(error)[:200]) from None
            except RecursionError:
                raise StepFailed(XML_TOO_DEEP) from None
        _set_path(data, str(ctx.param("into", index) or "data").strip() or "data", result)
        return {"main": [{**item, "json": data}]}


class Html(NodeType):
    """Values from HTML in a field, each by a CSS selector: the text, an attribute or the HTML of the
    first match, or of all of them as a list; into fields named."""
    type = "html"
    label = N_("HTML")
    description = N_("Reads values from HTML by CSS selectors.")
    group = "data"
    params = [
        {"name": "field", "from_input": "field", "label": N_("From the field"), "kind": "text", "default": "data"},
        {"name": "pairs", "label": N_("Field → CSS selector"), "kind": "pairs", "default": [], "required": True},
        {"name": "return", "label": N_("Give"), "kind": "choice", "choices": ["text", "attribute", "html"],
         "choice_labels": {"text": N_("The text"), "attribute": N_("An attribute"), "html": N_("The HTML")},
         "default": "text"},
        {"name": "attribute", "label": N_("Attribute"), "kind": "text", "default": "", "hint": N_("E.g. href."),
         "shown_when": {"return": ["attribute"]}},
        {"name": "all", "label": N_("All matches as a list"), "kind": "switch", "default": False},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        from bs4 import BeautifulSoup
        from soupsieve import SelectorSyntaxError

        data = copy.deepcopy(item.get("json", {}))
        source = at(data, str(ctx.param("field", index) or "data").strip())
        soup = BeautifulSoup(_text_of(None if source is _MISSING else source), "html.parser")
        give, attribute = ctx.param("return", index), str(ctx.param("attribute", index) or "").strip()
        every = ctx.param("all", index) in (True, "true")

        def value(found: Any) -> Any:
            if give == "html":
                return str(found)
            if give == "attribute":
                return found.get(attribute)
            return " ".join(found.get_text(" ").split())

        for name, selector in _pairs(ctx.param("pairs", index)):
            try:
                matches = soup.select(selector, limit=0 if every else 1)
            except SelectorSyntaxError as error:
                raise StepFailed(BAD_SELECTOR, selector=selector[:80], detail=str(error).splitlines()[0][:200]) from None
            _set_path(data, name, [value(one) for one in matches] if every else (value(matches[0]) if matches else None))
        return {"main": [{**item, "json": data}]}


BAD_SELECTOR = N_("The CSS selector “{selector}” is not valid: {detail}")


class Markdown(NodeType):
    """Markdown of a field into HTML, or HTML into Markdown. The HTML is a value: Flowyard never shows it
    as a page."""
    type = "markdown"
    label = N_("Markdown")
    description = N_("Turns Markdown into HTML and back.")
    group = "data"
    params = [
        {"name": "mode", "label": N_("Turn"), "kind": "choice", "choices": ["to_html", "to_markdown"],
         "choice_labels": {"to_html": N_("Markdown into HTML"), "to_markdown": N_("HTML into Markdown")},
         "default": "to_html"},
        {"name": "field", "from_input": "field", "label": N_("From the field"), "kind": "text", "default": "data"},
        {"name": "into", "label": N_("Into the field"), "kind": "text", "default": "data"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        data = copy.deepcopy(item.get("json", {}))
        source = at(data, str(ctx.param("field", index) or "data").strip())
        text = _text_of(None if source is _MISSING else source)
        if ctx.param("mode", index) == "to_markdown":
            from markdownify import markdownify

            result = markdownify(text, heading_style="ATX").strip()
        else:
            from markdown_it import MarkdownIt

            result = MarkdownIt("commonmark").render(text)
        _set_path(data, str(ctx.param("into", index) or "data").strip() or "data", result)
        return {"main": [{**item, "json": data}]}


# -- Task 9 -------------------------------------------------------------------------------------------------
MAX_UNPACKED = 100 * 2**20
MAX_FILES = 1000
TOO_BIG_UNPACKED = N_("The files unpacked would be larger than {mb} MB.")
TOO_MANY_FILES = N_("The archive holds more than {count} files.")
NO_ARCHIVE = N_("The file “{name}” is no {kind} archive.")
NO_FILES = N_("The item has no files to pack.")
NO_UNPACK = N_("The archive “{name}” could not be unpacked: {detail}")


def _safe_name(path: str) -> str:
    """A name inside the archive as a plain file name: no folders, so nothing climbs out."""
    name = path.replace("\\", "/").rstrip("/").split("/")[-1].strip()
    return name if name not in ("", ".", "..") else "file"


def _unique(name: str, taken: dict[str, Any]) -> str:
    if name not in taken:
        return name
    stem, dot, extension = name.rpartition(".")
    stem, extension = (stem, f".{extension}") if dot else (name, "")
    number = 2
    while f"{stem}_{number}{extension}" in taken:
        number += 1
    return f"{stem}_{number}{extension}"


def _unpacked(opened: Any, size_left: int) -> bytes:
    """What an archive's member gives, read a piece at a time, at most `size_left` bytes (a bomb stops)."""
    pieces, read = [], 0
    while True:
        piece = opened.read(2**20)
        if not piece:
            return b"".join(pieces)
        read += len(piece)
        if read > size_left:
            raise StepFailed(TOO_BIG_UNPACKED, mb=MAX_UNPACKED // 2**20)
        pieces.append(piece)


class Compression(NodeType):
    """Packs the item's files into a zip or unpacks one; gzips a file or gunzips it. Unpacked at most
    100 MB and 1 000 files, each by its plain name (nothing climbs out of the item)."""
    type = "compression"
    label = N_("Compression")
    description = N_("Packs and unpacks zip and gzip files.")
    group = "data"
    params = [
        {"name": "operation", "label": N_("Operation"), "kind": "choice", "choices": ["zip", "unzip", "gzip", "gunzip"],
         "choice_labels": {"zip": N_("Pack into a zip"), "unzip": N_("Unpack a zip"), "gzip": N_("Gzip a file"),
                           "gunzip": N_("Gunzip a file")}, "default": "zip"},
        {"name": "files", "from_input": "file", "several": True,
         "label": N_("Files of the item"), "kind": "text", "default": "",
         "hint": N_("Their names in the item, separated by commas; empty: all (pack) or data (the others).")},
        {"name": "file_name", "label": N_("Name of the zip"), "kind": "text", "default": "files.zip"},
        {"name": "into", "label": N_("Name of the file in the item"), "kind": "text", "default": "data"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        operation, binary = ctx.param("operation", index), dict(item.get("binary") or {})
        names = _names(ctx.param("files", index))
        if operation == "zip":
            chosen = names or list(binary)
            if not chosen:
                raise StepFailed(NO_FILES)
            packed = io.BytesIO()
            with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
                for name in chosen:
                    ref, content = read(ctx, item, name)
                    archive.writestr(_safe_name(ref.get("name") or name), content)
            file_name = str(ctx.param("file_name", index) or "files.zip").strip() or "files.zip"
            binary[str(ctx.param("into", index) or "data").strip() or "data"] = save(ctx, packed.getvalue(), file_name,
                                                                                      "application/zip")
            return {"main": [{**item, "binary": binary}]}
        source = names[0] if names else "data"
        ref, content = read(ctx, item, source)
        binary.pop(source, None)
        if operation == "gzip":
            name = f"{ref.get('name') or source}.gz"
            binary[_unique(name, binary)] = save(ctx, gzip.compress(content), name, "application/gzip")
            return {"main": [{**item, "binary": binary}]}
        if operation == "gunzip":
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(content)) as opened:
                    unpacked = _unpacked(opened, MAX_UNPACKED)
            except (OSError, EOFError, zlib.error):
                raise StepFailed(NO_ARCHIVE, name=source, kind="gzip") from None
            name = _safe_name(str(ref.get("name") or source).removesuffix(".gz") or "file")
            binary[_unique(name, binary)] = save(ctx, unpacked, name, "application/octet-stream")
            return {"main": [{**item, "binary": binary}]}
        try:
            archive = zipfile.ZipFile(io.BytesIO(content))
        except zipfile.BadZipFile:
            raise StepFailed(NO_ARCHIVE, name=source, kind="zip") from None
        with archive:
            members = [member for member in archive.infolist() if not member.is_dir()]
            if len(members) > MAX_FILES:
                raise StepFailed(TOO_MANY_FILES, count=MAX_FILES)
            left = MAX_UNPACKED
            for member in members:
                if member.file_size > left:
                    raise StepFailed(TOO_BIG_UNPACKED, mb=MAX_UNPACKED // 2**20)
                try:
                    with archive.open(member) as opened:
                        unpacked = _unpacked(opened, left)
                except (RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error, EOFError) as error:
                    raise StepFailed(NO_UNPACK, name=source, detail=str(error)[:200]) from None
                left -= len(unpacked)
                name = _unique(_safe_name(member.filename), binary)
                binary[name] = save(ctx, unpacked, name, "application/octet-stream")
        return {"main": [{**item, "binary": binary}]}


STEPS: tuple[type[NodeType], ...] = (ToFile, FromFile, Xml, Html, Markdown, Compression)
