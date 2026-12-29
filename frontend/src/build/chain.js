// SPDX-License-Identifier: AGPL-3.0-or-later
// A value as the window of plan 91 reads and writes it: what it is made from, then what is done with it, one filter after another:
// {{ json.url | split("/") | last }}. It reads what the window writes, and what people and the import from n8n write for the same
// (methods of JavaScript and of Python, places in brackets, a sum with a number); anything else is null, and stays a text.
//
// A text of several values (plan 92) is pieces: texts and values, {{ json.first }} {{ json.last }} is [value, " ", value].
//
// A value: {source, calls, before, after}; `before` and `after`: the texts around the {{ }}. A source: {from: "text", text}, {from:
// "input" | "variable", path}, {from: "item"} (all of it), {from: "step", step, reader, path} (reader "origin" or "steps": run/schema.js),
// {from: "now"}, or {from: "other", path} (binary.photo.name, workflow.id…); a path is a list of names and places. A call: {name, args,
// named}, an argument a text, a number ({number: as it is written} of more digits than one here holds), true, false, null or a source.
import { QUOTED } from "../settings/expressions.js";

const MOST_LETTERS = 10_000; // as the server takes of a field
const MOST_DEPTH = 40; // of brackets
// a text in quotes, a number, a name, or a sign
const TOKEN = new RegExp(
  String.raw`\s*(?:(${QUOTED})|([0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)|([\p{L}_][\p{L}\p{N}_]*)|(\}\}|[|.()[\]:,=+\-*/~]))`, "uy");
const WORD = /^[A-Za-z_][A-Za-z0-9_]*$/;
const NAMES = { true: true, True: true, false: false, False: false, none: null, None: null };
export const OTHERS = ["binary", "workflow", "execution", "index", "items"]; // what an expression reads besides
const ESCAPES = { n: "\n", t: "\t", r: "\r", b: "\b", f: "\f", v: "\v", a: "\u0007", "\\": "\\", "'": "'", '"': '"', "\n": "" };

class NotRead extends Error {}

// --- pieces --------------------------------------------------------------------------------------------------------------------

const isValue = (piece) => typeof piece !== "string";
const asValue = (text) => ({ source: { from: "text", text }, calls: [] });
const isText = ({ source, calls }) => source.from === "text" && !calls.length;
export const valuesOf = (pieces) => pieces.filter(isValue);

// Texts beside each other are one, and a value that is only a text is one.
function merged(pieces) {
  const made = [];
  for (const one of pieces) {
    const piece = isValue(one) && isText(one) ? one.source.text : one;
    if (isValue(piece) || !made.length || isValue(made.at(-1))) made.push(piece);
    else made.push(made.pop() + piece);
  }
  return made.filter((one) => one !== "");
}

// The value there is, with the texts around it; of a text alone, the text.
function only(pieces) {
  const at = pieces.findIndex(isValue);
  if (at < 0) return { ...asValue(pieces.join("")), before: "", after: "" };
  return { ...pieces[at], before: pieces.slice(0, at).join(""), after: pieces.slice(at + 1).join("") };
}

// The calls, with the texts around their value put there by one more.
const wrapped = (calls, before, after) => (before || after ? [...calls, { name: "wrap", args: [before, after] }] : [...calls]);

// The same as a value by itself.
function alone(given) {
  const pieces = merged(given);
  if (valuesOf(pieces).length > 1) throw new NotRead();
  const { source, calls, before, after } = only(pieces);
  return { source, calls: wrapped(calls, before, after) };
}

// --- texts in quotes -------------------------------------------------------------------------------------------------------

// As the server reads them (Python's escapes); one of an unknown letter keeps its backslash.
function unquoted(written) {
  return written.slice(1, -1).replace(/\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|([^]))/g, (all, two, four, eight, one) => {
    const code = two ?? four ?? eight;
    if (code !== undefined) {
      if (parseInt(code, 16) > 0x10ffff) throw new NotRead();
      return String.fromCodePoint(parseInt(code, 16));
    }
    if (/[0-7N]/.test(one)) throw new NotRead(); // a number in eights, a name of a letter
    return ESCAPES[one] ?? all;
  });
}

// Two braces side by side would end or begin an expression.
function quoted(text) {
  return JSON.stringify(text).replaceAll("{{", "{\\u007b").replaceAll("}}", "}\\u007d");
}

// --- reading ------------------------------------------------------------------------------------------------------------------

