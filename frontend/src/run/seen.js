// SPDX-License-Identifier: AGPL-3.0-or-later
// A value of a run's data as it is, for a person to read: what a stranger sends may hold characters that turn the
// direction of the text or that nobody sees, and "CZ65 1234 5678" read "CZ65 8765 4321" (audit of 24. 12. 2026). They
// are written out; what joins the parts of an emoji or of letters of other scripts stays.
const HIDDEN = /[\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g;
const joins = (one, before, after) => "\u200c\u200d".includes(one) && before > "\x7f" && after > "\x7f";

export function seen(text) {
  return String(text).replace(HIDDEN, (one, at, whole) => (joins(one, whole[at - 1], whole[at + 1]) ? one
    : `‹U+${one.codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}›`));
}
