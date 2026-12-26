// SPDX-License-Identifier: AGPL-3.0-or-later
// The {{ }} of a step's field: marked in colour (the owner, 4. 12.; plan 43), and read for the steps they name
// (stepNames.js). The text in plain parts and expression parts; an expression not closed yet runs to the end of the text.
export const QUOTED = String.raw`"[^"\\]*(?:\\[^][^"\\]*)*"|'[^'\\]*(?:\\[^][^'\\]*)*'`;  // a text in quotes, whole
const PIECE = new RegExp(String.raw`${QUOTED}|\{\{|\}\}|[()[\]{}"']`, "g");
const PLAINLY = /\{\{[^]*?(?:\}\}|$)/g;

// Where the expression begun at `start` ends, as the server's template language reads it: a }} in a text or in brackets
// ends none. -1: it cannot be read so.
function endOf(text, start) {
  let depth = 0;
  PIECE.lastIndex = start + 2;
  for (let found = PIECE.exec(text); found; found = PIECE.exec(text)) {
    const [piece] = found;
    if (piece === "}}" && depth === 0) return PIECE.lastIndex;
    if (piece === "{{" || piece === '"' || piece === "'") return -1;
    if ("([{".includes(piece)) depth += 1;
    else if (piece === "}}" || ")]}".includes(piece)) {
      if (depth === 0) return -1;
      depth -= 1;
      if (piece === "}}") PIECE.lastIndex -= 1;  // its second brace is looked at by itself
    }
  }
  return -1;
}

// [[start, end], …]; a text in which one expression cannot be read is taken apart at every }}, as the server does then.
function expressionsIn(text) {
  const found = [];
  for (let start = text.indexOf("{{"); start >= 0; start = text.indexOf("{{", found.at(-1)[1])) {
    const end = endOf(text, start);
    if (end < 0) return [...text.matchAll(PLAINLY)].map((match) => [match.index, match.index + match[0].length]);
    found.push([start, end]);
  }
  return found;
}

export function hasExpression(text) {
  return typeof text === "string" && text.includes("{{");
}

export function parts(text) {
  const source = String(text || "");
  const found = [];
  let from = 0;
  for (const [start, end] of expressionsIn(source)) {
    if (start > from) found.push({ text: source.slice(from, start), expr: false });
    found.push({ text: source.slice(start, end), expr: true });
    from = end;
  }
  if (from < source.length) found.push({ text: source.slice(from), expr: false });
  return found;
}
