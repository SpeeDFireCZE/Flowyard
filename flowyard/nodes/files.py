# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of files (spec 2026-11-29-flowyard-run-to-a-step-and-data-steps-design.md; plan 19): Convert to file,
Extract from file and Compression. A file is written to the disk as it is made, within the run's caps
(StepContext.save). Designed for Flowyard."""
from __future__ import annotations

import base64
import binascii
import csv
import gzip
import io
import itertools
import json
import mimetypes
import time
import zipfile
import zlib
from collections.abc import Iterator
from typing import Any

from ..engine import StepFailed
from ..engine.alike import trimmed
from ..engine.fields import MISSING, at
from ..files import FileRef, clean_name, free_name
from ..i18n_keys import N_
from ..streams import Pieces
from .base import NodeType, StepContext
from .data import data_of
from .values import Columns, names, put, text

NO_JSON = N_("The file is no JSON: {detail}")
NO_BASE64 = N_("The field {field} holds no base64 text.")  # plan 80
BASE64_TOO_BIG = N_("A file to read as base64 is larger than {mb} MB.")
NO_CSV = N_("The file is no CSV: {detail}")
NO_SEPARATOR = N_("A separator is one character, no quote and no end of a line.")
JSON_TOO_BIG = N_("A JSON file to read is larger than {mb} MB.")
MAX_JSON = 10 * 2**20  # JSON is read whole: its memory is many times its size (review of plan 19, C1)
ENCODINGS = ["utf-8", "windows-1250", "iso-8859-2", "windows-1252", "utf-16"]
MAX_READ = 64 * 2**20  # what a step reads of a file into memory
TOO_BIG_TO_READ = N_("The file is larger than 64 MB to read.")
ENDINGS = {"csv": "csv", "json": "json", "json_lines": "jsonl", "text": "txt"}
MIMES = {"csv": "text/csv", "json": "application/json", "json_lines": "application/x-ndjson", "text": "text/plain"}


def read(ctx: StepContext, item: dict[str, Any], name: str) -> tuple[FileRef, bytes]:
    """The item's file `name` (its reference and its content, at most MAX_READ)."""
    ref, opened = ctx.open(item, name)
    with opened:
        content = opened.read(MAX_READ + 1)
    if len(content) > MAX_READ:
        raise StepFailed(TOO_BIG_TO_READ)
    return ref, content


def _decoded(content: bytes, encoding: Any = "utf-8") -> str:
    encoding = encoding if encoding in ENCODINGS else "utf-8"
    return content.decode("utf-8-sig" if encoding == "utf-8" else encoding, "replace")


def _separator(ctx: StepContext, index: int = 0) -> str:
    found = text(ctx.param("delimiter", index))[:1] or ","
    if found in '"\r\n':
        raise StepFailed(NO_SEPARATOR)
    return found


def _row(columns: Columns, cells: list[str]) -> dict[str, str]:
    """A row of a CSV: cells past its header get names of their own, a column without a cell is empty."""
    names = columns.at_least(len(cells))
    return {**dict.fromkeys(names[:columns.given], ""), **dict(zip(names, cells, strict=False))}


def _csv_rows(content: str, separator: str, header: bool, trim: bool) -> Iterator[dict[str, str]]:
    """The rows of a CSV one at a time, as the walk counts them: a file of 170 KB with 20 000 columns and as many short
    rows filled the memory (audit of 24. 12. 2026). A field may be as long as the file. `trim`: its names and cells
    without the blanks around them."""
    csv.field_size_limit(MAX_READ)
    lines: Iterator[list[str]] = csv.reader(io.StringIO(content), delimiter=separator)
    if trim:
        lines = ([cell.strip() for cell in line] for line in lines)
    try:
        columns = Columns(next(lines, []) if header else [])
        for line in lines:
            if line:
                yield _row(columns, line)
    except csv.Error as error:
        raise StepFailed(NO_CSV, detail=str(error)) from None


def _json(content: str) -> Any:
    try:
        return json.loads(content)
    except (ValueError, RecursionError) as error:
        raise StepFailed(NO_JSON, detail=str(error)) from None


