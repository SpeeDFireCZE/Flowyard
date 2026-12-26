// SPDX-License-Identifier: AGPL-3.0-or-later
// v-stored: a field shows the value that is stored, and what somebody is typing stays theirs. Vue writes a bound :value
// back at every redraw of a window, changed or not, and the window of a step is drawn again with every answer that comes:
// letters typed meanwhile were gone, and what was kept was a mixture nobody had typed (audit of 24. 12. 2026). Once the
// field is left it shows what was kept of it (a name in small letters, 5 of a 7 that is too many), except a number the
// browser cannot read.
import { nextTick } from "vue";

const stored = new WeakMap(); // field -> its value now
const carets = new WeakMap(); // field written anew after it was left -> where its caret was

// The place in `text` after as many signs as stand in `before`, white space apart, but for that right before it.
function placeAfter(text, before) {
  const isBlank = (at) => at < text.length && !text[at].trim();
  let at = 0;
  for (let signs = before.replace(/\s/g, "").length; signs > 0; at += 1) signs -= isBlank(at) ? 0 : 1;
  for (let blanks = before.length - before.trimEnd().length; blanks > 0 && isBlank(at); at += 1) blanks -= 1;
  return at;
}

// A JSON written anew with its line breaks keeps the caret where it was: Insert put its expression behind the last bracket.
// In a field that was left only its place is kept: Safari gives the keyboard back to a field whose caret is set.
const show = (field) => {
  const was = field.value;
  const value = String(stored.get(field) ?? "");
  const caret = field.tagName === "TEXTAREA" && was !== value && was.replace(/\s/g, "") === value.replace(/\s/g, "")
    ? placeAfter(value, was.slice(0, field.selectionStart)) : null;
  field.value = value;
  if (caret === null) return;
  carets.set(field, caret);
  if (field.ownerDocument.activeElement === field) backToCaret(field);
};

// The caret where it was when the field was left, for Insert.
export function backToCaret(field) {
  if (!carets.has(field)) return;
  field.setSelectionRange(carets.get(field), carets.get(field));
  carets.delete(field);
}

export const vStored = {
  mounted(field, { value }) {
    stored.set(field, value);
    show(field);
    field.addEventListener("focus", () => carets.delete(field));  // the person puts it somewhere themself
    field.addEventListener("change", async () => {
      await nextTick();
      if (!field.validity?.badInput) show(field);
    });
  },
  updated(field, { value, oldValue }) {
    stored.set(field, value);
    if (value !== oldValue) show(field);
  },
};
