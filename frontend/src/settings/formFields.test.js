// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import CASES from "./formFields.cases.json";
import { FORM_CONDITIONS, addField, conditionChoices, moveField, nameOf, removeField, setCondition, setField } from "./formFields.js";

describe("a form's fields (plan 29)", () => {
  test("a name is made from the label: ASCII, lower case, _ and unique", () => {
    expect(nameOf("E-mail address", [])).toBe("e_mail_address");
    expect(nameOf("Příjmení", [])).toBe("prijmeni");
    expect(nameOf("Name", ["name"])).toBe("name_2");
    expect(nameOf("Name", ["name", "name_2"])).toBe("name_3");
    expect(nameOf("!!!", [])).toBe("field");
    expect(nameOf("x".repeat(80), []).length).toBeLessThanOrEqual(64);
  });

  test("added, moved, changed and removed as new lists", () => {
    const one = addField([], "text");
    expect(one).toEqual([{ kind: "text", label: "", name: "field", required: false, hint: "", options: [] }]);
    const two = addField(one, "choice");
    expect(two[1].name).toBe("field_2");
    expect(moveField(two, 1, -1).map((field) => field.kind)).toEqual(["choice", "text"]);
    expect(moveField(two, 0, -1)).toEqual(two); // nothing above the first
    const named = setField(two, 0, "label", "Your name");
    expect(named[0]).toMatchObject({ label: "Your name", name: "your_name" }); // a name not changed by hand follows
    const kept = setField(setField(named, 0, "name", "who"), 0, "label", "Who are you");
    expect(kept[0].name).toBe("who"); // one written by hand stays
    expect(setField(two, 1, "options", "A\n\nB \n")[1].options).toEqual(["A", "B"]);
    expect(removeField(two, 0).map((field) => field.kind)).toEqual(["choice"]);
  });

  test("a name written by hand is made fit: lower case ASCII and _ (review of plan 29, 11)", () => {
    const one = addField([], "text");
    expect(setField(one, 0, "name", " E-mail Adresa ")[0].name).toBe("e_mail_adresa");
    expect(setField(one, 0, "name", "!!")[0].name).toBe("field");
    expect(nameOf("CSRF token", [])).toBe("csrf_token_2"); // a name Flowyard's send uses itself
  });
});


describe("pages and conditions (plan 44)", () => {
  const fields = [
    { kind: "choice", label: "I am", name: "who", required: true, hint: "", options: ["person", "company"] },
    { kind: "page", label: "Delivery", name: "delivery", required: false, hint: "", options: [] },
    { kind: "file", label: "Logo", name: "logo", required: false, hint: "", options: [] },
    { kind: "text", label: "Company", name: "company", required: false, hint: "", options: [] },
  ];

  test("a condition offers the earlier fields that have a value", () => {
    expect(conditionChoices(fields, 3).map((one) => one.name)).toEqual(["who"]);
    expect(conditionChoices(fields, 0)).toEqual([]);
  });

  test("a condition is set and cleared; a page is never required", () => {
    const shown = setCondition(fields, 3, { field: "who", is: "company" });
    expect(shown[3].show_if).toEqual({ field: "who", is: "company" });
    expect("show_if" in setCondition(shown, 3, null)[3]).toBe(false);
    expect(setField(fields, 1, "required", true)[1].required).toBe(false);
  });

  test("a field moved above the one it names, or that one removed, loses its condition", () => {
    const shown = setCondition(fields, 3, { field: "who", is: "company" });
    expect("show_if" in removeField(shown, 0)[2]).toBe(false);
    const up = moveField(moveField(moveField(shown, 3, -1), 2, -1), 1, -1);
    expect("show_if" in up[0]).toBe(false);
  });

  test("a renamed field takes its conditions with it; one that becomes a page or a file drops them", () => {
    const shown = setCondition(fields, 3, { field: "who", is: "company" });
    expect(setField(shown, 0, "name", "kind")[3].show_if).toEqual({ field: "kind", is: "company" });
    expect("show_if" in setField(shown, 0, "kind", "file")[3]).toBe(false);
  });
});

// audit of 24. 12. 2026, area A13: the server refused a whole form for what nobody saw in one label
test.each(CASES.cases)("typed %j it is a field the server takes", (typed, field) => {
  expect(typed.reduce((fields, [what, value]) => setField(fields, 0, what, value), addField([], "text"))).toEqual([field]);
});

describe("a condition follows the field it names", () => {
  const field = (kind, name) => ({ kind, label: name, name, required: false, hint: "", options: [] });
  const by = (name, more = {}) => ({ show_if: { field: name, is: "CZ", ...more } });

  test("a name another field has gets a number, so naming it apart takes no condition of the other one along", () => {
    const fields = [field("text", "a"), field("text", "b"), { ...field("text", "c"), ...by("a") }];
    const twice = setField(fields, 1, "name", "a");
    expect(twice.map((one) => one.name)).toEqual(["a", "a_2", "c"]);
    expect(setField(twice, 1, "name", "b2")[2].show_if.field).toBe("a");
  });

  test("a field that becomes a checkbox or a choice, or stops being one, is asked anew: \"contains nothing\" always holds", () => {
    const fields = [field("text", "vat"), { ...field("text", "c"), ...by("vat", { operator: "contains" }) }];
    expect(setField(fields, 0, "kind", "checkbox")[1].show_if).toEqual({ field: "vat", is: "" });
    expect(setField(fields, 0, "kind", "long_text")[1].show_if).toEqual({ field: "vat", operator: "contains", is: "CZ" });
    expect(setField([field("choice", "vat"), { ...field("text", "c"), ...by("vat") }], 0, "kind", "text")[1].show_if)
      .toEqual({ field: "vat", is: "" });
  });
});

// Plan 76: a field shown by a condition; equals keeps the shape of before, one with no value keeps no value.
describe("a field's condition", () => {
  const fields = [{ kind: "text", name: "vat", label: "VAT" }, { kind: "text", name: "country", label: "Country" }];

  test("a condition other than equals is kept with its operator; equals is kept as before", () => {
    expect(setCondition(fields, 1, { field: "vat", operator: "starts_with", is: "CZ" })[1].show_if)
      .toEqual({ field: "vat", operator: "starts_with", is: "CZ" });
    expect(setCondition(fields, 1, { field: "vat", operator: "equals", is: "x" })[1].show_if)
      .toEqual({ field: "vat", is: "x" });
    expect(setCondition(fields, 1, { field: "vat", operator: "is_not_empty", is: "left over" })[1].show_if)
      .toEqual({ field: "vat", operator: "is_not_empty", is: "" });
  });

  test("the conditions a form offers, in order", () => {
    expect(FORM_CONDITIONS).toEqual(["equals", "not_equals", "contains", "not_contains", "starts_with", "ends_with",
      "is_empty", "is_not_empty"]);
  });
});
