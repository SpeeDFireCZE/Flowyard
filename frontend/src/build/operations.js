// SPDX-License-Identifier: AGPL-3.0-or-later
// The changes the window of a value offers (plan 91), as data: each with its settings, the filters that make it (chain.js) and how it is
// read back from them. operations.cases.json holds what each writes and what the server makes of it, for both test suites.
import { numberOf, readPieces, readValue, valuesOf, writePieces, writeValue } from "./chain.js";

export const GROUPS = [["text", "Text"], ["number", "Numbers and dates"], ["list", "Lists"], ["other", "Other#a group of changes"]];
const SIGNS = [[",", "comma"], [";", "semicolon"], [" ", "space"], ["\n", "new line"], ["\t", "tab#a character"], ["/", "/"], ["-", "-"],
  [".", "."], [":", ":"], ["@", "@"], ["|", "|"]];
const PLACES = [["first", "the first"], ["last", "the last"], ["nth", "by position"]];
const FOUND = ["number", "email", "url"];
const PLAIN_NUMBER = /^[+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)$/;
const UNSURE = /^[+-]?[1-9]\d{0,2},\d{3}$/; // more than a thousand to some, more than one to others (engine/numbers.py)

const call = (name, ...args) => ({ name, args });
const whole = (text) => (/^[+-]?\d{1,6}$/.test(String(text).trim()) ? Number(text) : null);
const areTexts = (...values) => values.every((one) => typeof one === "string");

// The arguments of a call of the filter `name` by their places, those given by a name among them; null when it is another filter, or has
// others (`?? [null]` where they may be left out: a null is not taken for one that is).
function given(one, name, ...params) {
  if (one?.name !== name) return null;
  const { args, named = {} } = one;
  if (args.length > params.length || Object.keys(named).some((param) => params.indexOf(param) < args.length)) return null;
  return params.map((param, at) => (at < args.length ? args[at] : named[param]));
}
// `read` of a change that is one call of the name with nothing given
const alone = (name) => ([first]) => (given(first, name) ? [{}, 1] : null);
// Whether it is that very call
const isCall = (one, name, ...args) => one?.name === name && !one.named && one.args.length === args.length && args.every((arg, at) => arg === one.args[at]);

// The element by its number: 1 is the first, -1 the last.
function placed(take, place) {
  const which = whole(place);
  if (take === "first") return call("first");
  if (take === "last" || which === -1) return call("last");
  return call("at", which > 0 ? which - 1 : which);
}
function takenBy(one) {
  if (given(one, "first")) return { take: "first" };
  if (given(one, "last")) return { take: "last" };
  const [which] = given(one, "at", "which") ?? [];
  if (!Number.isInteger(which)) return null;
  return which === -1 ? { take: "last" } : { take: "nth", place: String(which < 0 ? which : which + 1) };
}

// --- what is wrong with a setting: a message, or null ---------------------------------------------------------------------------

const filled = (message) => (text) => (text === "" ? message : null);
const within = (least, most, message) => (text) => {
  const number = whole(text);
  return number !== null && number >= least && number <= most ? null : message;
};
export function operandProblem({ kind, text, source }) {
  if (kind === "field") return source.from === "now" || source.path.length ? null : "Choose a field.";
  if (kind !== "number") return null;
  if (UNSURE.test(text.trim())) return "A comma before three digits is unclear: write 1250 or 1.25.";
  return PLAIN_NUMBER.test(text.trim()) ? null : "This is no number.";
}

// `signed`: it may be below zero
const PLACE = { name: "place", kind: "whole", signed: true, label: "Position (negative: from the end)", default: "2",
  shown: ({ take }) => take === "nth", check: (text) => (whole(text) ? null : "Enter a whole number other than 0.") };
const COUNT = { kind: "whole", check: within(1, Infinity, "Enter a whole number, 1 or more.") };
const PLACES_AFTER = { name: "places", kind: "whole", label: "Decimal places", check: within(0, 20, "Enter a whole number from 0 to 20.") };

