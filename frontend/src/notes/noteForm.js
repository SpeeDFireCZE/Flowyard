// SPDX-License-Identifier: AGPL-3.0-or-later
// What the note's window gives (plan 62): a note ({text} and {step, side} or {position}) or the field that is wrong,
// with the message to show there (English; the window translates it).
import { MAX_NOTE_TEXT, noteText } from "../graph.js";

export const NO_TEXT = "Write the note.";
export const TOO_LONG = "A note has at most 1000 characters.";
export const NO_STEP = "Choose the step the note sticks to.";

// `form`: {text, where: "step" | "free", step, side}; `at`: the place of a free note ([x, y]).
export function noteFrom(form, at) {
  const text = noteText(String(form.text || "")).trim();  // no control character but line breaks (review)
  if (!text) return { ok: false, field: "text", message: NO_TEXT };
  if (text.length > MAX_NOTE_TEXT) return { ok: false, field: "text", message: TOO_LONG };
  if (form.where === "step") {
    if (!form.step) return { ok: false, field: "step", message: NO_STEP };
    return { ok: true, note: { text, step: form.step, side: form.side || "right" } };
  }
  return { ok: true, note: { text, position: [Number(at[0]), Number(at[1])] } };
}
