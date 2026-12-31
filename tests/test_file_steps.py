# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of files and formats (spec 2026-11-29-flowyard-run-to-a-step-and-data-steps-design.md; plan
19, Tasks 7-9), through the engine's walk with files kept in memory."""
from __future__ import annotations

from flowyard.engine import walk
from flowyard.nodes import REGISTRY
from tests._engine import MemoryFiles, context, definition, edge, node


def run_steps(steps, items, files=None):
    """Start → the steps in a line; the outcome, the json of the last step's items and the files."""
    files = files or MemoryFiles()
    flow = definition([node("m", "manualTrigger", "Start"), *steps],
                      [edge(a, b) for a, b in zip(["m", *(s["id"] for s in steps)], [s["id"] for s in steps])])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=items, context=context(files=files), on_step=records.append)
    last = [r for r in records if r.node_id == steps[-1]["id"]]
    return outcome, (last[0].outputs.get("main", []) if last else []), files


def rows(*values):
    return [{"json": value} for value in values]


def test_items_to_a_csv_file_and_back():
    items = rows({"name": "Ada, Lovelace", "note": 'says "hi"\nthen goes', "n": 1}, {"name": "Bob", "n": 2, "tags": ["a"]})
    outcome, out, files = run_steps([node("f", "toFile", "To file", {"format": "csv", "file_name": "people.csv"}, 200),
                                     node("g", "fromFile", "From file", {"format": "csv"}, 400)], items)
    assert outcome.status == "success"
    assert [one["json"] for one in out] == [{"name": "Ada, Lovelace", "note": 'says "hi"\nthen goes', "n": "1", "tags": ""},
                                            {"name": "Bob", "note": "", "n": "2", "tags": '["a"]'}]
    made = list(files.files.values())[0].decode()
    assert made.splitlines()[0] == "name,note,n,tags"


def test_items_to_a_json_file_and_back_and_text():
    items = rows({"a": 1}, {"a": 2})
    _, out, _ = run_steps([node("f", "toFile", "To file", {"format": "json", "file_name": "a.json"}, 200),
                           node("g", "fromFile", "From file", {"format": "json"}, 400)], items)
    assert [one["json"] for one in out] == [{"a": 1}, {"a": 2}]
    _, out, files = run_steps([node("f", "toFile", "To file", {"format": "text", "field": "a", "file_name": "a.txt"}, 200),
                               node("g", "fromFile", "From file", {"format": "text", "into": "body"}, 400)], items)
    assert [one["json"] for one in out] == [{"body": "1\n2"}]
    assert out[0]["binary"]["data"]["name"] == "a.txt"  # the item keeps its file


def test_a_file_the_item_does_not_have_and_json_that_is_not():
    outcome, _, _ = run_steps([node("g", "fromFile", "From file", {"format": "json", "file": "nope"}, 200)], rows({}))
    assert (outcome.status, outcome.error_message) == ("error", "The item has no file “{name}”.")
    files = MemoryFiles()
    outcome, _, _ = run_steps([node("f", "toFile", "To file", {"format": "text", "field": "a"}, 200),
                               node("g", "fromFile", "From file", {"format": "json"}, 400)], rows({"a": "{not json"}), files)
    assert (outcome.status, outcome.error_message) == ("error", "The file is no JSON: {detail}")


# -- Task 8 -------------------------------------------------------------------------------------------------
def one_step(step, data):
    outcome, out, _ = run_steps([{**step, "position": [200, 0]}], rows(data))
    return outcome, [one["json"] for one in out]


def test_xml_into_json_and_back():
    text = '<order id="7"><line sku="a">2</line><line sku="b">1</line><note>Fast</note></order>'
    _, out = one_step(node("x", "xml", "XML", {"mode": "to_json", "field": "xml", "into": "order"}), {"xml": text})
    assert out[0]["order"] == {"order": {"@id": "7", "line": [{"@sku": "a", "#text": "2"}, {"@sku": "b", "#text": "1"}],
                                         "note": "Fast"}}
    _, back = one_step(node("x", "xml", "XML", {"mode": "to_xml", "field": "order", "into": "xml"}), out[0])
    assert back[0]["xml"] == text


