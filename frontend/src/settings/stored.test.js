// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test, vi } from "vitest";
import { backToCaret, vStored } from "./stored.js";

function field(value) {
  const made = Object.assign(new EventTarget(), { value: "" });
  vStored.mounted(made, { value });
  return made;
}

test("a redraw leaves what is being typed; another stored value is shown", () => {
  const input = field("old");
  expect(input.value).toBe("old");
  input.value = "being typed";
  vStored.updated(input, { value: "old", oldValue: "old" });
  expect(input.value).toBe("being typed");
  vStored.updated(input, { value: "undone", oldValue: "old" });
  expect(input.value).toBe("undone");
  vStored.updated(input, { value: null, oldValue: "undone" });
  expect(input.value).toBe("");
});

describe("a JSON written anew with its line breaks", () => {
  const TYPED = '{"note": "order ", "lines": [1]}';
  const STORED = '{\n  "note": "order ",\n  "lines": [\n    1\n  ]\n}';
  function area() {
    const made = Object.assign(field(TYPED), { tagName: "TEXTAREA", selectionStart: '{"note": "order '.length, setSelectionRange: vi.fn() });
    made.ownerDocument = { activeElement: made };
    return made;
  }
  const BEHIND = '{\n  "note": "order '.length;

  test("keeps the caret among the same characters", () => {
    const text = area();
    vStored.updated(text, { value: STORED, oldValue: TYPED });
    expect([text.value, text.setSelectionRange.mock.calls]).toEqual([STORED, [[BEHIND, BEHIND]]]);
    vStored.updated(text, { value: "another one", oldValue: STORED });
    expect(text.setSelectionRange).toHaveBeenCalledTimes(1);  // not the same text: the browser's own way
  });

  test("never takes the keyboard back to a field that was left, as Safari does with a caret; Insert asks for the place", () => {
    const text = area();
    text.ownerDocument.activeElement = null;
    vStored.updated(text, { value: STORED, oldValue: TYPED });
    expect(text.setSelectionRange).not.toHaveBeenCalled();
    backToCaret(text);
    expect(text.setSelectionRange).toHaveBeenCalledWith(BEHIND, BEHIND);
    text.dispatchEvent(new Event("focus"));  // since then the person chose their own
    backToCaret(text);
    expect(text.setSelectionRange).toHaveBeenCalledTimes(1);
  });
});

test("a field that is left shows what was kept of it, but never loses a number the browser cannot read", async () => {
  const input = field("email");
  input.value = " E-Mail ";
  input.dispatchEvent(new Event("change")); // kept as the name it has: nothing changed, nothing is drawn again
  await new Promise((done) => setTimeout(done));
  expect(input.value).toBe("email");
  const number = field(5);
  number.value = "";
  number.validity = { badInput: true };
  number.dispatchEvent(new Event("change"));
  await new Promise((done) => setTimeout(done));
  expect(number.value).toBe("");
});
