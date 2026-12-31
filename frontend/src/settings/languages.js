// SPDX-License-Identifier: AGPL-3.0-or-later
// How Insert writes a value into a text of a language of its own ("holds" of its parameter, nodes/base.py; plan 95): a command, a query, an
// address. The text is read from its beginning, for an apostrophe in a comment opens no quotes, and in "$( )" a command begins again. Where a value
// would be read as a part of the program, or nobody can tell, nothing is written (null) and the window says so.
import { parts } from "./expressions.js";
import { isBetweenQuotes, isJson, placeIn } from "./shell.js";
import { VARIABLE, hasOpenEscape } from "./shellWords.js";

const through = (expression, filters) => expression.replace(/ }}$/, ` | ${filters} }}`);
export const untrimmed = (expression) => expression.replace(/ \| trim }}$/, " }}");

// The text with what `standIn` gives, as long as that was, in place of each of its {{ }}
const replaced = (text, standIn) => parts(text).map((one) => (one.expr ? standIn(one.text) : one.text)).join("");
// A letter for each sign of them: their quotes and signs are the expressions' own.
const withoutExpressions = (text) => replaced(text, (expression) => "x".repeat(expression.length));
// To a shell each is a variable: what it gives may be any command, and nothing at all, but for one in quotes of its own, which is a word in any case.
const asVariables = (text) => replaced(text, (expression) => {
  const isWord = /\|\s*shell_quote\s*\}\}$/.test(expression);
  return (isWord ? "x$" : "$").padEnd(expression.length, "x");
});
// Whether a value between these stands in quotes of a language that the text has in it: host = '¦', @b="¦". An apostrophe within a word opens none.
function isQuotedWithin(head, tail) {
  const [left, right] = [head, tail].map((one) => one.replace(/(\p{L})'(?=\p{L})/gu, "$1"));
  return isBetweenQuotes(left, right);
}
// {# … #} the engine leaves out, quotes and all, and {% %} it refuses (engine/expressions.py)
const hasTags = (text) => /\{%|(?:^|[^$])\{#[^]*#\}/.test(withoutExpressions(text));

// --- a command of a shell ----------------------------------------------------------------------------------------------------------------------

const BEHIND_A_VARIABLE = new RegExp(`${VARIABLE}:?$`); // $x and _y would be $x_y
const BEFORE_A_FILE = /^&?[<>]/; // a 2 there would say what goes into it, 2>file
// One word, whatever is in it: quotes that are open are closed before it and opened behind it, as a shell joins them. A value of letters alone has no
// quotes of its own (the filter shell_quote): where none are open, "" keeps it from what a shell would read together with it.
function inShell(expression, before, after) {
  const place = placeIn(asVariables(before), asVariables(after));
  if (!place) return null;
  const { quote, head, tail, isApart } = place;
  const written = asInJson(expression, head, tail);
  if (!written) return null;
  const value = through(written, "shell_quote");
  if (quote) return `${quote.at(-1)}${value}${quote}`;
  const left = isApart || BEHIND_A_VARIABLE.test(withoutExpressions(before)) ? '""' : "";
  const right = BEFORE_A_FILE.test(after) ? '""' : "";
  return `${left}${value}${right}`;
}

// --- JQL, GraphQL and JSON ---------------------------------------------------------------------------------------------------------------------

// A comment of PostgreSQL has comments in it: /* a /* b */ c */, here three of them at most
const comment = (inner) => String.raw`\/\*(?:${inner}[^*/]|\*(?!\/)|\/(?!\*))*(?:\*\/|$)`;
const COMMENT = comment(`${comment(`${comment("")}|`)}|`);
// The comments of each language, and its texts and names in quotes, with their ends or without
const PIECES = {
  sql: new RegExp(String.raw`--[^\n]*|${COMMENT}|\b[eE]'(?:[^'\\]|\\[^]|'')*(?:'|$)|'(?:[^']|'')*(?:'|$)|"(?:[^"]|"")*(?:"|$)|\$([A-Za-z_]\w*)?\$[^]*?(?:\$\1\$|$)`, "g"),
  mysql: /--(?=\s|$)[^\n]*|#[^\n]*|\/\*[^]*?(?:\*\/|$)|'(?:[^'\\]|\\[^]|'')*(?:'|$)|"(?:[^"\\]|\\[^]|"")*(?:"|$)|`[^`]*(?:`|$)/g,
  jql: /"(?:[^"\\]|\\[^])*(?:"|$)|'(?:[^'\\]|\\[^])*(?:'|$)/g,
  graphql: /#[^\n]*|"""(?:\\"""|[^])*?(?:"""|$)|"(?:[^"\\\n]|\\[^\n])*(?:"|$|(?=\n))/g,
  json: /"(?:[^"\\]|\\[^])*(?:"|$)/g,
};

// What people read, and no program: in "text": "Disk '¦' is full" the quotes are a part of the sentence, in a "query" or a "command" of a language. But
// not those of a page: <a href='¦'>. `before`: what stands before the whole text, `head`: the text as far as the place.
const FOR_PEOPLE = /(?:^|\W)(?:text|message|msg|title|summary|content|description|subject|comment|body|caption|reason|note|fallback|pretext)"?\s*:\s*$/i;
const isOfASentence = (before, head) => FOR_PEOPLE.test(before) && /(?:^|\s)["'][^"']*$/.test(head);

// Whether a comment, or a text or a name in quotes, has its end; two of its quotes at the end are one of the text.
function isEnded(piece, language) {
  if (/^(?:--|#)/.test(piece)) return false; // it ends with its line, and what is put behind it is in it
  if (language === "sql" && piece.startsWith("/*")) return piece.match(/\/\*|\*\//g).reduce((depth, one) => depth + (one === "/*" ? 1 : -1), 0) === 0;
  const begins = /^(?:\/\*|"""|\$\w*\$)/.exec(piece)?.[0];
  if (begins) {
    const ends = begins === "/*" ? "*/" : begins;
    return piece.length >= begins.length + ends.length && piece.endsWith(ends) && !piece.endsWith('\\"""');
  }
  const quote = piece.replace(/^[eE]/, "")[0];
  const hasEscapes = language !== "sql" || piece[0] !== quote; // a \ is a letter as any other to PostgreSQL, but in E'…'
  const within = piece.slice(piece.indexOf(quote) + 1);
  return new RegExp(`(?:^|[^${quote}])(?:${quote}${quote})*${quote}$`).test(hasEscapes ? within.replace(/\\[^]/g, "xx") : within);
}

// The piece of the text that the place `at` lies in: {from, to, text, isOpen: it has no end}; none for a place beside them.
function pieceAt(text, language, at) {
  for (const { 0: piece, index: from } of text.matchAll(PIECES[language])) {
    const [to, isOpen] = [from + piece.length, !isEnded(piece, language)];
    if (from < at && (at < to || (at === to && isOpen))) return { from, to, text: piece, isOpen };
    if (from >= at) break;
  }
  return null;
}

// A text, a number or a list as JSON writes it; between quotes that are there the text alone
function inJson(language, expression, before, after) {
  const piece = pieceAt(withoutExpressions(before) + withoutExpressions(after), language, before.length);
  if (!piece) return /["']$/.test(before) || /^["']/.test(after) ? null : through(expression, "tojson"); // ""¦ would begin a """ of GraphQL
  if (/^(?:#|""")/.test(piece.text)) return null; // in a """ of GraphQL a \ is a letter as any other
  const at = before.length - piece.from;
  const [head, tail] = [piece.text.slice(1, at), piece.text.slice(at, -1)].map((one) => one.replace(/\\(["\\/])/g, "$1"));
  const isOfAnother = language !== "jql" && isQuotedWithin(head, tail) && !isOfASentence(before.slice(0, piece.from), head);
  if (isOfAnother) return null; // in quotes of another language: escaped once, the value would still end them
  return hasOpenEscape(before) ? null : through(expression, "inside_quotes"); // the value's own \ would be taken away
}

// Into a JSON that is itself a text of a command or a query, curl -d '{"name": "…"}'; `head` and `tail` are what stands around the value in it
const asInJson = (expression, head, tail) => (isJson(head) ? inJson("json", expression, head, tail) : expression);

// --- an address --------------------------------------------------------------------------------------------------------------------------------

// What a name behind the ? is: ?q=…; elsewhere the value may be a path, the whole address, or its a=1&b=2. An object would become more names.
function inAddress(expression, before) {
  if (!/[?&][^?&=#]*=[^&#]*$/.test(withoutExpressions(before))) return expression;
  return through(expression, expression === untrimmed(expression) ? "text | urlencode" : "urlencode");
}

const HELD = {
  shell: inShell,
  jql: (...given) => inJson("jql", ...given),
  graphql: (...given) => inJson("graphql", ...given),
  address: inAddress,
  exact: untrimmed, // to the letter: a hash of something else is another one
};

// `expression` as it goes into `text` over its letters from `start` to `end`, by what the text `holds`; null where it cannot.
export function asHeld(holds, expression, text, start, end = start) {
  if (!HELD[holds]) return expression;
  const [before, after] = [text.slice(0, start), text.slice(end)];
  if (hasTags(before + after)) return null;
  const written = HELD[holds](expression, before, after);
  if (written === null || (before.endsWith("{") && written.startsWith("{"))) return null; // {{{ would be read in another way
  return hasTags(before + written + after) ? null : written; // $¦{#x}: behind a " the {# would begin a comment
}

// How it goes in where it may stand, for the window to show where it may not; `written`: what stands before the place in the text
const EXAMPLES = { shell: "ls ¦", jql: "reporter = ¦", graphql: "user(name: ¦)", address: "https://example.com/¦" };
const DATA_OF_CURL = /\bcurl\b[^;|&\n]*\s(?:-\w*d|--(?:data(?:-binary|-ascii)?|json))\s*["']?$/; // it reads a file where the value begins with @
export function exampleOf(holds, expression, written = "") {
  let example = EXAMPLES[holds] ?? "WHERE name = %s";
  if (holds === "shell" && DATA_OF_CURL.test(written)) example = "curl --data-raw ¦ https://example.com";
  const [before, after] = example.split("¦");
  return after === undefined ? before : `${before}${asHeld(holds, expression, before + after, before.length)}${after}`;
}

// An expression written by hand in such a text gives a part of it, and not a value, unless it ends so: the filter it lacks, "%s" in a query, whose
// values are its parameters; null when it lacks none.
const ENDS = { shell: ["shell_quote"], jql: ["tojson", "inside_quotes"], graphql: ["tojson", "inside_quotes"], sql: ["%s"], mysql: ["%s"] };
export function lackedBy(holds, expression) {
  const filters = ENDS[holds] ?? [];
  return filters.some((one) => new RegExp(`\\|\\s*${one}\\s*-?\\}\\}$`).test(expression)) ? null : filters[0] ?? null;
}

// --- a query of SQL ----------------------------------------------------------------------------------------------------------------------------

// interval '3 days' of PostgreSQL takes no parameter
const TYPED = new RegExp(String.raw`\b(interval|date|time(?:tz|stamp(?:tz)?)?|jsonb?|jsonpath|xml|uuid|inet|cidr|macaddr8?|numeric|decimal|money|real|float[48]?`
  + String.raw`|(?:big|small)?int|int[248]|integer|bool(?:ean)?|bytea|text|varchar|tsvector|tsquery)\s*$`, "i");
const UNIT = /^\s+(?:year|month|day|hour|minute|second)\b(\s+to\b)?/i; // interval '3' day: a unit of the text, not of its type
const MORE_THAN_A_TEXT = /(?:^|[^\w$])(?:[bnx]|u&|_\w+)$|\bwith(?:out)?\s+time\s+zone\s*$/i; // x'…', _utf8'…', timestamp with time zone '…'
const QUERY = /^\s*(?:select|insert|update|delete|merge|with|call|do|create|alter|drop|truncate|grant)\s/i; // a text the database runs: crosstab('SELECT …')
// Whether a place touches what it would be a part of, [before it, behind it]: a name, a text in quotes, %s
const touches = (plain, start, end) => [/[\p{L}\p{N}_$"'`%]$/u.test(plain.slice(0, start)), /^[\p{L}\p{N}_$"'`%]/u.test(plain.slice(end))];
const placesIn = (text) => [...text.matchAll(/%([%sbt])/g)].filter(([, kind]) => kind !== "%").length;

// A value goes to a query's parameters, and %s stands in its place: {start, end, text: what goes over the letters between them, number: which parameter
// it is, taken: how many of them it takes the place of, value}. Of a text in quotes the whole is the parameter, LIKE '%…%' too: '%s' would be a text
// itself. null in a comment, in a name or a part of one, and where the quotes are not closed.
export function asParameter(language, expression, query, start, end) {
  if (hasTags(query) || query[start - 1] === "{") return null;
  const plain = withoutExpressions(query);
  const piece = pieceAt(plain, language, start);
  if (pieceAt(plain, language, end)?.from !== piece?.from) return null;
  if (!piece && touches(plain, start, end).includes(true)) return null;
  const made = piece ? inQuotes(language, expression, query, plain, piece, start, end) : { start, end, text: "%s", value: expression };
  return made && { ...made, number: placesIn(plain.slice(0, made.start)), taken: placesIn(plain.slice(made.start, made.end)) };
}

// The same of a place in quotes, in the piece that begins at `from` and ends at `to`; without the numbers.
function inQuotes(language, expression, query, plain, { from, to, isOpen }, start, end) {
  const quote = query[from];
  const before = plain.slice(0, from);
  const isText = quote === "'" || (language === "mysql" && quote === '"');
  if (!isText || isOpen || end > to - 1 || MORE_THAN_A_TEXT.test(before)) return null;
  const [head, tail] = [query.slice(from + 1, start), query.slice(end, to - 1)];
  if (language === "mysql" && (head + tail).includes("\\")) return null;
  const [left, right] = [head, tail].map((one) => one.replaceAll(quote + quote, quote).replaceAll("%%", "%"));
  const written = asInJson(expression, left, right);
  if (!written || QUERY.test(left) || (!isJson(left) && isQuotedWithin(left, right))) return null; // '//a[@b="¦"]'

  const typed = language === "sql" ? TYPED.exec(before) : null;
  const type = typed?.[1].toLowerCase() ?? "";
  const [unit = "", isRange] = (type === "interval" && UNIT.exec(plain.slice(to))) || [];
  if (isRange) return null;
  const [first, last] = [typed?.index ?? from, to + unit.length];
  const [space, spaceBehind] = touches(plain, first, last).map((one) => (one ? " " : "")); // LIKE'…'
  return { start: first, end: last, text: `${space}%s${type && `::${type}`}${spaceBehind}`, value: `${left}${written}${right}${unit}` };
}