// The tokens of the expression that begins at `at`, and where it ends.
function tokensFrom(text, at) {
  const tokens = [];
  TOKEN.lastIndex = at;
  for (let found = TOKEN.exec(text); found; found = TOKEN.exec(text)) {
    const [, string, number, name, sign] = found;
    if (sign === "}}") return { tokens, end: TOKEN.lastIndex };
    if (string !== undefined) tokens.push({ kind: "text", value: unquoted(string) });
    else if (number !== undefined) tokens.push({ kind: "number", written: number, value: Number(number), whole: /^[0-9]+$/.test(number) });
    else tokens.push(name !== undefined ? { kind: "name", value: name } : { kind: sign });
  }
  throw new NotRead();
}

// A number as an argument: an id of eighteen digits would be another one (exact.js).
const MOST_DIGITS = 15;
export function numberOf(written) {
  const digits = written.replace(/e.*$/i, "").replace(/\D/g, "").replace(/^0+/, "");
  return digits.length > MOST_DIGITS ? { number: written } : Number(written);
}

// What a method was given: so many, and none by a name.
function plain({ args, named }, least, most = least) {
  if (args.length < least || args.length > most || named) throw new NotRead();
  return args;
}
// A method as the filter that does the same. `least`: the arguments it needs; `leftOut`: what those after them are when they are left out.
const asFilter = (name, least = 0, ...leftOut) => (given) => {
  const args = plain(given, least, least + leftOut.length);
  return { name, args: [...args, ...leftOut.slice(args.length - least)] };
};
const place = (value) => { if (!Number.isInteger(value)) throw new NotRead(); return value; };
const cut = (given) => ({ name: "cut", args: plain(given, 1, 2).map(place) });
// What a method is as a filter, by JavaScript's name or Python's (not `title`, which has O'Neil where the filter has O'neil)
const METHODS = {
  split: asFilter("split", 1),
  pop: (given) => (given.args.length === 1 && given.args[0] === 0 ? { name: "first", args: [] } : asFilter("last")(given)),
  last: asFilter("last"), shift: asFilter("first"), first: asFilter("first"),
  at: (given) => ({ name: "at", args: plain(given, 1).map(place) }), get: asFilter("at", 1),
  trim: asFilter("trim"), strip: asFilter("trim"), capitalize: asFilter("capitalize"), toString: asFilter("text"),
  toUpperCase: asFilter("upper"), upper: asFilter("upper"), toLowerCase: asFilter("lower"), lower: asFilter("lower"),
  replace: asFilter("replace", 2), replaceAll: asFilter("replace", 2),
  slice: cut,
  substring(given) { // JavaScript takes its two in either order, and what is below zero for zero
    const [start, end] = given.args;
    if (start < 0 || end < 0 || end < start) throw new NotRead();
    return cut(given);
  },
  padStart: asFilter("pad", 1, " "), rjust: asFilter("pad", 1, " "),
  toFixed: asFilter("decimals", 0, 0), join: asFilter("join", 0, ","),
};
const SAME = { count: "length", d: "default" }; // two names of one filter
const isBare = (call, ...names) => names.includes(call?.name) && !call.args.length && !call.named; // one of them, given nothing
const SUMS = { "*": "times", "/": "divided_by", "-": "minus", "+": "plus" };

class Reader {
  constructor(tokens) {
    this.tokens = tokens;
    this.at = 0;
    this.depth = 0;
  }

  // The kind of the token that comes now
  get kind() {
    return this.tokens[this.at]?.kind;
  }

  next(kind, value) {
    const token = this.tokens[this.at];
    if (token?.kind !== kind || (value !== undefined && token.value !== value)) return null;
    this.at += 1;
    return token;
  }

  must(kind) {
    const token = this.next(kind);
    if (!token) throw new NotRead();
    return token;
  }

  // The pieces of an expression; `or 'x'` behind one value
  whole() {
    const pieces = this.pieces();
    if (!this.next("name", "or")) return pieces;
    const made = alone(pieces);
    made.calls.push({ name: "default", args: [this.argument(), true] });
    return [made];
  }

  // a ~ b ~ c, and a + b + c where one of the first two is a text in quotes; else one value, + being a sum
  pieces() {
    const first = this.product();
    const sign = this.kind;
    const joins = sign === "~" || (sign === "+" && (isText(first) || this.tokens[this.at + 1]?.kind === "text"));
    if (!joins) return [this.sum(first)];
    const pieces = [first];
    while (this.next(sign)) pieces.push(this.product());
    // each of them is a text there anyway: `| text` behind it says nothing more, but where nothing stands beside the only one
    const texts = merged(pieces.map(({ source, calls }) => ({ source, calls: isBare(calls.at(-1), "text") ? calls.slice(0, -1) : calls })));
    if (texts.length !== 1 || !isValue(texts[0])) return texts;
    return [{ source: texts[0].source, calls: [...texts[0].calls, { name: "text", args: [] }] }];
  }

  product() {
    const made = this.part();
    while (this.kind === "*" || this.kind === "/") this.reckon(made);
    return made;
  }

