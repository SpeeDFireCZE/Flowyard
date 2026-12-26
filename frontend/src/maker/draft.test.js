// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { parseExact } from "../exact.js";
import * as draft from "./draft.js";

function skeleton() {
  return { format: 1, id: "my.step", version: "1.0.0", name: "My step", icon: "custom", allowed: { http: [] },
    fields: [], operations: [{ name: "run", label: "Run", fields: [], blocks: [] }], scripts: {} };
}

describe("the maker's draft (plan 60)", () => {
  test("a new field gets a free name and its kind's default", () => {
    const data = skeleton();
    draft.addField(data, "text");
    draft.addField(data, "choice");
    expect(data.fields.map((field) => field.name)).toEqual(["field_1", "field_2"]);
    expect(data.fields[1]).toMatchObject({ kind: "choice", choices: ["one"] });
    expect(data.operations[0].fields).toEqual(["field_1", "field_2"]);  // the one operation shows them
  });

  test("removing a field takes it out of every operation", () => {
    const data = skeleton();
    draft.addField(data, "text");
    draft.addField(data, "text");
    data.operations.push({ name: "two", label: "Two", fields: ["field_1"], blocks: [] });
    draft.removeField(data, 0);
    expect(data.fields.map((field) => field.name)).toEqual(["field_2"]);
    expect(data.operations.map((one) => one.fields)).toEqual([["field_2"], []]);
  });

  test("a renamed field is renamed where it is shown; a taken name is refused", () => {
    const data = skeleton();
    draft.addField(data, "text");
    draft.addField(data, "text");
    expect(draft.renameField(data, 1, "zone")).toBe(true);
    expect(data.operations[0].fields).toEqual(["field_1", "zone"]);
    expect([draft.renameField(data, 0, "zone"), data.fields[0].name]).toEqual([false, "field_1"]);
  });

  test("of two fields of one name, as a pasted file may have, each is its own", () => {
    const twins = () => {
      const data = skeleton();
      data.fields = [{ name: "id", label: "One", kind: "text" }, { name: "id", label: "Two", kind: "text" }];
      data.operations[0].fields = ["id"];
      return data;
    };
    const data = twins();
    draft.removeField(data, 1); // both went
    expect([data.fields.map((field) => field.label), data.operations[0].fields]).toEqual([["One"], ["id"]]);
    const other = twins();
    draft.renameField(other, 1, "zone"); // the first one was renamed
    expect([other.fields.map((field) => field.name), other.operations[0].fields]).toEqual([["id", "zone"], ["id", "zone"]]);
  });

  test("moving up and down keeps the others in order", () => {
    const list = ["a", "b", "c"];
    draft.moveItem(list, 2, -1);
    expect(list).toEqual(["a", "c", "b"]);
    draft.moveItem(list, 0, -1);  // the first stays first
    expect(list).toEqual(["a", "c", "b"]);
    draft.moveItem(list, 0, 1);
    expect(list).toEqual(["c", "a", "b"]);
  });

  test("blocks of each kind start as the file wants them", () => {
    const data = skeleton();
    const operation = data.operations[0];
    draft.addBlock(data, operation, "http");
    draft.addBlock(data, operation, "script");
    draft.addBlock(data, operation, "items");
    expect(operation.blocks).toEqual([
      { use: "http", method: "GET", url: "https://", sign_in: false },
      { use: "script", name: "script_1" },
      { use: "items", from: "{{ answer.body }}" }]);
    expect(Object.keys(data.scripts)).toEqual(["script_1"]);
  });

  test("a script renamed renames the blocks that run it", () => {
    const data = skeleton();
    draft.addBlock(data, data.operations[0], "script");
    expect(draft.renameScript(data, "script_1", "sign")).toBe(true);
    expect(data.operations[0].blocks[0].name).toBe("sign");
    expect(Object.keys(data.scripts)).toEqual(["sign"]);
    draft.addScript(data);
    expect(draft.renameScript(data, "script_1", "sign")).toBe(false);  // taken
  });

  test("hosts are split by commas, spaces or lines, small letters, once each", () => {
    expect(draft.hostsOf("API.example.com, *.cdn.example.com\napi.example.com  other.org")).toEqual(
      ["api.example.com", "*.cdn.example.com", "other.org"]);
    expect(draft.hostsOf("  ")).toEqual([]);
  });

  test("a free name goes on counting", () => {
    expect(draft.nextFree(["field_1", "field_3"], "field")).toBe("field_2");
    expect(draft.nextFree([], "op")).toBe("op_1");
  });

  test("an operation added and removed keeps at least one", () => {
    const data = skeleton();
    draft.addOperation(data);
    expect(data.operations.map((one) => one.name)).toEqual(["run", "operation_1"]);
    draft.removeOperation(data, 0);
    draft.removeOperation(data, 0);
    expect(data.operations.map((one) => one.name)).toEqual(["operation_1"]);
  });
});

