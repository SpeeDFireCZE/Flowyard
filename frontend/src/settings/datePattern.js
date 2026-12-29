// SPDX-License-Identifier: AGPL-3.0-or-later
// The sample under Date and time's pattern (plan 64): now written in the pattern, in the step's time zone, as the
// server writes it (flowyard/engine/dates.py) — datePattern.cases.json holds the cases both test suites read.
const TOKENS = { YYYY: "year", MM: "month", DD: "day", HH: "hour", mm: "minute", ss: "second" };

function partsIn(date, zone) {
  const options = { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    second: "2-digit", hourCycle: "h23" };
  let format;
  try {
    format = new Intl.DateTimeFormat("en-GB", { ...options, timeZone: zone || "UTC" });
  } catch {
    format = new Intl.DateTimeFormat("en-GB", { ...options, timeZone: "UTC" });  // an unknown zone: as UTC
  }
  return Object.fromEntries(format.formatToParts(date).map((part) => [part.type, part.value]));
}

// The pattern written for `date` in `zone`; null for an empty pattern or one with an expression (no sample).
export function patternSample(pattern, date, zone) {
  const text = String(pattern ?? "");
  if (!text.trim() || text.includes("{{")) return null;
  const parts = partsIn(date, zone);
  return text.replace(/YYYY|MM|DD|HH|mm|ss/g, (token) => parts[TOKENS[token]]);
}
