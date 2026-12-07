// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's texts (design of the editor, E5): by their English key, in the reader's language
// from /editor-texts.json (Flowyard's own dictionaries, web/editor_texts.py). A key may carry a
// context after "#", which the English text leaves out.
let table = {};
let rules = new Intl.PluralRules("en");
let pageLanguage = "en";

// The page's language (dates and numbers are written as it writes them).
export function language() {
  return pageLanguage;
}

export async function loadTexts(url) {
  const answer = await fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } });
  setTexts(answer.ok ? await answer.json() : {}, document.documentElement.lang || "en");
}

// The table and the language whose plural rules pick the form of a count (tests set them too).
export function setTexts(texts, code) {
  table = texts;
  try {
    rules = new Intl.PluralRules(code);
    pageLanguage = code;
  } catch {
    rules = new Intl.PluralRules("en");
    pageLanguage = "en";
  }
}

function fill(text, values) {
  let filled = text;
  for (const [name, value] of Object.entries(values)) {
    filled = filled.replaceAll(`{${name}}`, () => String(value)); // a function: "$&" in a value stays itself
  }
  return filled;
}

export function t(key, values = {}) {
  return fill(table[key] ?? key.split("#")[0], values);
}

// A text with a count (plan 16, Task 1): the form of the page's language for the number, as the
// server's "<key>_<form>" (web/editor_texts.py EDITOR_PLURALS); {count} is the number.
export function tn(key, count, values = {}) {
  const form = rules.select(count);
  const text = table[`${key}_${form}`] ?? table[`${key}_other`] ?? key.split("#")[0];
  return fill(text, { ...values, count }); // the chosen text as it is: a # in it stays (review of plan 16, M8)
}