// A value beside a number or a text, which may be another field: {kind: "text" | "number" | "field", text, source}
const operand = (kinds) => ({ kind: "operand", kinds, check: operandProblem });
// A number somebody typed as an expression has it: 0.5 for ",5", 7 for "+007"
function typedNumber(text) {
  const [, minus, digits] = /^(-?)0*(.*)$/.exec(text.trim().replace(",", ".").replace("+", ""));
  return numberOf(minus + (/^\d/.test(digits) ? digits : `0${digits}`));
}
function asArgument({ kind, text, source }) {
  if (kind === "field") return source;
  return kind === "number" ? typedNumber(text) : text;
}
function asOperand(value) {
  if (typeof value === "number") return { kind: "number", text: String(value) };
  if (typeof value === "string") return { kind: "text", text: value };
  if (value?.number) return { kind: "number", text: value.number };
  return value && typeof value === "object" ? { kind: "field", source: value } : null;
}

// --- the changes ----------------------------------------------------------------------------------------------------------------

// `calls(settings)`: the filters it writes. `read(calls)`: [its settings, how many of the calls are its own], or null.
// `texts`: its filter takes a text alone: what may be anything else goes through `text` first. `sure`: whether it gives a text, whatever it
// is given (yes unless said otherwise), or from its settings and whether that was so before it. `alone`: a setting nobody sees, of one that
// is written with fewer filters than the window writes: it stays so.
export const OPERATIONS = [
  { id: "split", group: "text", label: "Split and take a part", example: ["files/a.pdf", "a.pdf"], sure: ({ take }) => take !== "all",
    settings: [
      { name: "by", kind: "text", label: "Split by", default: ",", offered: SIGNS, check: filled("Enter what to split the text by.") },
      { name: "take", kind: "choice", label: "Take", default: "last", choices: [...PLACES, ["all", "all parts, as a list"]] },
      PLACE],
    calls: ({ by, take, place }) => [call("split", by), ...(take === "all" ? [] : [placed(take, place)])],
    read([first, second]) {
      const [by] = given(first, "split", "by") ?? [];
      if (!areTexts(by) || !by) return null;
      const taken = takenBy(second);
      return taken ? [{ by, ...taken }, 2] : [{ by, take: "all" }, 1];
    } },
  { id: "replace", group: "text", label: "Replace", example: ["2026/125", "2026-125"], texts: true,
    settings: [
      { name: "old", kind: "text", label: "Find", default: "", offered: SIGNS, check: filled("Enter what to find.") },
      { name: "new", kind: "text", label: "Replace with", default: "" }],
    calls: (settings) => [call("replace", settings.old, settings.new)],
    read([first]) {
      const [old, put] = given(first, "replace", "old", "new") ?? [];
      return areTexts(old, put) && old ? [{ old, new: put }, 1] : null;
    } },
  { id: "trim", group: "text", label: "Trim spaces", example: ["  Ada ", "Ada"], texts: true, settings: [],
    calls: () => [call("trim")], read: alone("trim") },
  { id: "case", group: "text", label: "Change case", example: ["Ada", "ADA"], texts: true,
    settings: [
      { name: "how", kind: "choice", label: "Write as", default: "upper", choices: [["upper", "UPPERCASE"], ["lower", "lowercase"],
        ["capitalize", "First letter capital"], ["title", "Every Word Capitalized"]] }],
    calls: ({ how }) => [call(how)],
    read([first]) {
      const how = ["upper", "lower", "capitalize", "title"].find((name) => given(first, name));
      return how ? [{ how }, 1] : null;
    } },
  { id: "cut", group: "text", label: "Take some characters", example: ["2026-12-28", "2026"], sure: (_settings, before) => before,
    settings: [
      { name: "how", kind: "choice", label: "Take", default: "first", choices: [["first", "the first"], ["last", "the last"],
        ["but_first", "all but the first"], ["but_last", "all but the last"], ["range", "a range"]] },
      { name: "count", label: "How many", default: "4", shown: ({ how }) => how !== "range", ...COUNT },
      { name: "start", label: "From", default: "1", shown: ({ how }) => how === "range", ...COUNT },
      { name: "end", label: "To", default: "4", shown: ({ how }) => how === "range", kind: "whole",
        check: (text, { start }) => (whole(text) >= (whole(start) || 1) ? null : "The end is before the start.") }],
    calls({ how, count, start, end }) {
      const many = whole(count);
      const ways = { first: [0, many], last: [-many], but_first: [many], but_last: [0, -many], range: [whole(start) - 1, whole(end)] };
      return [call("cut", ...ways[how])];
    },
    read([first]) {
      const [start = 0, end] = given(first, "cut", "start", "end") ?? [null];
      if (!Number.isInteger(start) || (end !== undefined && !Number.isInteger(end))) return null;
      if (end === undefined) return start ? [{ how: start < 0 ? "last" : "but_first", count: String(Math.abs(start)) }, 1] : null;
      if (start === 0 && end) return [{ how: end < 0 ? "but_last" : "first", count: String(Math.abs(end)) }, 1];
      return start > 0 && end > start ? [{ how: "range", start: String(start + 1), end: String(end) }, 1] : null;
    } },
  { id: "extract", group: "text", label: "Find in the text", example: ["No. 125 / Ada", "125"],
    settings: [
      { name: "what", kind: "choice", label: "What", default: "number", choices: [["number", "the first number"],
        ["email", "an email address"], ["url", "a web address"], ["pattern", "a match of a pattern"]] },
      { name: "pattern", kind: "text", label: "Regular expression", default: "", shown: ({ what }) => what === "pattern",
        check: filled("Enter the pattern.") }],
    calls: ({ what, pattern }) => [call("extract", what === "pattern" ? pattern : what)],
    read([first]) {
      const [what] = given(first, "extract", "pattern") ?? [];
      if (!areTexts(what) || !what) return null;
      return [FOUND.includes(what) ? { what } : { what: "pattern", pattern: what }, 1];
    } },
  { id: "wrap", group: "text", label: "Add text before or after", example: ["125", "No. 125"],
    settings: [
      { name: "before", kind: "text", label: "Before", default: "" },
      { name: "after", kind: "text", label: "After", default: "" }],
    calls: ({ before, after }) => [call("wrap", before, after)],
    read([first]) {
      const [before = "", after = ""] = given(first, "wrap", "before", "after") ?? [null];
      return areTexts(before, after) ? [{ before, after }, 1] : null;
    } },
  { id: "pad", group: "text", label: "Pad to a length", example: ["7", "0007"],
    settings: [
      { name: "length", label: "Length", default: "4", kind: "whole", check: within(1, 1000, "Enter a whole number from 1 to 1000.") },
      { name: "sign", kind: "text", label: "Pad with", default: "0", short: true,
        check: (text) => ([...text].length === 1 ? null : "Pad with a single character.") }],
    calls: ({ length, sign }) => [sign === "0" ? call("pad", whole(length)) : call("pad", whole(length), sign)],
    read([first]) {
      const [length, sign = "0"] = given(first, "pad", "length", "sign") ?? [];
      return Number.isInteger(length) && length > 0 && areTexts(sign) ? [{ length: String(length), sign }, 1] : null;
    } },
  { id: "shorten", group: "text", label: "Shorten", example: ["A long text", "A long…"], texts: true,
    settings: [{ name: "length", label: "Characters at most", default: "100", ...COUNT }],
    calls: ({ length }) => [call("truncate", whole(length), true, "…", 0)],
    read([first]) {
      const [length, inside, end, more] = given(first, "truncate", "length", "killwords", "end", "leeway") ?? [];
      if (inside !== true || end !== "…" || more !== 0) return null;
      return Number.isInteger(length) && length > 0 ? [{ length: String(length) }, 1] : null;
    } },
  { id: "striptags", group: "text", label: "Remove HTML", example: ["<b>Ada</b>", "Ada"], texts: true, settings: [],
    calls: () => [call("striptags")], read: alone("striptags") },

  { id: "amount", group: "number", label: "Convert to a number", example: ["1 250,50", "1250.5"], sure: false, settings: [],
    calls: () => [call("amount")], read: (calls) => alone("amount")(calls) ?? alone("number")(calls) },
  { id: "reckon", group: "number", label: "Calculate", example: ["100", "121"], sure: false,
    settings: [
      { name: "sign", kind: "choice", label: "What", default: "times",
        choices: [["plus", "+ add"], ["minus", "− subtract"], ["times", "× multiply by"], ["divided_by", "÷ divide by"]] },
      { name: "other", label: "Number", default: { kind: "number", text: "1" }, ...operand(["number", "field"]) }],
    calls: ({ sign, other }) => [call(sign, asArgument(other))],
    read([first]) {
      const [value] = (["plus", "minus", "times", "divided_by"].includes(first.name) && given(first, first.name, "other")) || [];
      const other = areTexts(value) && PLAIN_NUMBER.test(value.trim()) ? { kind: "number", text: value.trim() } : asOperand(value);
      return other && other.kind !== "text" ? [{ sign: first.name, other }, 1] : null;
    } },
  { id: "rounded", group: "number", label: "Round", example: ["3.14159", "3.14"], sure: false,
    settings: [
      { ...PLACES_AFTER, default: "0" },
      { name: "way", kind: "choice", label: "How", default: "", choices: [["", "to the nearest"], ["up", "up"], ["down", "down"]] }],
    calls({ places, way }) {
      if (way) return [call("rounded", whole(places), way)];
      return [whole(places) ? call("rounded", whole(places)) : call("rounded")];
    },
    read([first]) {
      const [places = 0, way = ""] = given(first, "rounded", "places", "way") ?? [null];
      return Number.isInteger(places) && places >= 0 && ["", "up", "down"].includes(way) ? [{ places: String(places), way }, 1] : null;
    } },
  { id: "decimals", group: "number", label: "Format with decimals", example: ["12.5", "12.50"],
    settings: [
      { ...PLACES_AFTER, default: "2" },
      { name: "mark", kind: "choice", label: "Decimal mark", default: ".", choices: [[".", "a point: 12.50"], [",", "a comma: 12,50"]] }],
    // rounded first: `decimals` alone is JavaScript's toFixed, which makes 7.25 of 7.255
    calls: ({ places, mark, alone: bare }) => [...(bare ? [] : [call("rounded", whole(places))]), call("decimals", whole(places)),
      ...(mark === "," ? [call("replace", ".", ",")] : [])],
    read(calls) {
      const [first, second] = calls;
      const [to, way] = given(first, "rounded", "places", "way") ?? [];
      const at = Number.isInteger(to) && !way && isCall(second, "decimals", to) ? 1 : 0;
      const [places = 0] = given(calls[at], "decimals", "places") ?? [null];
      if (!Number.isInteger(places) || places < 0) return null;
      const comma = isCall(calls[at + 1], "replace", ".", ",");
      return [{ places: String(places), mark: comma ? "," : ".", ...(at ? {} : { alone: true }) }, at + (comma ? 2 : 1)];
    } },
  { id: "date", group: "number", label: "Format a date", example: ["2026-12-28", "28.12.2026"],
    settings: [
      { name: "pattern", kind: "text", label: "Written as", default: "DD.MM.YYYY", offered: "patterns" },
      { name: "zone", kind: "text", label: "Time zone", default: "UTC", offered: "zones" },
      { name: "written_as", kind: "text", label: "Its current format", default: "", offered: "patterns",
        hint: "Empty: an ISO date, an email date and seconds since 1970 are recognized automatically." }],
    calls({ pattern, zone, written_as: now }) {
      const made = zone && zone !== "UTC" ? call("date", pattern, zone) : call("date", pattern);
      return [now ? { ...made, named: { written_as: now } } : made];
    },
    read([first]) {
      const [pattern = "", zone = "UTC", now = ""] = given(first, "date", "pattern", "zone", "written_as") ?? [null];
      return areTexts(pattern, zone, now) ? [{ pattern, zone, written_as: now }, 1] : null;
    } },

  { id: "item", group: "list", label: "Pick an element", example: ["[a, b, c]", "c"], sure: false,
    settings: [{ name: "take", kind: "choice", label: "Take", default: "first", choices: PLACES }, PLACE],
    calls: ({ take, place }) => [placed(take, place)],
    read([first]) {
      const taken = takenBy(first);
      return taken && [taken, 1];
    } },
  { id: "pluck", group: "list", label: "Pick a field from each element", example: ["[{id: 1}, {id: 2}]", "[1, 2]"], sure: false,
    settings: [{ name: "field", kind: "text", label: "Field", default: "", offered: "fields", check: filled("Enter the name of the field.") }],
    calls: ({ field }) => [call("pluck", field)],
    read([first]) {
      const [field] = given(first, "pluck", "name") ?? [];
      return areTexts(field) && field ? [{ field }, 1] : null;
    } },
  { id: "join", group: "list", label: "Join into text", example: ["[a, b]", "a, b"],
    settings: [{ name: "by", kind: "text", label: "Put in between", default: ", ", offered: SIGNS }],
    calls: ({ by }) => [call("map", "text"), call("join", by)],
    read(calls) {
      const at = isCall(calls[0], "map", "text") ? 1 : 0;
      const [by = ""] = given(calls[at], "join", "d") ?? [null];
      return areTexts(by) ? [{ by }, at + 1] : null;
    } },
  { id: "count", group: "list", label: "Count", example: ["[a, b, c]", "3"], sure: false, settings: [],
    calls: () => [call("length")], read: alone("length") },
  { id: "sort", group: "list", label: "Sort", example: ["[3, 1, 2]", "[1, 2, 3]"], sure: false,
    settings: [
      { name: "way", kind: "choice", label: "Order", default: "up", choices: [["up", "smallest first"], ["down", "largest first"]] },
      { name: "field", kind: "text", label: "By field", default: "", offered: "fields", hint: "Empty: by the elements themselves." }],
    calls: ({ way, field }) => [{ ...(field ? call("ordered", field) : call("ordered")), ...(way === "down" && { named: { reverse: true } }) }],
    read([first]) {
      const [field = "", reverse = false] = given(first, "ordered", "field", "reverse") ?? [null];
      return typeof reverse === "boolean" && areTexts(field) ? [{ way: reverse ? "down" : "up", field }, 1] : null;
    } },
  { id: "unique", group: "list", label: "Remove duplicates", example: ["[a, b, a]", "[a, b]"], sure: false,
    settings: [{ name: "field", kind: "text", label: "By field", default: "", offered: "fields", hint: "Empty: by the elements themselves." }],
    calls: ({ field }) => [field ? call("distinct", field) : call("distinct")],
    read([first]) {
      const [field = ""] = given(first, "distinct", "field") ?? [null];
      return areTexts(field) ? [{ field }, 1] : null;
    } },

  { id: "if_empty", group: "other", label: "If empty, use", example: ["", "?"],
    sure: ({ other }, before) => before && other.kind !== "field",
    settings: [
      { name: "other", label: "Use", default: { kind: "text", text: "" }, ...operand(["text", "number", "field"]) },
      { name: "empty", kind: "choice", label: "Counts as empty", default: "", choices: [["", "nothing and empty text"], ["zero", "also 0 and no"],
        ["missing", "only a missing field"]] }],
    // Jinja's `default` takes 0 and no for empty with its second word, without it only what is not there
    calls: ({ other, empty }) => [{ "": call("if_empty", asArgument(other)), zero: call("default", asArgument(other), true),
      missing: call("default", asArgument(other)) }[empty]],
    read([first]) {
      const [ours] = given(first, "if_empty", "other") ?? [];
      const [theirs, also = false] = given(first, "default", "default_value", "boolean") ?? [];
      const other = asOperand(ours ?? theirs);
      if (!other || typeof also !== "boolean") return null;
      return [{ other, empty: first.name === "if_empty" ? "" : also ? "zero" : "missing" }, 1];
    } },
  { id: "field", group: "other", label: "Pick a field", example: ["{id: 5}", "5"], sure: false,
    settings: [{ name: "field", kind: "text", label: "Field", default: "", offered: "fields", check: filled("Enter the name of the field.") }],
    calls: ({ field }) => [call("at", field)],
    read([first]) {
      const [field] = given(first, "at", "which") ?? [];
      return areTexts(field) && field ? [{ field }, 1] : null;
    } },
  { id: "text", group: "other", label: "Convert to text", example: ["5", "5"], settings: [],
    calls: () => [call("text")], read: alone("text") },
  { id: "fromjson", group: "other", label: "Parse JSON", example: ['{"id":5}', "{id: 5}"], sure: false, settings: [],
    calls: () => [call("fromjson")], read: alone("fromjson") },
  { id: "stringify", group: "other", label: "Convert to JSON", example: ["{id: 5}", '{"id":5}'], settings: [],
    calls: () => [call("stringify")], read: alone("stringify") },
  { id: "urlencode", group: "other", label: "Encode for a URL", example: ["a b&c", "a%20b%26c"], texts: true, settings: [],
    calls: ({ alone: bare }) => [call("urlencode"), ...(bare ? [] : [call("replace", "/", "%2F")])],
    read([first, second]) {
      if (!given(first, "urlencode")) return null;
      return isCall(second, "replace", "/", "%2F") ? [{}, 2] : [{ alone: true }, 1];
    } },
];
const BY_ID = new Map(OPERATIONS.map((one) => [one.id, one]));
export const operation = (id) => BY_ID.get(id);

