// SPDX-License-Identifier: AGPL-3.0-or-later
// The sample under Date and time's pattern (plan 64): now written in the pattern, in the step's time zone, as the
// server writes it (flowyard/nodes/data.py: the tokens turned into strftime's directives one after another, then
// formatted) — datePattern.cases.json holds the cases both test suites read.
const TOKENS = [["YYYY", "%Y"], ["MM", "%m"], ["DD", "%d"], ["HH", "%H"], ["mm", "%M"], ["ss", "%S"]];
const PARTS = { Y: "year", m: "month", d: "day", H: "hour", M: "minute", S: "second" };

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
  let directives = text.replaceAll("%", "%%");
  for (const [token, directive] of TOKENS) directives = directives.replaceAll(token, directive);
  const parts = partsIn(date, zone);
  return directives.replace(/%(.)/g, (whole, letter) => {
    if (letter === "%") return "%";
    return PARTS[letter] ? parts[PARTS[letter]] : whole;
  });
}