def _json_rows(content: str, by_line: bool) -> Iterator[Any]:
    """A list's elements or one object; `by_line`: a value on each line, as Convert to file writes them."""
    line = 0
    try:
        for line, one in enumerate(content.split("\n") if by_line else [content], start=1):
            if by_line and not one.strip():
                continue
            found = json.loads(one)
            yield from found if isinstance(found, list) and not by_line else [found]
    except (ValueError, RecursionError) as error:
        raise StepFailed(NO_JSON, detail=f"{line}: {error}" if by_line else str(error)) from None


# A CSV's separators offered by name (plan 64): a tab is never shown as an invisible character
SEPARATORS = {"suggestions": [",", ";", "\t", "|"],
              "suggestion_labels": {",": N_("Comma (,)"), ";": N_("Semicolon (;)"), "\t": N_("Tab"),
                                    "|": N_("Vertical bar (|)")}}


def _csv_lines(data: list[dict[str, Any]], separator: str) -> Iterator[str]:
    columns = list(dict.fromkeys(name for one in data for name in one))
    out = io.StringIO()
    writer = csv.writer(out, delimiter=separator, lineterminator="\n")
    for cells in itertools.chain([columns], ([text(one.get(column)) for column in columns] for one in data)):
        writer.writerow(cells)
        yield out.getvalue()
        out.seek(0)
        out.truncate()


def _written(kind: str, data: list[dict[str, Any]], field: str, separator: str) -> Iterator[str]:
    if kind == "csv":
        return _csv_lines(data, separator)
    if kind == "json_lines":
        return (json.dumps(one, ensure_ascii=False) + "\n" for one in data)
    if kind == "text":
        found = (at(one, field) for one in data)
        return (("" if number == 0 else "\n") + text(one)
                for number, one in enumerate(one for one in found if one is not None and one is not MISSING))
    return json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(data)