// What a new change of the kind starts with; `defaults`: other ones by a setting's name (the time zone of the browser).
export function emptyOf(id, defaults = {}) {
  return { id, settings: Object.fromEntries(operation(id).settings.map((one) => [one.name, defaults[one.name] ?? one.default])) };
}
export const shownSettings = ({ id, settings }) => operation(id).settings.filter((one) => !one.shown || one.shown(settings));
// {setting: message} of what is wrong with it.
export function problemsOf(change) {
  const said = shownSettings(change).map((one) => [one.name, one.check?.(change.settings[one.name], change.settings)]);
  return Object.fromEntries(said.filter(([, message]) => message));
}

// The groups in the order for a value of the kind (the preview's word): the one that fits it goes first.
export function groupsFor(kind) {
  const first = { number: "number", list: "list", object: "other", empty: "other" }[kind] || "text";
  return [...GROUPS].sort((one, other) => Number(other[0] === first) - Number(one[0] === first));
}

// --- the whole value: {source, changes: [{id, settings}]} -----------------------------------------------------------------------

const sureOf = (source) => source.from === "text";
const sureAfter = ({ id, settings }, before) => {
  const { sure = true } = operation(id);
  return typeof sure === "function" ? sure(settings, before) : sure;
};

function changesOf({ source, calls }) {
  const changes = [];
  let sure = sureOf(source);
  let rest = calls;
  while (rest.length) {
    let found = readChange(rest);
    if (found?.change.id === "text" && !sure) { // in front of a filter that takes a text it is no change of its own
      const next = readChange(rest.slice(1));
      if (next && operation(next.change.id).texts) found = { ...next, taken: next.taken + 1 };
    }
    if (!found) return null;
    changes.push(found.change);
    sure = sureAfter(found.change, sure);
    rest = rest.slice(found.taken);
  }
  return changes;
}

