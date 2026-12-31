// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, it } from "vitest";
import { chosenOf, fieldOf, isReady, keyed, lineOf, sourceOf, sourceProblem, stagesOf, textOf, wholeOf, withChosen, withField, withSource } from "./lines.js";
import { emptyOf } from "./operations.js";

const input = (...path) => ({ from: "input", path });
const change = (id, settings = {}) => ({ ...emptyOf(id), settings: { ...emptyOf(id).settings, ...settings } });

it("a value read is a line, and says the same", () => {
  const line = lineOf({ source: { from: "step", step: "Get", reader: "steps", path: ["a b", 0, "c"] }, changes: [change("trim"), change("text")] });
  expect([chosenOf(line), fieldOf(line)]).toEqual(["step:Get", "a b[0].c"]);
  expect(new Set([line.key, ...line.changes.map((one) => one.key)]).size).toBeGreaterThan(1);
  expect(line.changes[0].key).not.toBe(line.changes[1].key);
  expect(stagesOf(line, {}).at(-1)).toBe('{{ steps["Get"][0]["a b"][0].c | text | trim | text }}');
  expect(stagesOf(lineOf({ source: { from: "text", text: "a" }, changes: [] }), {})).toEqual(["a"]);
  expect(stagesOf(lineOf({ source: { from: "item" }, changes: [change("stringify")] }), {})).toEqual(["{{ json }}", "{{ json | stringify }}"]);
});

it("going through the sources loses no field", () => {
  let line = lineOf({ source: input("url"), changes: [] });
  line = withField(withSource(line, "step:Get"), "id");
  expect([line.from, line.step, fieldOf(line)]).toEqual(["step", "Get", "id"]);
  expect(fieldOf(withSource(line, "step:Other"))).toBe("");
  expect(fieldOf(withSource(withSource(line, "now"), "input"))).toBe("url");
  expect(fieldOf(withSource(line, "step:Get"))).toBe("id");
});

it("what is wrong with where it is from", () => {
  const line = lineOf({ source: input(), changes: [] });
  expect(sourceProblem(line)).toBe("Choose a field.");
  expect(sourceProblem(withField(line, "a..b"))).toBe("This is not a field name.");
  expect(sourceProblem(withField(line, "a.b"))).toBe("");
  // of the run and its files not any name: {{ first }} is nothing an expression knows
  const ofRun = withSource(line, "other");
  expect(sourceProblem(withField(ofRun, "first"))).toBe("This is not a field name.");
  for (const known of ["binary.photo.name", "index", "execution.id", "items[0].a"]) expect(sourceProblem(withField(ofRun, known)), known).toBe("");
  for (const other of ["now", "item", "text"]) expect(sourceProblem(withSource(line, other))).toBe("");
  expect(stagesOf(line, {})).toEqual([]);
  expect(isReady(line)).toBe(false);
});

it("its stages end before the first change that cannot be written", () => {
  const line = lineOf({ source: input("a"), changes: [change("trim"), change("pluck"), change("text")] });
  expect(stagesOf(line, {})).toEqual(["{{ json.a }}", "{{ json.a | text | trim }}"]);
  expect(isReady(line)).toBe(false);
  expect(isReady(lineOf({ source: input("a"), changes: [change("trim")] }))).toBe(true);
});

it("a value has its text once nothing is missing in it, and so have all of them together", () => {
  const [name, other] = [lineOf({ source: input("name"), changes: [change("trim")] }), lineOf({ source: input(), changes: [] })];
  expect([textOf(name, {}), textOf(other, {})]).toEqual(["{{ json.name | text | trim }}", null]);
  expect(wholeOf({ texts: ["No. ", " ", ""], values: [name, other] }, {})).toBeNull();
  expect(wholeOf({ texts: ["No. ", " ", ""], values: [name, withField(other, "id")] }, {})).toBe("No. {{ json.name | text | trim }} {{ json.id }}");
});

it("a step is read as its data say, one written before as it was", () => {
  const line = withSource(lineOf({ source: input("a"), changes: [] }), "step:Get");
  expect(sourceOf(withField(line, "id"), { Get: { reader: "steps" } })).toEqual({ from: "step", step: "Get", reader: "steps", path: ["id"] });
  expect(sourceOf(withField(line, "id"), {}).reader).toBe("origin");
  const written = lineOf({ source: { from: "step", step: "Get", reader: "origin", path: ["id"] }, changes: [] });
  expect(sourceOf(written, { Get: { reader: "steps" } }).reader).toBe("origin");
});

it("a change made by a rule gets a key of its own, the others keep theirs", () => {
  const line = lineOf({ source: input("a"), changes: [change("trim")] });
  const [first, second] = keyed({ ...line, changes: [...line.changes, change("wrap", { before: "a" })] }).changes;
  expect(first).toBe(line.changes[0]);
  expect(second.key).toBeGreaterThan(first.key);
});

it("a field whose text has blanks around it comes trimmed, and another one without, until somebody made a change of their own (plan 95)", () => {
  const line = lineOf({ source: { from: "input", path: [] }, changes: [] });
  const padded = withChosen(line, "answer", true);
  expect([fieldOf(padded), textOf(padded, {})]).toEqual(["answer", "{{ json.answer | text | trim }}"]);
  expect(withChosen(padded, "answer", true).changes[0].key).toBe(padded.changes[0].key); // told again as the field is left: the focus went with its card
  expect(textOf(withChosen(padded, "n", false), {})).toBe("{{ json.n }}");
  const own = { ...padded, changes: [...padded.changes, { id: "case", settings: { how: "upper" }, key: 99 }] };
  expect(textOf(withChosen(own, "n", false), {})).toBe("{{ json.n | text | trim | upper }}");
  expect(textOf(withChosen({ ...line, changes: [{ id: "trim", settings: {}, key: 98 }] }, "n", false), {})).toBe("{{ json.n | text | trim }}"); // one's own
});