class ToFile(NodeType):
    """Writes the items into one file: CSV (a column for each field any of them has), JSON (a list, or one item a line),
    or text (a field of each item, a line each); or each item's base64 text into a file of its own."""
    type = "toFile"
    label = N_("Convert to file")
    description = N_("Writes the items into a CSV, JSON or text file.")
    group = "data"
    params = [
        {"name": "format", "label": N_("Format"), "kind": "choice",
         "choices": ["csv", "json", "json_lines", "text", "base64"],
         "choice_labels": {"csv": N_("CSV"), "json": N_("JSON list"), "json_lines": N_("JSON, an item a line"),
                           "text": N_("Text"), "base64": N_("From base64 text, a file an item")}, "default": "csv"},
        {"name": "file_name", "label": N_("File name"), "kind": "text", "default": "",
         "hint": N_("Empty: data, with the ending of its format.")},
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
        name = ctx.text("file_name", 0, f"data.{ENDINGS[kind]}")
        made = _written(kind, ctx.items_data, ctx.text("field"), _separator(ctx) if kind == "csv" else "")
        ref = ctx.save(Pieces(one.encode("utf-8") for one in made), name, MIMES[kind])
        return {"main": [{"json": {"file": name, "items": len(ctx.items)}, "binary": {ctx.text("into", 0, "data"): ref}}]}


def _from_base64(ctx: StepContext, index: int, item: dict[str, Any]) -> dict[str, Any]:
    """An item's field of base64 text as a file of its own, the item kept (plan 80: n8n's Move Base64 String to File)."""
    field = ctx.text("field", index)
    found = at(data_of(item), field)
    try:
        if not isinstance(found, str):
            raise ValueError
        content = base64.b64decode("".join(found.split()), validate=True)
    except (ValueError, binascii.Error):
        raise StepFailed(NO_BASE64, field=field) from None
    name = ctx.text("file_name", index, "data")
    ref = ctx.save(io.BytesIO(content), name, mimetypes.guess_type(name)[0] or "application/octet-stream")
    return {"json": data_of(item), "binary": {**(item.get("binary") or {}), ctx.text("into", index, "data"): ref}}


def _in_a_field(ctx: StepContext, index: int, item: dict[str, Any], whole: Any) -> dict[str, list[Any]]:
    """The item made of a file read whole, in the field the step names; its files stay."""
    data: dict[str, Any] = {}
    put(data, ctx.text("into", index, "text"), whole)
    return {"main": [{"json": data, "binary": item.get("binary") or {}}]}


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
        {"name": "format", "label": N_("Format"), "kind": "choice", "choices": ["csv", "json", "json_lines", "json_whole", "text", "base64"],
         "choice_labels": {"csv": N_("CSV"), "json": N_("JSON"), "json_lines": N_("JSON, an item a line"),
                           "json_whole": N_("JSON, whole in a field"), "text": N_("Text"), "base64": N_("Base64 text")}, "default": "csv"},
        {"name": "header", "label": N_("The first row names the columns"), "kind": "switch", "default": True,
         "shown_when": {"format": ["csv"]}},
        {"name": "delimiter", "label": N_("Separator"), "kind": "text", "default": ",", "shown_when": {"format": ["csv"]},
         **SEPARATORS},
        {"name": "into", "label": N_("Into the field"), "kind": "text", "names_fields": True, "default": "text",
         "shown_when": {"format": ["json_whole", "text", "base64"]}},
        {"name": "encoding", "label": N_("Encoding"), "kind": "choice", "choices": ENCODINGS, "default": "utf-8",
         "shown_when": {"format": ["csv", "json", "json_lines", "json_whole", "text"]},
         "hint": N_("Of the file's text, e.g. windows-1250 for a CSV from a Czech Excel.")},
        # a step that was there before reads as it did: a workflow may name the column "Name " (plan 95)
        {"name": "trim", "label": N_("Trim spaces around"), "kind": "switch", "default": False, "initial": True, "shown_when": {"format": ["csv", "text"]},
         "hint": N_("Removes them from column names and cells, or from a whole text. Off: the file is read as it is.")},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        _ref, content = read(ctx, item, ctx.text("file", index, "data"))
        kind = ctx.param("format", index)
        if len(content) > MAX_JSON and kind in ("json", "json_lines", "json_whole", "base64"):
            raise StepFailed(BASE64_TOO_BIG if kind == "base64" else JSON_TOO_BIG, mb=MAX_JSON // 2**20)
        if kind == "base64":  # of the file's bytes (plan 80: n8n's Move File to Base64 String)
            return _in_a_field(ctx, index, item, base64.b64encode(content).decode())
        written, trim = _decoded(content, ctx.param("encoding", index)), ctx.param("trim", index) is True
        if kind == "text":
            return _in_a_field(ctx, index, item, trimmed(written) if trim else written)
        if kind == "json_whole":
            return _in_a_field(ctx, index, item, _json(written))
        if kind == "csv":
            rows = _csv_rows(written, _separator(ctx, index), ctx.param("header", index) is not False, trim)
        else:
            rows = _json_rows(written, kind == "json_lines")
        return {"main": ({"json": row if isinstance(row, dict) else {"value": row}} for row in rows)}


MAX_UNPACKED = 100 * 2**20
MAX_FILES = 1000
MOST_ENTRIES = 100_000  # of an archive's list, read whole before anybody can ask how many files it names
TOO_BIG_UNPACKED = N_("The files unpacked would be larger than {mb} MB.")
TOO_MANY_FILES = N_("The archive holds more than {count} files.")
NO_ARCHIVE = N_("The file “{name}” is no {kind} archive.")
NO_FILES = N_("The item has no files to pack.")
NO_UNPACK = N_("The archive “{name}” could not be unpacked: {detail}")
# what Python's zipfile raises for an archive that is broken, locked, or of a kind it does not know
BROKEN = (RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError)


class _Unpacked:
    """What comes out of an archive as a file to read, all of its files together at most MAX_UNPACKED (a bomb stops)."""

    def __init__(self) -> None:
        self.left, self.opened = MAX_UNPACKED, None

    def of(self, opened: Any) -> _Unpacked:
        self.opened = opened
        return self

    def read(self, size: int) -> bytes:
        piece = self.opened.read(size)
        self.left -= len(piece)
        if self.left < 0:
            raise StepFailed(TOO_BIG_UNPACKED, mb=MAX_UNPACKED // 2**20)
        return piece


class _Out(io.RawIOBase):
    """Where ZipFile writes: what it wrote since the last look."""

    def __init__(self) -> None:
        self.made = bytearray()

    def write(self, data: Any) -> int:
        self.made += data
        return len(data)

    def taken(self) -> bytes:
        made, self.made = bytes(self.made), bytearray()
        return made


def _zipped(ctx: StepContext, item: dict[str, Any], chosen: list[str]) -> Iterator[bytes]:
    """The item's files as a zip, packed as it is read, each opened as its turn comes. Each has a name of its own there:
    of two photos of one name only the second came out (audit of 24. 12. 2026)."""
    out, taken = _Out(), set()
    with zipfile.ZipFile(out, "w") as archive:
        for file in chosen:
            ref, opened = ctx.open(item, file)
            taken.add(name := free_name(clean_name(ref.name), taken))
            info = zipfile.ZipInfo(name, time.localtime()[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            with opened, archive.open(info, "w", force_zip64=ref.size > 2**31 - 2**20) as member:
                while piece := opened.read(2**20):
                    member.write(piece)
                    yield out.taken()
    yield out.taken()


def _unzipped(ctx: StepContext, source: str, content: bytes, files: dict[str, Any]) -> None:
    """The files of a zip put to `files`, each by its plain name."""
    if content.count(b"PK\x01\x02") > MOST_ENTRIES:
        raise StepFailed(TOO_MANY_FILES, count=MAX_FILES)
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = [member for member in archive.infolist() if not member.is_dir()]
            if len(members) > MAX_FILES:
                raise StepFailed(TOO_MANY_FILES, count=MAX_FILES)
            unpacked = _Unpacked()
            for member in members:
                if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):  # the others unpack without a bound
                    raise NotImplementedError(f"{member.filename}: compression method {member.compress_type}")
                name = free_name(clean_name(member.filename), files)  # its own too: an upload of two went over one another
                with archive.open(member) as opened:
                    files[name] = ctx.save(unpacked.of(opened), name, "application/octet-stream")
    except zipfile.BadZipFile as error:
        raise StepFailed(NO_UNPACK if content.startswith(b"PK") else NO_ARCHIVE, name=source, kind="zip",
                         detail=str(error)) from None
    except BROKEN as error:
        raise StepFailed(NO_UNPACK, name=source, detail=str(error)) from None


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
        {"name": "file_name", "label": N_("Name of the zip"), "kind": "text", "default": "files.zip",
         "shown_when": {"operation": ["zip"]}},
        {"name": "into", "label": N_("Name of the file in the item"), "kind": "text", "default": "data",
         "shown_when": {"operation": ["zip"]}},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        operation, binary = ctx.param("operation", index), dict(item.get("binary") or {})
        chosen = names(ctx.param("files", index))
        if operation == "zip":
            if not (chosen := chosen or list(binary)):
                raise StepFailed(NO_FILES)
            binary[ctx.text("into", index, "data")] = ctx.save(
                Pieces(_zipped(ctx, item, chosen)), ctx.text("file_name", index, "files.zip"), "application/zip")
            return {"main": [{**item, "binary": binary}]}
        source = chosen[0] if chosen else "data"
        ref, content = read(ctx, item, source)
        binary.pop(source, None)
        if operation == "unzip":
            _unzipped(ctx, source, content, binary)
        elif operation == "gzip":
            name = f"{ref.name or source}.gz"
            binary[free_name(name, binary)] = ctx.save(io.BytesIO(gzip.compress(content)), name, "application/gzip")
        else:
            name = clean_name((ref.name or source).removesuffix(".gz"))
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(content)) as opened:
                    binary[free_name(name, binary)] = ctx.save(_Unpacked().of(opened), name, "application/octet-stream")
            except (OSError, EOFError, zlib.error):
                raise StepFailed(NO_ARCHIVE, name=source, kind="gzip") from None
        return {"main": [{**item, "binary": binary}]}


STEPS: tuple[type[NodeType], ...] = (ToFile, FromFile, Compression)