def test_xml_names_as_they_are_written():
    text = '<f:feed xmlns:f="http://example.com/f" xmlns="http://example.com/d" a="1"><f:title f:kind="x">News</f:title><id>7</id><id>8</id>\u010d</f:feed>'
    full, written = ({"mode": "to_json", "field": "xml", "into": "xml", "names": names} for names in ("full", "written"))
    _, out = one_step(node("x", "xml", "XML", written), {"xml": text})
    assert out[0]["xml"] == {"f:feed": {"@xmlns:f": "http://example.com/f", "@xmlns": "http://example.com/d", "@a": "1", "f:title": {"@f:kind": "x", "#text": "News"},
                                        "id": ["7", "8"], "#text": "\u010d"}}
    _, back = one_step(node("x", "xml", "XML", {"mode": "to_xml", "field": "xml", "into": "xml"}), out[0])
    assert back[0]["xml"].startswith('<f:feed xmlns:f="http://example.com/f"') and "<f:title" in back[0]["xml"]
    _, out = one_step(node("x", "xml", "XML", full), {"xml": text})
    assert list(out[0]["xml"]) == ["{http://example.com/f}feed"]
    for broken in ("<a><b></a>", "", "<a>&nope;</a>", "a", "<a/><b/>"):
        outcome, _ = one_step(node("x", "xml", "XML", written), {"xml": broken})
        assert outcome.status == "error" and outcome.error_message == one_step(node("x", "xml", "XML", full), {"xml": broken})[0].error_message, broken


def test_the_json_of_a_file_whole_in_a_field():
    for text, whole in (("[1, 2]", [1, 2]), ('{"a": 1}', {"a": 1})):
        write = node("f", "toFile", "To file", {"format": "text", "field": "t", "file_name": "a.json"}, 200)
        _, out, _ = run_steps([write, node("g", "fromFile", "From file", {"format": "json_whole", "into": "all"}, 400)], rows({"t": text}))
        assert [one["json"] for one in out] == [{"all": whole}] and out[0]["binary"]["data"]["name"] == "a.json"
    outcome, _, _ = run_steps([write, node("g", "fromFile", "From file", {"format": "json_whole"}, 400)], rows({"t": "{"}))
    assert outcome.status == "error"


def test_xml_with_a_doctype_is_refused():
    bomb = '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><lolz>&lol;</lolz>'
    outcome, _ = one_step(node("x", "xml", "XML", {"mode": "to_json", "field": "xml"}), {"xml": bomb})
    assert (outcome.status, outcome.error_message) == ("error", "XML with a DOCTYPE or entities is refused.")


def test_html_values_by_css_selectors():
    page = '<ul><li class="a">One</li><li class="a">Two <b>!</b></li></ul><a href="/x">link</a>'
    pairs = [{"name": "first", "value": "li.a"}, {"name": "none", "value": "table td"}]
    _, out = one_step(node("x", "html", "HTML", {"field": "page", "pairs": pairs, "return": "text"}), {"page": page})
    assert (out[0]["first"], out[0]["none"]) == ("One", None)
    _, out = one_step(node("x", "html", "HTML", {"field": "page", "pairs": pairs, "return": "text", "all": True}), {"page": page})
    assert (out[0]["first"], out[0]["none"]) == (["One", "Two !"], [])
    _, out = one_step(node("x", "html", "HTML", {"field": "page", "pairs": [{"name": "link", "value": "a"}],
                                                 "return": "attribute", "attribute": "href"}), {"page": page})
    assert out[0]["link"] == "/x"
    _, out = one_step(node("x", "html", "HTML", {"field": "page", "pairs": [{"name": "link", "value": "a"}, {"name": "list", "value": "b"}],
                                                 "return": "attribute", "attribute": "href"}), {"page": '<a href=" /x ">link</a><b>no</b>'})
    assert (out[0]["link"], out[0]["list"]) == ("/x", None)
    _, out = one_step(node("x", "html", "HTML", {"field": "page", "pairs": [{"name": "item", "value": "li:nth-of-type(2)"}],
                                                 "return": "html"}), {"page": page})
    assert out[0]["item"] == '<li class="a">Two <b>!</b></li>'


def test_markdown_into_html_and_back():
    _, out = one_step(node("x", "markdown", "MD", {"mode": "to_html", "field": "md", "into": "html"}), {"md": "# Hi\n\n**b**"})
    assert out[0]["html"] == "<h1>Hi</h1>\n<p><strong>b</strong></p>"
    _, out = one_step(node("x", "markdown", "MD", {"mode": "to_markdown", "field": "html", "into": "md"}),
                      {"html": "<h1>Hi</h1><p><b>x</b> and <a href=\"/y\">y</a></p>"})
    assert out[0]["md"] == "# Hi\n\n**x** and [y](/y)"


# -- Task 9 -------------------------------------------------------------------------------------------------
def with_files(files, **named):
    """An item with files of these names and contents."""
    import io

    return [{"json": {}, "binary": {name: files.save(io.BytesIO(content), name, "text/plain").to_json()
                                    for name, content in named.items()}}]