// The change that takes the most of the calls: `rounded(2) | decimals(2)` is one.
function readChange(calls) {
  let best = null;
  if (!calls.length) return best;
  for (const one of OPERATIONS) {
    const [settings, taken] = one.read(calls) ?? [null, 0];
    if (taken > (best?.taken ?? 0)) best = { change: { id: one.id, settings: { ...emptyOf(one.id).settings, ...settings } }, taken };
  }
  return best;
}

// Texts around the {{ }} of a value are its last change: put among the changes, and taken from them again.
export const withAround = (changes, before, after) => (before || after ? [...changes, { id: "wrap", settings: { before, after } }] : changes);
export function withoutAround(changes) {
  const last = changes.at(-1);
  return last?.id === "wrap" ? { changes: changes.slice(0, -1), ...last.settings } : { changes, before: "", after: "" };
}

// What the text of a field says, or null when it is more than the window can show.
export function readBuild(text) {
  const value = readValue(text);
  const changes = value && changesOf(value);
  return changes && { source: value.source, changes: withAround(changes, value.before, value.after) };
}

function callsOf({ source, changes }) {
  const calls = [];
  let sure = sureOf(source);
  for (const change of changes) {
    const one = operation(change.id);
    if (one.texts && !sure) calls.push(call("text"));
    calls.push(...one.calls(change.settings));
    sure = sureAfter(change, sure);
  }
  return calls;
}

export function writeBuild({ source, changes }) {
  const { changes: rest, before, after } = withoutAround(changes);
  return writeValue({ source, calls: callsOf({ source, changes: rest }), before, after });
}

// --- a value joined from several (plan 92): {texts, values}: the texts before, between and behind the values, each a value of its own ---

export const MOST_VALUES = 20;

export function readParts(text) {
  const only = readBuild(text); // what stands around it is among its changes
  if (only) return { texts: ["", ""], values: [only] };
  const pieces = readPieces(text);
  if (!pieces || valuesOf(pieces).length > MOST_VALUES) return null;
  const [texts, values] = [[""], []];
  for (const piece of pieces) {
    if (typeof piece === "string") texts[values.length] = piece;
    else {
      const changes = changesOf(piece);
      if (!changes) return null;
      values.push({ source: piece.source, changes });
      texts.push("");
    }
  }
  return { texts, values };
}

export function writeParts({ texts, values }) {
  if (values.length === 1) return writeBuild(values[0]);
  return writePieces([texts[0], ...values.flatMap((one, at) => [{ source: one.source, calls: callsOf(one) }, texts[at + 1]])]);
}
