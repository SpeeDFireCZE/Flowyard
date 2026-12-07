// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { addDataField, setDataField } from "./dataFields.js";

describe("the fields of an AI's data (plan 32)", () => {
  test("a new field has a name of its own, the type text and no description", () => {
    const one = addDataField([]);
    expect(one).toEqual([{ name: "field", type: "text", description: "" }]);
    expect(addDataField(one)[1].name).toBe("field_2");
  });

  test("a name is letters, digits and _ from a letter, as the server takes it", () => {
    const fields = addDataField([]);
    expect(setDataField(fields, 0, "name", "Due date!")[0].name).toBe("Due_date");
    expect(setDataField(fields, 0, "name", "1st")[0].name).toBe("f1st");
    expect(setDataField(fields, 0, "name", "")[0].name).toBe("field");
    expect(setDataField(fields, 0, "type", "number")[0].type).toBe("number");
  });

  test("a name written twice gets a number of its own (review of plan 32, M11)", () => {
    const two = addDataField(addDataField([]));
    expect(setDataField(two, 1, "name", "field")[1].name).toBe("field_2");
  });
});
