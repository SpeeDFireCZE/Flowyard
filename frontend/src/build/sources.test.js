// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, it } from "vitest";
import { defaultName, fieldsOf, marked, namesIn, oneLine, operandOf, operandText, pathOf, pathText, readerOfStep, retyped, sideOffers } from "./sources.js";

it("blanks typed around the names of a path are no part of them", () => {
  expect(pathOf(" customer . email ")).toEqual(["customer", "email"]);
  expect(pathOf("rows [0] . first name")).toEqual(["rows", 0, "first name"]);
  for (const text of ["a. .b", "a .", ". a"]) expect(pathOf(text), text).toBeNull();
});

it("a path is written for people and read back", () => {
  for (const [path, text] of [[["url"], "url"], [["customer", "email"], "customer.email"], [["rows", 0, "id"], "rows[0].id"], [["unit price"], "unit price"], [["a.b", "c"], '["a.b"].c'],
    [["x", 'q"q', "y[1]"], 'x["q\\"q"]["y[1]"]'], [[], ""], [["číslo"], "číslo"], [["a", ""], 'a[""]'], [[" name"], '[" name"]'], [["who", "name "], 'who["name "]'], [["\u00a0x"], '["\u00a0x"]'], [["first name"], "first name"]]) {
    expect(pathText(path), text).toBe(text);
    expect(pathOf(text), text).toEqual(path);
  }
  expect(pathOf(" url ")).toEqual(["url"]);
  for (const text of ["a.", ".a", "a..b", "a[", "a[x]", 'a["b]', "a]b", "a[0]b", 'a["\\q"]', 'a["\n"]']) expect(pathOf(text), text).toBeNull();
});

it("the fields of items as they are offered: with their value, the first element of a list", () => {
  const items = [{ json: { url: "https://x", customer: { email: "ada@example.com" }, rows: [{ id: 5 }], "a.b": 1, long: "x".repeat(200) } }, { json: { more: true } }];
  const found = fieldsOf(items);
  expect(found.map((one) => one.value)).toEqual(["url", "customer", "customer.email", "rows", "rows[0].id", '["a.b"]', "long", "more"]);
  expect(found[2]).toEqual({ value: "customer.email", label: "customer.email", hint: "ada@example.com", isPadded: false });
  expect(fieldsOf([{ json: { answer: "yes\n" } }])).toEqual([{ value: "answer", label: "answer", hint: "yes↵", isPadded: true }]);
  expect(found[6].hint.length).toBeLessThan(90);
  expect(fieldsOf([])).toEqual([]);
});

it("the run and its files are offered by their names", () => {
  const found = sideOffers([{ json: {}, binary: { photo: { name: "a.png", mime: "image/png", size: 5 } } }]);
  expect(found.map((one) => one.value)).toEqual(expect.arrayContaining(["binary.photo.name", "binary.photo.mime", "binary.photo.size", "index", "workflow.name", "execution.id", "execution.environment", "execution.started_at"]));
  expect(found[0]).toEqual({ value: "binary.photo.name", label: "binary.photo.name", hint: "a.png" });
  const [odd, dotted] = ["odd key", "a.b"].map((key) => sideOffers([{ json: {}, binary: { [key]: { name: "x" } } }])[0].value);
  expect([pathOf(odd), pathOf(dotted)]).toEqual([["binary", "odd key", "name"], ["binary", "a.b", "name"]]);
});

it("a field without a name takes the one it is made from", () => {
  expect(defaultName({ from: "input", path: ["customer", "email"] })).toBe("email");
  expect(defaultName({ from: "step", step: "Get", reader: "origin", path: ["rows", 0] })).toBe("rows");
  expect(defaultName({ from: "input", path: [] })).toBe("");
  expect(defaultName({ from: "now" })).toBe("");
  expect(defaultName({ from: "item" })).toBe("");
  expect(defaultName({ from: "text", text: "a" })).toBe("");
});

