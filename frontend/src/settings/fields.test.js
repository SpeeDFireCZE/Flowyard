// SPDX-License-Identifier: AGPL-3.0-or-later
// What the settings window's fields read and write (design of the editor, E2): each kind of
// parameter, and a JSON field with bad JSON keeping the old value.
import { describe, expect, test } from "vitest";
import { NOT_ALONE, NOT_A_NUMBER, addRow, addressOf, fillInsAt, fromField, numberIn, outOfRange, removeRow, setRow, shown, toField } from "./fields.js";

describe("fields", () => {
  test("a parameter the step does not have yet shows its default, as the server takes it", () => {
    expect(toField({ kind: "switch", default: true }, undefined)).toBe(true);
    expect(toField({ kind: "choice", default: "read" }, undefined)).toBe("read");
    expect(toField({ kind: "number", default: 5 }, undefined)).toBe("5");
    expect(toField({ kind: "switch", default: true }, false)).toBe(false);
    expect(toField({ kind: "number", default: 5 }, null)).toBe("");  // emptied: no default
  });

  test("text, number and switch", () => {
    expect(fromField({ kind: "text" }, " hello ", "x")).toEqual({ value: " hello " });
    expect(fromField({ kind: "number" }, "45", 30)).toEqual({ value: 45 });
    expect(fromField({ kind: "number" }, "", 30)).toEqual({ value: null });
    expect(fromField({ kind: "number" }, "4x", 30).problem).toBeTruthy();
    expect(fromField({ kind: "switch" }, true, false)).toEqual({ value: true });
    expect(toField({ kind: "number" }, null)).toBe("");
  });

  test("a number as people write it", () => {
    const written = [["45", 45], [" 45 ", 45], ["0.5", 0.5], ["0,5", 0.5], [",5", 0.5], ["5.", 5], ["-3", -3], ["+3", 3], ["1e3", 1000], ["10 000", 10000],
      ["10\u00a0000", 10000], ["1 250 000,5", 1250000.5], ["1.250", 1.25], ["12,250.5", null], ["1,250", null], ["-1,250", null], ["0,250", 0.25],
      ["1 2", null], ["1 0000", null], ["1 000 0", null], ["0x10", null], ["1e999", null], ["Infinity", null], ["4x", null], ["--4", null], [".", null], ["", null]];
    for (const [text, number] of written) expect([text, numberIn(text)]).toEqual([text, number]);
    expect(fromField({ kind: "number" }, "0,5", 30)).toEqual({ value: 0.5 });
  });

  test("a number that may be worked out takes one expression (plan 96)", () => {
    const [worked, fixed] = [{ kind: "number", expression: true }, { kind: "number" }];
    for (const text of ["{{ json.n }}", " {{ json.n * 60 }}\n", '{{ {"a": {"b": 1}}.a.b }}', "{{ '}}' | length }}"]) {
      expect(fromField(worked, text, 30)).toEqual({ value: text.trim() });
      expect(fromField(fixed, text, 30)).toEqual({ value: 30, problem: NOT_A_NUMBER });
    }
    for (const text of ["{{}}", "{{ }}", "5{{ json.n }}", "{{ json.n }} s", "{{ json.a }}{{ json.b }}", "{{ json.n", "{{"]) {
      expect(fromField(worked, text, 30)).toEqual({ value: 30, problem: NOT_ALONE });
    }
    expect(fromField(worked, "soon", 30)).toEqual({ value: 30, problem: NOT_A_NUMBER });
    expect(fromField(worked, "45", "{{ json.n }}")).toEqual({ value: 45 });
    expect(toField(worked, "{{ json.n }}")).toBe("{{ json.n }}");
  });

  test("a number the step does not take is said in its words, an expression and nothing are not", () => {
    const wait = { kind: "number", range: [1, 300, "Wait 1 to 300 seconds."] };
    for (const [value, said] of [[1, ""], [300, ""], [2.5, ""], [0, wait.range[2]], [301, wait.range[2]], ["{{ json.n }}", ""], [null, ""], [undefined, ""]]) {
      expect([value, outOfRange(wait, value)]).toEqual([value, said]);
    }
    expect(outOfRange({ ...wait, whole: true }, 2.5)).toBe(wait.range[2]);
    const valid = { kind: "number", range: [1, 720, "Valid for 1 hour to 30 days."], unit: { param: "valid_unit", of: { hours: 1, days: 24 } } };
    expect([[40, "hours"], [40, "days"], [30, "days"], [0, "days"], [40, undefined]].map(([value, unit]) => !!outOfRange(valid, value, unit))).toEqual([false, true, false, true, false]);
    expect(outOfRange({ kind: "number" }, 10 ** 9)).toBe("");
  });

  test("a workflow is its id, or nothing (plan 20)", () => {
    const param = { kind: "workflow" };
    expect(fromField(param, "12", 3)).toEqual({ value: 12 });
    expect(fromField(param, "", 3)).toEqual({ value: null });
    expect(toField(param, 12)).toBe("12");
    expect(toField(param, null)).toBe("");
  });

  test("a choice keeps only one of its choices", () => {
    const param = { kind: "choice", choices: [{ value: "all" }, { value: "any" }] };
    expect(fromField(param, "any", "all")).toEqual({ value: "any" });
    expect(fromField(param, "nonsense", "all")).toEqual({ value: "all" });
  });

  test("JSON: good JSON is the value, bad JSON a problem and the old value stays", () => {
    const param = { kind: "json" };
    expect(fromField(param, '{"a": 1}', null)).toEqual({ value: { a: 1 } });
    expect(fromField(param, "", { a: 1 })).toEqual({ value: null });
    const bad = fromField(param, "{a:", { a: 1 });
    expect(bad.value).toEqual({ a: 1 });
    expect(bad.problem).toBe("This is no valid JSON.");
    expect(toField(param, { a: 1 })).toBe('{\n  "a": 1\n}');
  });

  test("rows of pairs", () => {
    let rows = addRow([]);
    expect(rows).toEqual([{ name: "", value: "" }]);
    rows = setRow(rows, 0, "name", "id");
    expect(rows).toEqual([{ name: "id", value: "" }]);
    expect(removeRow(rows, 0)).toEqual([]);
  });

  test("many choices: ticked in the choices' order, kept as the text the server reads (\"mon, wed\")", () => {
    const param = { kind: "choices", default: "", choices: [{ value: "mon" }, { value: "tue" }, { value: "wed" }] };
    expect(toField(param, "wed, MON")).toEqual(["mon", "wed"]);
    expect(toField(param, undefined)).toEqual([]);
    expect(toField(param, "mon, funday")).toEqual(["mon"]);
    expect(fromField(param, ["wed", "mon"], "").value).toBe("mon, wed");
    expect(fromField(param, ["nope"], "tue").value).toBe("");
    expect(fromField(param, [], "tue").value).toBe("");
  });

  test("a field shown only for a choice: every condition holds, a value not set counts as its default", () => {
    const params = [{ name: "mode", kind: "choice", default: "every" }, { name: "days", kind: "choice", default: "every_day" }];
    const days = { name: "custom_days", shown_when: { mode: ["at"], days: ["custom"] } };
    expect(shown(days, params, { mode: "at", days: "custom" })).toBe(true);
    expect(shown(days, params, { mode: "every", days: "custom" })).toBe(false);
    expect(shown(days, params, { mode: "at" })).toBe(false);
    expect(shown({ name: "every", shown_when: { mode: ["every"] } }, params, {})).toBe(true);
    expect(shown({ name: "x" }, params, {})).toBe(true);
  });

  test("a field shown for a choice among several ticked (plan 30: Notify's channels)", () => {
    const params = [{ name: "channels", kind: "choices", default: "" }];
    const chat = { name: "chat_id", shown_when: { channels: ["telegram"] } };
    expect(shown(chat, params, { channels: "email, telegram" })).toBe(true);
    expect(shown(chat, params, { channels: "email" })).toBe(false);
    expect(shown(chat, params, {})).toBe(false);
  });
});

