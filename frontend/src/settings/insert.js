// SPDX-License-Identifier: AGPL-3.0-or-later
// An expression put into a field at a place of its text (Insert, a field dropped from the Input panel; plan 18).

// Whether the place `at` of a JSON being written lies in one of its texts.
export function inText(json, at) {
  let inside = false;
  for (let index = 0; index < at; index += 1) {
    if (json[index] === "\\" && inside) index += 1;
    else if (json[index] === '"') inside = !inside;
  }
  return inside;
}

// `expression` as it goes into a JSON at `at`: the quotes in it escaped, in quotes of its own outside a text. As it is it
// ended the JSON's text, and "This is no valid JSON." took it away again (audit of 24. 12. 2026).
export function asJson(expression, json, at) {
  const written = JSON.stringify(expression);
  return inText(json, at) ? written.slice(1, -1) : written;
}

// `expression` as the Code step's program reads it (nodes/code.py): the item and its files by their names there, an earlier
// step by its first item, as a program has no origin.
export function asCode(expression, mode) {
  const [item, files] = mode === "each" ? ["item", "files"] : ["items[0]", "files[0]"];
  return expression.slice("{{ ".length, -" }}".length).replace(/^json\b/, item).replace(/^binary\b/, files)
    .replace(/^origin(\["(?:[^"\\]|\\.)*"\])/, "steps$1[0]");
}

// Put `text` over what is chosen in the field and tell its component; the caret after it.
export function putInto(field, text) {
  const start = field.selectionStart ?? field.value.length;
  const end = field.selectionEnd ?? field.value.length;
  field.value = `${field.value.slice(0, start)}${text}${field.value.slice(end)}`;
  field.setSelectionRange?.(start + text.length, start + text.length);
  field.dispatchEvent(new Event("input", { bubbles: true }));
}