it("another field beside a number, by its name or as an expression has it", () => {
  expect(operandOf("number", "5")).toEqual({ kind: "number", text: "5" });
  expect(operandOf("field", "customer.age").source).toEqual({ from: "input", path: ["customer", "age"] });
  expect(operandOf("field", "vars.rate").source).toEqual({ from: "variable", path: ["rate"] });
  expect(operandOf("field", 'origin["Get"].id').source).toEqual({ from: "step", step: "Get", reader: "origin", path: ["id"] });
  for (const text of ["", "a..b", "vars.rate | upper"]) expect(operandOf("field", text).source.path).toEqual([]);
  expect(operandText({ kind: "field", source: { from: "input", path: ["unit price", 0] } })).toBe("unit price[0]");
  expect(operandText({ kind: "field", source: { from: "variable", path: ["rate"] } })).toBe("vars.rate");
  const own = { from: "input", path: ["workflow", "id"] }; // a field of the item that is called as something else
  expect(operandText({ kind: "field", source: own })).toBe('["workflow"].id');
  expect(operandOf("field", '["workflow"].id').source).toEqual(own);
  expect(fieldsOf([{ json: { index: 1 } }], true)[0].value).toBe('["index"]');
  expect(operandText(operandOf("field", "a.")).trim()).toBe("a."); // as it is being written
  expect(operandText({ kind: "text", text: "x" })).toBe("x");
});

it("a step is read as its data say, one the value was written for as it was written", () => {
  const written = { from: "step", step: "Data", reader: "steps", path: ["id"] };
  expect(readerOfStep("Data", written, { reader: "origin" })).toBe("steps"); // the first item, as somebody wanted
  expect(readerOfStep("Data", { from: "input", path: [] }, { reader: "origin" })).toBe("origin");
  expect(readerOfStep("Merge", written, { reader: "steps" })).toBe("steps");
  expect(readerOfStep("Data", null, null)).toBe("origin"); // its data did not come: not as the step looked into before
});

it("the fields of a value the preview showed", () => {
  const said = (kind, result) => ({ kind, result, error: null });
  expect(namesIn(said("object", '{"id": 5, "who": {"name": "Ada"}}'), "object")).toEqual(["id", "who"]);
  expect(namesIn(said("list", '[{"id": 1}, {"id": 2, "more": 1}, 5]'), "list")).toEqual(["id", "more"]);
  // the fields of what a change does not take gave nothing without a word
  expect(namesIn(said("text", '{"id": 5}'), "object")).toEqual([]);
  expect(namesIn(said("list", '[{"id": 1}]'), "object")).toEqual([]);
  for (const text of ['{"id": 5…', "", "[1, 2]"]) expect(namesIn(said("list", text), "list"), text).toEqual([]);
  expect(namesIn(null, "list")).toEqual([]);
});

it("blanks at the ends and the ends of lines are seen", () => {
  expect(marked("Ada")).toEqual([{ text: "Ada" }]);
  expect(marked("  Ada B ")).toEqual([{ text: "··", blank: true }, { text: "Ada B" }, { text: "·", blank: true }]);
  expect(marked("a\nb\tc")).toEqual([{ text: "a" }, { text: "↵", blank: true }, { text: "b" }, { text: "⇥", blank: true }, { text: "c" }]);
  expect(marked("   ")).toEqual([{ text: "···", blank: true }]);
  expect(marked("\r\n")).toEqual([{ text: "↵", blank: true }]);
  expect(marked("")).toEqual([]);
  expect(marked(" ".repeat(5000))[0].text.length).toBe(5000);
});

it("going through the types of a value beside a number loses nothing that was written", () => {
  const kept = {};
  const text = operandOf("text", "abc");
  const field = retyped(kept, text, "field");
  expect(field).toEqual({ kind: "field", text: "", source: { from: "input", path: [] } });
  expect(retyped(kept, operandOf("field", "a.b"), "text")).toBe(text);
  expect(retyped(kept, text, "field").text).toBe("a.b");
});

it("another field may be one of all the items; a field of the name `items` is written so that it is told apart", () => {
  const all = { from: "other", path: ["items", 0, "first"] };
  expect(operandText({ kind: "field", source: all })).toBe("items[0].first");
  expect(operandOf("field", "items[0].last").source).toEqual({ from: "other", path: ["items", 0, "last"] });
  expect(pathText(["items", 0], true)).toBe('["items"][0]');
  expect(operandOf("field", '["items"][0]').source).toEqual({ from: "input", path: ["items", 0] });
});

it("a value on one line: its line ends and tabs as signs, a long one cut", () => {
  expect(oneLine("a\nb\r\nc\td")).toBe("a↵b↵c⇥d");
  expect(oneLine("  a ")).toBe("  a ");
  expect(oneLine("x".repeat(70), 60)).toBe(`${"x".repeat(60)}…`);
  expect(oneLine("😀".repeat(3), 2)).toBe("😀😀…");
});