describe("a draft of any shape (plan 61: a file an AI wrote, pasted)", () => {
  test("gets the lists and objects the maker edits, keeping what it has", async () => {
    const { shaped } = await import("./draft.js");
    const data = shaped({ id: "ai.files", operations: [{ name: "list", label: "List" }, "nonsense",
      { name: "b", label: "B", blocks: ["x", { use: "http", url: "https://" }] }], fields: [{ name: "a", label: "A", kind: "text" }, 3] });
    expect(data.fields).toEqual([{ name: "a", label: "A", kind: "text" }]);
    expect(data.scripts).toEqual({});
    expect(data.operations).toEqual([{ name: "list", label: "List", fields: [], blocks: [] },
      { name: "b", label: "B", fields: [], blocks: [{ use: "http", url: "https://" }] }]);
    const left = [];
    shaped({ operations: [{ name: "a", label: "A", blocks: ["x"] }, 3] }, left);
    expect(left).toEqual(["operations", "blocks"]);  // said in the maker
    expect(shaped({ fields: "zone", operations: null, scripts: [] })).toMatchObject(
      { fields: [], scripts: {}, operations: [{ name: "run", label: "Run", fields: [], blocks: [] }] });
  });

  // each of these left a stage empty or its buttons without effect (audit of 24. 12. 2026)
  test("what is written in another shape gets the file's", () => {
    const operation = { name: "list", label: "List", fields: "zone, kind", blocks: [
      { use: "http", headers: { Accept: "application/json", "X-Page": 2 }, query: [{ name: "a", value: "1" }, "b"] }] };
    const data = draft.shaped({ allowed: "API.example.com, *.example.org", credential: "bearer", operations: [operation],
      scripts: { sum: "return 1;", bad: 3 }, fields: [
        { name: "kind", kind: "choice", choices: "a, b\nc" }, { name: "level", kind: "choice", choices: [1, 2, { x: 1 }] },
        { name: "tags", kind: "json", default: '{"tags": ["a"]}' }, { name: "note", kind: "json", default: "[not json" },
        { name: "text", kind: "text", default: "[1]" }] });
    expect(data.allowed).toEqual({ http: ["api.example.com", "*.example.org"] });
    expect(data.credential).toEqual({ kind: "bearer" });
    expect(data.fields.map((field) => field.choices ?? field.default)).toEqual(
      [["a", "b", "c"], ["1", "2"], { tags: ["a"] }, "[not json", "[1]"]);
    expect(data.operations[0].fields).toEqual(["zone", "kind"]);
    expect(data.operations[0].blocks[0]).toEqual({ use: "http", query: [{ name: "a", value: "1" }],
      headers: [{ name: "Accept", value: "application/json" }, { name: "X-Page", value: "2" }] });
    expect(data.scripts).toEqual({ sum: "return 1;" });
    expect(draft.shaped({ allowed: ["a.example.com"] }).allowed).toEqual({ http: ["a.example.com"] });
    expect(draft.shaped({ allowed: { sql: "db" } }).allowed).toEqual({ http: [], sql: ["db"] });
  });
});

test("a long number of a file keeps its digits", () => {
  const data = draft.shaped(parseExact(`{"fields": [{"name": "a", "kind": "json", "default": "{\\"account\\": 90071992547409931}"},
    {"name": "b", "kind": "choice", "choices": [90071992547409931]}]}`));
  expect(JSON.stringify(data.fields[0].default)).toBe('{"account":90071992547409931}');
  expect(data.fields[1].choices).toEqual(["90071992547409931"]);
  expect(["90071992547409931", '[90071992547409931, "x"]', "{{ page }}", "7", " "].map((text) => JSON.stringify(draft.meantBy(text))))
    .toEqual(["90071992547409931", '[90071992547409931,"x"]', '"{{ page }}"', "7", undefined]);
});

test("a block keeps its key when it is moved", () => {
  const one = { use: "http" };
  const two = { use: "http" };
  expect(draft.itemKey(one)).toBe(draft.itemKey(one));
  expect(draft.itemKey(one)).not.toBe(draft.itemKey(two));
});
