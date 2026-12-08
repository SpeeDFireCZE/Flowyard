// SPDX-License-Identifier: AGPL-3.0-or-later
// Plan 62: what the note's window gives, as a note or the field that is wrong.
import { expect, test } from "vitest";
import { noteFrom } from "./noteForm.js";

test("a stuck note and a free one at the menu's place", () => {
  expect(noteFrom({ text: "  Ask Pavel  ", where: "step", step: "a", side: "top" }, [5, 6]))
    .toEqual({ ok: true, note: { text: "Ask Pavel", step: "a", side: "top" } });
  expect(noteFrom({ text: "Free", where: "free", step: "a", side: "top" }, [5, 6]))
    .toEqual({ ok: true, note: { text: "Free", position: [5, 6] } });
});

test("an empty or too long text and a stuck note without a step are refused at their field", () => {
  expect(noteFrom({ text: "   ", where: "free" }, [0, 0])).toMatchObject({ ok: false, field: "text" });
  expect(noteFrom({ text: "x".repeat(1001), where: "free" }, [0, 0])).toMatchObject({ ok: false, field: "text" });
  expect(noteFrom({ text: "x".repeat(1000), where: "free" }, [0, 0]).ok).toBe(true);
  expect(noteFrom({ text: "x", where: "step", step: "", side: "top" }, [0, 0])).toMatchObject({ ok: false, field: "step" });
});

test("control characters but line breaks go, as the server keeps none (review M5)", () => {
  expect(noteFrom({ text: "a\u000cb\nc\td\u0000", where: "free" }, [0, 0]).note.text).toBe("ab\nc\td");
});
