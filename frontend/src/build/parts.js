// SPDX-License-Identifier: AGPL-3.0-or-later
// A value joined from several (plan 92) as somebody builds it, as pure rules: {texts, values}, the texts before, between and behind the values.
// The only value has no texts: what stands around it is its last change (operations.js).
import { readParts, withAround, withoutAround } from "./operations.js";

// What a new value begins with
export const NEW = { source: { from: "input", path: [] }, changes: [] };

// What the window opens with for the text of a field; null when it is more than the window can show.
export function startOf(text) {
  return text === "" ? { texts: ["", ""], values: [NEW] } : readParts(text);
}

// The only value with what stands around it as the texts of the whole.
function unwrapped(only) {
  const { changes, before, after } = withoutAround(only.changes);
  return { texts: [before, after], values: [{ ...only, changes }] };
}

// Another value at the end, behind a space.
export function joined(parts, value) {
  const { texts, values } = parts.values.length === 1 ? unwrapped(parts.values[0]) : parts;
  return { texts: [...texts.slice(0, -1), `${texts.at(-1)} `, ""], values: [...values, value] };
}

const PAIRS = { "(": ")", "[": "]", "{": "}", "<": ">", '"': '"', "'": "'", "`": "`", "*": "*", _: "_", "„": "“", "“": "”", "‚": "‘", "‘": "’", "«": "»" };
const isSeparator = (text) => /^[\s,;:.|/\\&+·•–—-]*$/.test(text);
// The comma, the blank… at an end of a text, by which it leads to a value
const [AHEAD, BEHIND] = [/^[\s,;|/\\&+·•–—-]*/, /[\s,;|/\\&+·•–—-]*$/];

// The text in place of a value taken away: brackets around it go, and a comma or a blank between two. No word is lost.
function between(left, right, isFirst, isLast) {
  if (left && right && PAIRS[left.at(-1)] === right[0]) return between(left.slice(0, -1), right.slice(1), isFirst, isLast);
  if (isLast) {
    if (isSeparator(left)) return right;
    return right ? left + right : left.replace(BEHIND, "");
  }
  if (isSeparator(right)) return left;
  if (isFirst) return left + right.replace(AHEAD, "");
  if (isSeparator(left)) return right;
  return left.replace(BEHIND, "") + (BEHIND.exec(left)[0] || AHEAD.exec(right)[0]) + right.replace(AHEAD, "");
}

// Without the value at the place.
export function without({ texts, values }, at) {
  const left = values.filter((_one, place) => place !== at);
  const around = [...texts.slice(0, at), between(texts[at], texts[at + 1], at === 0, at === values.length - 1), ...texts.slice(at + 2)];
  if (left.length > 1) return { texts: around, values: left };
  const [only] = left;
  return { texts: ["", ""], values: [{ ...only, changes: withAround(only.changes, ...around) }] };
}

// The value at the place in the place of its neighbour (`by`: 1 or -1) and the other way round.
export function moved({ texts, values }, at, by) {
  const next = [...values];
  [next[at], next[at + by]] = [next[at + by], next[at]];
  return { texts, values: next };
}
