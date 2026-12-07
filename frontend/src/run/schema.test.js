// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { expressionOf, schemaOf, tableOf } from "./schema.js";

describe("the schema of items", () => {
  it("lists the fields of all items in the order first seen, nested under their parent, with a type and a sample", () => {
    const items = [
      { json: { name: "Ada", age: 36, address: { city: "Brno", zip: "602 00" }, tags: ["a", "b"], note: null } },
      { json: { name: "Bob", active: true, address: { city: "Praha", street: "Dlouhá" }, age: "37" } },
    ];
    expect(schemaOf(items).map((field) => [field.path, field.depth, field.type, field.sample])).toEqual([
      ["name", 0, "text", "Ada"],
      ["age", 0, "number", "36"],
      ["address", 0, "object", "{…}"],
      ["address.city", 1, "text", "Brno"],
      ["address.zip", 1, "text", "602 00"],
      ["address.street", 1, "text", "Dlouhá"],
      ["tags", 0, "list", "[2]"],
      ["note", 0, "empty", "null"],
      ["active", 0, "yes/no", "true"],
    ]);
  });

  it("stops at 200 fields and cuts long samples", () => {
    const many = Object.fromEntries(Array.from({ length: 300 }, (_, index) => [`f${index}`, "x".repeat(200)]));
    const fields = schemaOf([{ json: many }]);
    expect(fields.length).toBe(200);
    expect(fields[0].sample.length).toBeLessThanOrEqual(81);
  });

  it("shows the fields of the objects in a list, and keeps every field apart however its keys read", () => {
    const items = [{ json: { data: [{ id: 1, name: "a" }, { id: 2, extra: true }], "a.b": 1, a: { b: 2 } } }];
    const fields = schemaOf(items);
    expect(fields.map((field) => [field.path, field.depth, field.type])).toEqual([
      ["data", 0, "list"], ["data[].id", 1, "number"], ["data[].name", 1, "text"], ["data[].extra", 1, "yes/no"],
      ["a.b", 0, "number"], ["a", 0, "object"], ["a.b", 1, "number"],
    ]);
    expect(new Set(fields.map((field) => field.id)).size).toBe(fields.length); // a key of each line
  });

  it("has nothing to say of no items or items without data", () => {
    expect(schemaOf([])).toEqual([]);
    expect(schemaOf([{ json: {} }, {}])).toEqual([]);
  });
});

describe("the table of items", () => {
  it("shows the first 100 rows and says how many more there are", () => {
    const items = Array.from({ length: 1000 }, (_, index) => ({ json: { n: index } }));
    const table = tableOf(items);
    expect([table.columns, table.rows.length, table.more, table.rows[99][1]]).toEqual([["n"], 100, 900, "99"]);
  });

  it("takes the columns of the first items, at most 12, and writes values as text", () => {
    const table = tableOf([{ json: { a: "x", b: { c: 1 }, d: [1] } }, { json: { e: true } }]);
    expect(table.columns).toEqual(["a", "b", "d", "e"]);
    expect(table.rows).toEqual([["1", "x", '{"c":1}', "[1]", ""], ["2", "", "", "", "true"]]);
  });
});

describe("a field as an expression (plan 18, Task 10)", () => {
  const fields = schemaOf([{ json: { order: { id: 7, "unit price": 3 }, lines: [{ sku: "a" }], "2nd": 1, items: 2 } }]);
  const byPath = Object.fromEntries(fields.map((field) => [field.path, field]));
  it("of this step's input: dots, brackets for other names, [0] in a list", () => {
    expect(expressionOf(byPath["order.id"])).toBe("{{ json.order.id }}");
    expect(expressionOf(byPath["order.unit price"])).toBe('{{ json.order["unit price"] }}');
    expect(expressionOf(byPath["lines[].sku"])).toBe("{{ json.lines[0].sku }}");
    expect(expressionOf(byPath["2nd"])).toBe('{{ json["2nd"] }}');
    expect(expressionOf(byPath.items)).toBe("{{ json.items }}");
  });
  it("of an earlier step: its first item by the step's name", () => {
    expect(expressionOf(byPath["order.id"], 'Fetch "all"')).toBe('{{ steps["Fetch \\"all\\""][0].order.id }}');
  });
});
