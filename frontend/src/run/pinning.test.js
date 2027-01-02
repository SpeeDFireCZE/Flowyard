// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { filesOf, pinOf, renewed, typedPin, withPins } from "./pinning.js";

describe("pinned data (plan 30)", () => {
  test("a step's whole output pins; one the run kept cut does not", () => {
    const whole = { status: "success", outputs: { main: [{ json: { x: 1 } }] }, output_counts: { main: 1 } };
    expect(pinOf(whole)).toEqual({ main: [{ json: { x: 1 } }] });
    expect(pinOf({ ...whole, output_counts: { main: 40 } })).toBe(null);
    expect(pinOf({ status: "error", outputs: {}, output_counts: {} })).toBe(null);
    expect(pinOf(null)).toBe(null);
  });

  test("a run's request carries the pins of steps still in the editor only", () => {
    const pins = { a: { main: [] }, gone: { main: [] } };
    expect(withPins({ definition: { nodes: [{ id: "a" }] } }, pins)).toEqual({ definition: { nodes: [{ id: "a" }] },
      pinned: { a: { main: [] } } });
    expect(withPins({ definition: { nodes: [] } }, {})).toEqual({ definition: { nodes: [] } });
  });

  test("the files of the pins, of every output and item", () => {
    const file = (id) => ({ json: {}, binary: { a: { id }, b: { id: `${id}-2` } } });
    expect([...filesOf({ x: { main: [file("m"), { json: {} }], error: [file("e")] }, y: { main: [] } })])
      .toEqual(["m", "m-2", "e", "e-2"]);
    expect(filesOf({}).size).toBe(0);
  });

  test("after a run the pins take that run's copies, so its files outlive the run they came from (review I4)", () => {
    const pins = { a: { main: [{ json: {}, binary: { data: { id: "old" } } }] }, b: { main: [] } };
    const records = { a: { status: "success", outputs: { main: [{ json: {}, binary: { data: { id: "new" } } }] },
      output_counts: { main: 1 } }, b: null };
    expect(renewed(pins, records)).toEqual({ a: records.a.outputs, b: { main: [] } });
  });

  test("a run changes nothing else of a pin (second review of plan 99)", () => {
    const item = (x, id) => ({ json: { x }, ...(id && { binary: { data: { id, name: "a.csv", mime: "text/csv", size: 3 } } }) });
    const of = (...items) => ({ status: "success", outputs: { main: items }, output_counts: { main: items.length } });
    // a step in a package that is called twice has its data twice in the record: each Run doubled the pin
    expect(renewed({ a: { main: [item(1)] } }, { a: of(item(1), item(1)) })).toEqual({ a: { main: [item(1)] } });
    expect(renewed({ a: { main: [item(1, "old")] } }, { a: of(item(1, "new"), item(1, "other")) })).toEqual({ a: { main: [item(1, "new")] } });
    // other data pinned while the run waited for an answer: those of before came back
    expect(renewed({ a: { main: [item(222)] } }, { a: of(item(1)) })).toEqual({ a: { main: [item(222)] } });
    expect(renewed({ a: { main: [item(222, "mine")] } }, { a: of(item(1, "new")) })).toEqual({ a: { main: [item(222, "mine")] } });
    // not all of its data kept in the record
    expect(renewed({ a: { main: [item(1, "old"), item(2, "older")] } }, { a: of(item(1, "new")) })).toEqual({ a: { main: [item(1, "old"), item(2, "older")] } });
  });
});

describe("data typed by hand to pin (plan 53)", () => {
  test("a list of objects is the items of the step's first output", () => {
    expect(typedPin('[{"a": 1}, {"a": 2}]', ["main"])).toEqual({ outputs: { main: [{ json: { a: 1 } }, { json: { a: 2 } }] } });
    expect(typedPin(' {"a": 1} ', ["true", "false"])).toEqual({ outputs: { true: [{ json: { a: 1 } }] } });
  });

  test("anything else says what is wrong", () => {
    for (const text of ["", "x", "[1]", "[[]]", '"a"', "null", "[null]"]) {
      expect(typedPin(text, ["main"]).problem, text).toBeTruthy();
    }
    expect(typedPin("[]", []).problem).toBeTruthy(); // a step without an output pins nothing
  });
});