  // Behind + and - no * comes: it would come first
  sum(made) {
    while (this.kind === "+" || this.kind === "-") {
      this.reckon(made);
      if (this.kind === "*" || this.kind === "/") throw new NotRead();
    }
    return made;
  }

  reckon(made) {
    const sign = this.kind;
    this.at += 1;
    made.calls.push({ name: SUMS[sign], args: [this.operand(sign)] });
  }

  // A number; a field too, but behind +, which puts texts together as well
  operand(sign) {
    const number = this.next("number");
    if (number) return numberOf(number.written);
    const { source, calls } = this.part();
    if (sign === "+" || source.from === "text" || !calls.every((one) => isBare(one, "number", "amount"))) throw new NotRead();
    return source;
  }

  // What it begins with, what stands right behind it, then its filters
  part() {
    const made = this.root();
    this.behind(made);
    while (this.next("|")) {
      const { value: name } = this.must("name");
      if (this.kind === ".") throw new NotRead(); // a filter of the name "a.b"
      made.calls.push({ name: SAME[name] ?? name, ...(this.next("(") ? this.given() : { args: [] }) });
    }
    return { source: made.source, calls: made.calls };
  }

  // (…), a text, a number or a name
  root() {
    if (this.next("(")) {
      this.depth += 1;
      if (this.depth > MOST_DEPTH) throw new NotRead();
      const made = alone(this.whole());
      this.depth -= 1;
      this.must(")");
      return made;
    }
    const text = this.next("text");
    if (text) return asValue(text.value);
    const number = this.next("number");
    if (number) return { source: { from: "text", text: number.written }, calls: [{ name: "amount", args: [] }] };
    return this.named();
  }

  // `path`: that of its source, where the names and places right behind it go
  named() {
    const source = this.source();
    return { source, calls: [], path: source.path };
  }

  source() {
    const { value: name } = this.must("name");
    if (name === "json") return { from: "input", path: [] };
    if (name === "vars") return { from: "variable", path: [] };
    if (name === "now") return { from: "now" };
    if (OTHERS.includes(name)) return { from: "other", path: [name] };
    if (name !== "origin" && name !== "steps") throw new NotRead();
    this.must("[");
    const step = this.must("text").value;
    this.must("]");
    if (name === "steps") {
      this.must("[");
      if (this.must("number").value !== 0) throw new NotRead();
      this.must("]");
    }
    return { from: "step", step, reader: name, path: [] };
  }

  // .name, .method(…), ["name"], [2], [1:3]
  behind(made) {
    for (;;) {
      const path = made.calls.length ? null : made.path;
      if (this.next(".")) {
        const { value: name } = this.must("name");
        if (this.next("(")) {
          if (!Object.hasOwn(METHODS, name)) throw new NotRead();
          made.calls.push(METHODS[name](this.given()));
        } else if (path) { // `length` too: a field of the name, or how long it is, as the data have it
          path.push(name);
        } else {
          this.computed(made);
          made.calls.push(name === "length" ? { name, args: [] } : { name: "at", args: [name] });
        }
      } else if (this.next("[")) {
        const which = this.between();
        this.must("]");
        if (!path) this.computed(made);
        if (Array.isArray(which)) made.calls.push({ name: "cut", args: which });
        else if (path && !(which < 0)) path.push(which);
        else made.calls.push({ name: "at", args: [which] });
      } else {
        return;
      }
    }
  }

  // A part is taken of what was worked out, never of a text as it is written, nor of the time: now.year is no field
  computed({ source, calls }) {
    if (!source.path && !calls.length) throw new NotRead();
  }

  between() {
    const text = this.next("text");
    if (text) return text.value;
    const start = this.wholeNumber();
    if (!this.next(":")) {
      if (start === null) throw new NotRead();
      return start;
    }
    const end = this.wholeNumber();
    return end === null ? [start ?? 0] : [start ?? 0, end];
  }

  // A number with its minus; null when none comes
  number() {
    const minus = this.next("-");
    if (!minus) return this.next("number");
    const number = this.must("number");
    return { ...number, written: `-${number.written}`, value: -number.value };
  }

  wholeNumber() {
    const number = this.number();
    if (number && !number.whole) throw new NotRead();
    return number && number.value;
  }

  given() {
    const args = [];
    const named = {};
    while (!this.next(")")) {
      if (this.tokens[this.at + 1]?.kind === "=") {
        const { value: name } = this.must("name");
        this.must("=");
        if (Object.hasOwn(named, name)) throw new NotRead();
        named[name] = this.argument();
      } else {
        if (Object.keys(named).length) throw new NotRead();
        args.push(this.argument());
      }
      if (this.kind !== ")") this.must(",");
    }
    return Object.keys(named).length ? { args, named } : { args };
  }

