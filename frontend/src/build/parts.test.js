// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, it } from "vitest";
import { emptyOf, writeParts } from "./operations.js";
import { joined, moved, startOf, without } from "./parts.js";

const value = (name, ...changes) => ({ source: { from: "input", path: [name] }, changes });
const around = (before, after) => ({ ...emptyOf("wrap"), settings: { before, after } });
const one = (...changes) => ({ texts: ["", ""], values: [value("a", ...changes)] });
const three = { texts: ["No. ", ", ", " and ", "!"], values: [value("a"), value("b"), value("c")] };

it("a new value starts with the field of the input, one that is there with what it says", () => {
  expect(startOf("")).toEqual({ texts: ["", ""], values: [{ source: { from: "input", path: [] }, changes: [] }] });
  expect(startOf("plain").values).toEqual([{ source: { from: "text", text: "plain" }, changes: [] }]);
  expect(startOf("{{ json.a | trim }}").values[0].changes).toHaveLength(1);
  expect(startOf("{{ json.a }} {{ json.b }}").values).toHaveLength(2);
  expect(startOf("{{ json.a == 1 }}")).toBeNull();
});

it("another value comes at the end, behind a space", () => {
  expect(joined(one(), value("b"))).toEqual({ texts: ["", " ", ""], values: [value("a"), value("b")] });
  expect(joined(three, value("d")).texts).toEqual(["No. ", ", ", " and ", "! ", ""]);
  // the texts around the only one stand around it
  expect(joined(one(emptyOf("trim"), around("No. ", " Kč")), value("b"))).toEqual({ texts: ["No. ", " Kč ", ""], values: [value("a", emptyOf("trim")), value("b")] });
  // one in the middle of its changes stays there
  expect(joined(one(around("(", ")"), emptyOf("trim")), value("b")).values[0]).toEqual(value("a", around("(", ")"), emptyOf("trim")));
});

it("a value taken away takes the comma, or the blank, between with it and the brackets around it; no word is lost", () => {
  const left = (texts, at) => without({ texts, values: texts.slice(1).map((_one, place) => value(`v${place}`)) }, at).texts;
  expect(without(three, 0)).toEqual({ texts: ["No. ", " and ", "!"], values: [value("b"), value("c")] });
  expect(left(["", ", ", ", ", ""], 1)).toEqual(["", ", ", ""]);
  expect(left(["", ", ", " and ", ""], 1)).toEqual(["", " and ", ""]);
  expect(left(["", " (", ") ", ""], 1)).toEqual(["", " ", ""]);
  expect(left(["", " <", ">", ""], 1)).toEqual(["", " ", ""]);
  expect(left(["", ", ", " (", ")"], 2)).toEqual(["", ", ", ""]);
  expect(left(["", " of ", " for ", ""], 1)).toEqual(["", " of for ", ""]);
  // in brackets or quotes each
  expect(left(['"', '", "', '", "', '"'], 1)).toEqual(['"', '", "', '"']);
  expect(left(['"', '", "', '", "', '"'], 0)).toEqual(['"', '", "', '"']);
  expect(left(['"', '", "', '", "', '"'], 2)).toEqual(['"', '", "', '"']);
  expect(left(["(", "), (", "), (", ")"], 1)).toEqual(["(", "), (", ")"]);
  expect(left(["'", "' and '", "' or '", "'"], 1)).toEqual(["'", "' and or '", "'"]);
  expect(left(["", " **", "** ", ""], 1)).toEqual(["", " ", ""]);
  // at the ends: what stands there stays, and no blank behind it
  expect(left(["(", ", ", "; ", ")"], 2)).toEqual(["(", ", ", ")"]);
  expect(left(["No. ", " – ", " ", ""], 0)).toEqual(["No. ", " ", ""]);
  expect(left(["No. ", " Kč ", " ", ""], 0)).toEqual(["No. Kč ", " ", ""]);
  expect(left(["", " ", " Kč. ", ""], 2)).toEqual(["", " ", " Kč."]);
  expect(left(["", " ", " for ", "."], 2)).toEqual(["", " ", " for ."]);
});

it("the last one left has the texts around it as a change, and no blank stays behind", () => {
  expect(without(joined(one(), value("b")), 1)).toEqual(one());
  expect(without(joined(one(), value("b")), 0)).toEqual({ texts: ["", ""], values: [value("b")] });
  expect(without({ texts: ["No. ", " ", ".pdf"], values: [value("a"), value("b")] }, 1)).toEqual(one(around("No. ", ".pdf")));
  // joining and taking away again changes nothing
  for (const start of [one(around("No. ", " Kč")), one(around("", " %")), one(emptyOf("trim")), one(around(" ", ""))]) expect(without(joined(start, value("b")), 1), JSON.stringify(start)).toEqual(start);
});

it("a value moves, the texts stay where they are", () => {
  expect(moved(three, 0, 1)).toEqual({ texts: three.texts, values: [value("b"), value("a"), value("c")] });
  expect(writeParts(moved(three, 2, -1))).toBe("No. {{ json.a }}, {{ json.c }} and {{ json.b }}!");
});