test("a field shown when any of several conditions holds (plan 70: shown_when as a list)", () => {
  const params = [{ name: "what", kind: "choice", default: "issue" },
    { name: "issue_operation", kind: "choice", default: "get" },
    { name: "comment_operation", kind: "choice", default: "add" }];
  const key = { name: "key", shown_when: [{ what: ["issue"], issue_operation: ["get", "update"] },
    { what: ["comment"] }] };
  expect(shown(key, params, {})).toBe(true);
  expect(shown(key, params, { issue_operation: "search" })).toBe(false);
  expect(shown(key, params, { what: "comment", issue_operation: "search" })).toBe(true);
  expect(shown(key, params, { what: "user" })).toBe(false);
});

test("a path's address before it, from the credential chosen (plan 71)", () => {
  const param = { name: "path", address_of: "edgegrid" };
  const usable = { edgegrid: [{ id: 4, host: "akab-x.luna.akamaiapis.net" }, { id: 5, host: null }] };
  expect(addressOf(param, { credentials: { edgegrid: 4 } }, usable)).toBe("https://akab-x.luna.akamaiapis.net");
  expect(addressOf(param, { credentials: { edgegrid: 5 } }, usable)).toBe("");
  expect(addressOf(param, { credentials: {} }, usable)).toBe("");  // Review Focus 3: none chosen yet
  expect(addressOf({ name: "other" }, { credentials: { edgegrid: 4 } }, usable)).toBe("");
});

test("a long list keeps a value no longer a choice, shown and saved after the known ones (review of plans 69-73)", () => {
  const param = { kind: "choices", default: "", choices: [{ value: "ic" }, { value: "iu" }],
    choice_groups: [{ label: "Issues", values: ["ic", "iu"] }] };
  expect(toField(param, "gone_event, ic")).toEqual(["ic", "gone_event"]);
  expect(fromField(param, ["iu", "gone_event", "ic"]).value).toBe("ic, iu, gone_event");
  const days = { kind: "choices", default: "", choices: [{ value: "mon" }] };  // a short list: as before
  expect(toField(days, "sun, mon")).toEqual(["mon"]);
});

test("a step's Fill in for shows at the first field it fills, in the step's order (plan 64)", () => {
  const type = { params: [{ name: "auth" }, { name: "signature_header" }, { name: "signature_prefix" }],
    fill_ins: [{ label: "GitHub", values: { signature_prefix: "sha256=", signature_header: "X-Hub-Signature-256" } }] };
  expect(fillInsAt(type, "signature_header").map((one) => one.label)).toEqual(["GitHub"]);
  expect(fillInsAt(type, "signature_prefix")).toEqual([]);
  expect(fillInsAt({ params: [{ name: "x" }] }, "x")).toEqual([]);
});