  argument() {
    const text = this.next("text");
    if (text) return text.value;
    const number = this.number();
    if (number) return numberOf(number.written);
    const token = this.tokens[this.at];
    if (token?.kind === "name" && Object.hasOwn(NAMES, token.value)) {
      this.at += 1;
      return NAMES[token.value];
    }
    const made = this.named();
    this.behind(made);
    if (made.calls.length || made.source.path?.length === 0) throw new NotRead();
    return made.source;
  }
}

// A source as the window has it: the whole item has no path; all the variables, or all of a step's item, are none
function settled({ source, calls }) {
  if (source.path?.length !== 0) return { source, calls };
  if (source.from !== "input") throw new NotRead();
  return { source: { from: "item" }, calls };
}

// The texts and the values of a text, in their order; null when one of its {{ }} is more than can be read.
export function readPieces(text) {
  if (typeof text !== "string" || text.length > MOST_LETTERS) return null;
  const [between, within] = [[], []];
  let at = 0;
  try {
    for (let start = text.indexOf("{{"); start >= 0; start = text.indexOf("{{", at)) {
      const { tokens, end } = tokensFrom(text, start + 2);
      const reader = new Reader(tokens);
      const pieces = reader.whole();
      if (reader.at < tokens.length) return null;
      between.push(text.slice(at, start));
      within.push(pieces.map((one) => (isValue(one) ? settled(one) : one)));
      at = end;
    }
  } catch (error) {
    if (error instanceof NotRead) return null;
    throw error;
  }
  if (!within.length) return merged([text]);
  between.push(text.slice(at));
  if (between.some((one) => /\{[%#]/.test(one))) return null; // what the server's templates read
  if (within.length === 1 && !between.join("").trim()) return merged(within[0]); // blanks alone around it are nothing (expressions.py)
  const kept = between.map((one) => one.replace(/\r\n?/g, "\n")); // as a template has them, and its last line end is none
  kept.push(kept.pop().replace(/\n$/, ""));
  return merged(kept.flatMap((one, place) => [one, ...(within[place] ?? [])]));
}

// The only value of a text, with the texts around it; null when there are more.
export function readValue(text) {
  const pieces = readPieces(text);
  return pieces && valuesOf(pieces).length < 2 ? only(pieces) : null;
}

// --- writing ------------------------------------------------------------------------------------------------------------------

function keyText(key) {
  if (typeof key === "number") return `[${key}]`;
  return WORD.test(key) ? `.${key}` : `[${quoted(key)}]`;
}
const pathText = (path) => path.map(keyText).join("");

export function sourceText(source) {
  switch (source.from) {
    case "text": return quoted(source.text);
    case "item": return "json";
    case "input": return `json${pathText(source.path)}`;
    case "variable": return `vars${pathText(source.path)}`;
    case "step": return `${source.reader}[${quoted(source.step)}]${source.reader === "steps" ? "[0]" : ""}${pathText(source.path)}`;
    case "now": return "now";
    default: return source.path[0] + pathText(source.path.slice(1));
  }
}

function argumentText(value) {
  if (typeof value === "string") return quoted(value);
  if (value === null) return "none";
  return typeof value === "object" ? value.number ?? sourceText(value) : String(value);
}

function callText({ name, args = [], named = {} }) {
  const given = [...args.map(argumentText), ...Object.entries(named).map(([key, value]) => `${key}=${argumentText(value)}`)];
  return ` | ${name}${given.length ? `(${given.join(", ")})` : ""}`;
}

const valueText = ({ source, calls }) => `{{ ${sourceText(source)}${calls.map(callText).join("")} }}`;

// Whether a text can stand in a template as it is: braces are read there, a line ends one way, and its last line end is lost.
const stands = (text, isLast) => !/\{[{%#]|\r/.test(text) && !(isLast ? text.endsWith("\n") : text.endsWith("{"));

export function writeValue({ source, calls = [], before = "", after = "" }) {
  if (isText({ source, calls })) {
    const text = before + source.text + after;
    return text.includes("{{") ? valueText(asValue(text)) : text;
  }
  // blanks alone around it are nothing in a template (expressions.py)
  const kept = (before + after).trim() !== "" && stands(before, false) && stands(after, true);
  return kept ? `${before}${valueText({ source, calls })}${after}` : valueText({ source, calls: wrapped(calls, before, after) });
}

export function writePieces(given) {
  const pieces = merged(given);
  if (valuesOf(pieces).length < 2) return writeValue(only(pieces));
  return pieces.map((one, at) => {
    if (isValue(one)) return valueText(one);
    return stands(one, at === pieces.length - 1) ? one : valueText(asValue(one));
  }).join("");
}