def contents(files, item):
    return {name: files.files[ref["id"]] for name, ref in item.get("binary", {}).items()}


def test_zip_and_unzip_the_files_of_an_item():
    files = MemoryFiles()
    items = with_files(files, **{"a.txt": b"one", "b.txt": b"two" * 100})
    outcome, out, _ = run_steps([node("z", "compression", "Zip", {"operation": "zip", "file_name": "both.zip", "into": "zip"}, 200),
                                 node("u", "compression", "Unzip", {"operation": "unzip", "files": "zip"}, 400)], items, files)
    assert outcome.status == "success"
    found = contents(files, out[0])
    assert found["a.txt"] == b"one" and found["b.txt"] == b"two" * 100 and "zip" not in found


def test_gzip_and_gunzip_a_file():
    files = MemoryFiles()
    items = with_files(files, **{"log.txt": b"line\n" * 50})
    _, out, _ = run_steps([node("z", "compression", "Gzip", {"operation": "gzip", "files": "log.txt"}, 200),
                           node("u", "compression", "Gunzip", {"operation": "gunzip", "files": "log.txt.gz"}, 400)], items, files)
    assert contents(files, out[0]) == {"log.txt": b"line\n" * 50}


def zip_of(**named):
    import io
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in named.items():
            archive.writestr(name, content)
    return out.getvalue()


def test_a_name_that_climbs_stays_inside():
    files = MemoryFiles()
    items = with_files(files, data=zip_of(**{"../../etc/evil.txt": b"x", "/abs/b.txt": b"y", "dir/c.txt": b"z"}))
    _, out, _ = run_steps([node("u", "compression", "Unzip", {"operation": "unzip", "files": "data"}, 200)], items, files)
    assert sorted(contents(files, out[0])) == ["b.txt", "c.txt", "evil.txt"]


def test_a_zip_bomb_or_too_many_files_is_refused(monkeypatch):
    from flowyard.nodes import files as file_steps

    files = MemoryFiles()
    monkeypatch.setattr(file_steps, "MAX_UNPACKED", 1000)
    items = with_files(files, data=zip_of(big=b"0" * 5000))
    outcome, _, _ = run_steps([node("u", "compression", "Unzip", {"operation": "unzip", "files": "data"}, 200)], items, files)
    assert (outcome.status, outcome.error_message) == ("error", "The files unpacked would be larger than {mb} MB.")
    monkeypatch.setattr(file_steps, "MAX_FILES", 2)
    items = with_files(files, data=zip_of(a=b"1", b=b"2", c=b"3"))
    outcome, _, _ = run_steps([node("u", "compression", "Unzip", {"operation": "unzip", "files": "data"}, 200)], items, files)
    assert (outcome.status, outcome.error_message) == ("error", "The archive holds more than {count} files.")


# -- the review of plan 19 ---------------------------------------------------------------------------------
def from_bytes(content, params):
    files = MemoryFiles()
    items = with_files(files, data=content)
    outcome, out, _ = run_steps([node("g", "fromFile", "From file", params, 200)], items, files)
    return outcome, [one["json"] for one in out]


def test_a_csv_of_too_many_rows_stops_as_it_reads(monkeypatch):
    """C1: the rows are read one at a time and the reading stops past the cap (the memory of a big file)."""
    monkeypatch.setattr(walk, "MAX_ITEMS", 5)
    outcome, _ = from_bytes(b"n\n" + b"1\n" * 50, {"format": "csv"})
    assert (outcome.status, outcome.error_message) == ("error", walk.TOO_MUCH_DATA)


def test_a_json_file_has_its_own_cap(monkeypatch):
    from flowyard.nodes import files as file_steps

    monkeypatch.setattr(file_steps, "MAX_JSON", 10)
    outcome, _ = from_bytes(b'[{"a": 1}, {"a": 2}]', {"format": "json"})
    assert (outcome.status, outcome.error_message) == ("error", "A JSON file to read is larger than {mb} MB.")


def test_the_blanks_around_the_names_and_cells_of_a_csv_and_around_a_text_go_when_asked():
    """Plan 95: "Name " was offered as a field and then not found, "yes " met no "yes". A new step does so; one that was there reads as before."""
    sheet = "Jméno ; Stav\u00a0;Stav\nAda ;ano; \n".encode()
    assert from_bytes(sheet, {"format": "csv", "delimiter": ";", "trim": True})[1] == [{"Jméno": "Ada", "Stav_1": "ano", "Stav": ""}]
    assert from_bytes(sheet, {"format": "csv", "delimiter": ";", "trim": True, "header": False})[1][1] == {"column1": "Ada", "column2": "ano", "column3": ""}
    assert from_bytes(sheet, {"format": "csv", "delimiter": ";"})[1] == [{"Jméno ": "Ada ", " Stav\u00a0": "ano", "Stav": " "}]
    for trim, text in ((True, "exists"), (False, "exists\n")):
        assert from_bytes(b"exists\n", {"format": "text", "trim": trim})[1] == [{"text": text}]
    [trim] = [one for one in REGISTRY["fromFile"].params if one["name"] == "trim"]
    assert (trim["default"], trim["initial"]) == (False, True)


