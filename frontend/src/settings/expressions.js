// SPDX-License-Identifier: AGPL-3.0-or-later
// The {{ }} of a step's field marked in colour (the owner, 4. 12.; plan 43): the field's text in plain parts and
// expression parts; an expression not closed yet runs to the end of the text.
const EXPRESSION = /\{\{[\s\S]*?(?:\}\}|$)/g;

export function hasExpression(text) {
  return typeof text === "string" && text.includes("{{");
}

export function parts(text) {
  const source = String(text || "");
  const found = [];
  let from = 0;
  for (const match of source.matchAll(EXPRESSION)) {
    if (!match[0]) break;
    if (match.index > from) found.push({ text: source.slice(from, match.index), expr: false });
    found.push({ text: match[0], expr: true });
    from = match.index + match[0].length;
  }
  if (from < source.length) found.push({ text: source.slice(from), expr: false });
  return found;
}
