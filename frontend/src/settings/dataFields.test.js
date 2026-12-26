// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { addDataField, renameDataField } from "./dataFields.js";

describe("the fields of an AI's data (plan 32)", () => {
  test("a new field has a name of its own, the type text and no description", () => {
    const one = addDataField([]);
    expect(one).toEqual([{ name: "field", type: "text", description: "" }]);
    expect(addDataField(one)[1].name).toBe("field_2");
  });

  test("a name is letters, digits and _ from a letter, as the server takes it", () => {
    const fields = addDataField([]);
    expect(renameDataField(fields, 0, "Due date!")[0].name).toBe("Due_date");
    expect(renameDataField(fields, 0, "1st")[0].name).toBe("f1st");
    expect(renameDataField(fields, 0, "")[0].name).toBe("field");
  });

  test("a name written twice gets a number of its own (review of plan 32, M11)", () => {
    const two = addDataField(addDataField([]));
    expect(renameDataField(two, 1, "field")[1].name).toBe("field_2");
    const long = "a".repeat(64);  // the server takes 64 letters, the _2 too
    const twice = renameDataField(renameDataField(two, 0, long), 1, long).map((field) => field.name);
    expect(new Set(twice).size).toBe(2);
    for (const name of twice) expect(name.length).toBeLessThanOrEqual(64);
  });
});