def test_a_csv_in_another_encoding_and_a_field_too_long():
    outcome, out = from_bytes("jméno\nŽofie\n".encode("cp1250"), {"format": "csv", "encoding": "windows-1250"})
    assert outcome.status == "success" and out == [{"jméno": "Žofie"}]
    outcome, _ = from_bytes(b'a\n"' + b"x" * 200_000 + b'"\n', {"format": "csv"})
    assert outcome.status == "success"


def test_json_keys_that_are_no_xml_names_are_refused():
    """I3: a key would put its own tags into the XML."""
    _, out = one_step(node("x", "xml", "XML", {"mode": "to_xml", "field": "o", "into": "xml"}),
                      {"o": {"order": {"first name": "Ada"}}})
    assert out == []
    outcome, _ = one_step(node("x", "xml", "XML", {"mode": "to_xml", "field": "o", "into": "xml"}),
                          {"o": {"order": {"a><admin>yes</admin><b": "1"}}})
    assert (outcome.status, outcome.error_message) == ("error", "“{name}” is no XML name.")


def test_xml_nested_too_deep_and_broken_archives_say_so():
    deep = "<a>" * 5000 + "</a>" * 5000
    outcome, _ = one_step(node("x", "xml", "XML", {"mode": "to_json", "field": "xml"}), {"xml": deep})
    assert (outcome.status, outcome.error_message) == ("error", "The XML is nested too deep.")
    files = MemoryFiles()
    outcome, _, _ = run_steps([node("u", "compression", "Gunzip", {"operation": "gunzip", "files": "data"}, 200)],
                              with_files(files, data=b"\x1f\x8b\x08\x00not really gzip"), files)
    assert (outcome.status, outcome.error_message) == ("error", "The file “{name}” is no {kind} archive.")


def test_a_file_that_is_gone_is_a_step_error():
    files = MemoryFiles()
    items = with_files(files, data=b"a\n1\n")
    files.files.clear()

    def gone(ref):
        raise FileNotFoundError(ref.id)

    files.open = gone
    outcome, _, _ = run_steps([node("g", "fromFile", "From file", {"format": "csv"}, 200)], items, files)
    assert (outcome.status, outcome.error_message) == ("error", "The file “{name}” of the item is gone.")


def test_a_file_as_base64_text_and_back_to_a_file_per_item():  # plan 80 (the owner's PFX for Azure)
    import base64
    import io

    files = MemoryFiles()
    secret_bytes = bytes(range(256))
    ref = files.save(io.BytesIO(secret_bytes), "cert.pfx", "application/x-pkcs12")
    items = [{"json": {"domain": "a.example.com"}, "binary": {"file": ref.to_json()}}]
    outcome, out, files = run_steps([node("g", "fromFile", "As text", {"file": "file", "format": "base64",
                                                                       "into": "certbinary"}, 200)], items, files)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert out[0]["json"] == {"certbinary": base64.b64encode(secret_bytes).decode()}
    assert "file" in out[0]["binary"]  # the item's files stay, as with text
    back = [{"json": {"name": "a", "data": base64.b64encode(b"one").decode()}},
            {"json": {"name": "b", "data": base64.b64encode(b"two").decode()}}]
    outcome, out, files = run_steps([node("f", "toFile", "To file", {"format": "base64", "field": "data",
                                                                    "file_name": "{{ json.name }}.bin",
                                                                    "into": "made"}, 200)], back)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert [one["json"]["name"] for one in out] == ["a", "b"]  # each item kept, with a file of its own
    assert [one["binary"]["made"]["name"] for one in out] == ["a.bin", "b.bin"]
    assert sorted(files.files.values()) == [b"one", b"two"]


def test_a_field_that_is_no_base64_fails_in_words():  # plan 80, Review Focus 3
    from flowyard.nodes import files as file_steps

    outcome, _out, _files = run_steps([node("f", "toFile", "To file", {"format": "base64", "field": "data"}, 200)],
                                      rows({"data": "not base64!"}))
    assert (outcome.status, outcome.error_message) == ("error", file_steps.NO_BASE64)
