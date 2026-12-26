// SPDX-License-Identifier: AGPL-3.0-or-later
// JSON with its whole numbers as they are written. JavaScript keeps about 15 digits, so an id of 17 (Discord, Meta, the
// bigint keys of a database) came back as another one: in the window, in a pin, in a body typed there and sent (audit of
// 24. 12. 2026). One it cannot hold is a LongNumber, shown and written with all its digits. A browser that does not tell
// how a number is written (of before 2025) reads them as it always did; what is typed there says so (longIn).
const TELLS = typeof JSON.rawJSON === "function";
const WHOLE = /^-?\d+$/;
const IN_TEXT = /"[^"\\]*(?:\\[^][^"\\]*)*"|-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?/g; // a text whole, or a number outside of one

export class LongNumber {
  constructor(digits) {
    this.digits = digits;
  }

  toString() {
    return this.digits;
  }

  toJSON() {
    return JSON.rawJSON(this.digits);
  }
}

export function parseExact(text) {
  if (!TELLS || !/\d{16}/.test(text)) return JSON.parse(text);  // nearly every text
  return JSON.parse(text, (_key, value, { source } = {}) => (typeof value === "number" && !Number.isSafeInteger(value)
    && WHOLE.test(source) ? new LongNumber(source) : value));
}

// A copy of a value that is JSON (undefined: null).
export function copyOf(value) {
  return parseExact(JSON.stringify(value ?? null));
}

// Whether a typed JSON holds a whole number this browser would change.
export function changesIn(text, tells = TELLS) {
  return !tells && (text.match(IN_TEXT) || []).some((one) => WHOLE.test(one) && !Number.isSafeInteger(Number(one)));
}
