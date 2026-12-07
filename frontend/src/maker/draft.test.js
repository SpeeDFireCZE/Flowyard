// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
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
    draft.removeField(data, "field_1");
    expect(data.fields.map((field) => field.name)).toEqual(["field_2"]);
    expect(data.operations.map((one) => one.fields)).toEqual([["field_2"], []]);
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
});
