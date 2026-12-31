// SPDX-License-Identifier: AGPL-3.0-or-later
// A command of a shell with a value in it, read from its beginning as a shell reads it: an apostrophe in a comment opens no quotes, and in "$( )" a
// command begins again (plan 95; where the value may stand: shell.js).

export const MARK = "\x00"; // the value, while the command is read; no command has one

// $x, ${HOME}, ${1:-x}, ${1//\//-}, ${x:-"a $y"}: with no } in a text in quotes, for an apostrophe within "${ }" is one to some shells, a quote to others
const NAME = /\$(?:\w+|[?$#!@*-]|\{(?:[^'"`{}$\\\x00]|\\[^'"`{}$\\\x00]|'[^'{}\x00]*'|"[^"{}`\\\x00]*"|\$\w+(?!\w)|\$\{[^'"`{}$\\\x00]*\}|\$\([^()'"`{}\x00]*\))*\})/y;
const SUM = /\$?\(\((?:[^()'"`\x00]|\((?:[^()'"`\x00]|"[^"()`\\\x00]*")*\))*\)\)/y; // $((1 + 2)), ((i++))
const OLD_COMMAND = /`(?:[^`\\\x00]|\\[^\x00])*`/y;
const HEREDOC = /<<(-?)[ \t]*(['"]?)([\w.-]+)\2(?=[\s;&|<>()]|$)/y;
const REDIRECTION = /<<<|&>>?|<>|>\||[<>]&|>>|[<>](?!\()/y;
const NO_WORDS = /\([ \t]*\)/y; // f() { … }
export const BEFORE_A_NAME = /^(?:then|do|else|elif|if|while|until|!|\{|time|command|builtin|exec)$/;
export const ASSIGNED = /^\w+(?:\[[^\]]*\])?\+?=/;
// A piece of a pattern: a variable as zsh reads it in a text, with its subscripts, $x, $#x, $x[1][2]
export const VARIABLE = String.raw`\$[#+^=~]*(?:\w+|[?*@#$!-])(?:\[[^\]]*\])*`;

// Whether a \ at the end of a text takes what comes behind it: the end of a line, the value's own \
export const hasOpenEscape = (text) => /(?:^|[^\\])(?:\\\\)*\\$/.test(text);
// Which of the words is the command's name: not NAME=value, what may stand before a command, nor $x that may be empty; behind the last where none is.
export const nameAt = (words) => {
  const at = words.findIndex(({ bare, by, isSure }) => !by && isSure && !ASSIGNED.test(bare) && !BEFORE_A_NAME.test(bare));
  return at < 0 ? words.length : at;
};
export const nameIn = (words) => words[nameAt(words)]?.bare ?? ""; // as it is without quotes: "case" begins no case
// Whether the place is within [[ a && b ]]
const isInTest = ({ command: { words }, word }) => nameIn(words) === "[[" && ![...words, word].some((one) => one?.bare === "]]");

// What a shell makes of a command with the mark in it: {quote: the one the mark stands in, around: [{command, at: which of its words holds the mark}], the
// outermost first, all: every command there is, hasFunction: whether one is made there, rest: what could not be read behind the mark}; null where nobody
// can tell.
// A command: {words, next: the one it is piped to, isGroup: ( … ) of others, sign: the bracket it stands in, level: all in the same one, from, to: where it
// stands, end: {at, by: the ; or & or the like behind it}}. A word: {text, bare: with x for its letters in quotes, isSure: never empty, by: the redirection
// it belongs to}.
export function read(text) {
  const open = []; // the brackets of commands and the quotes, {sign} alone, that are open; the innermost last
  const all = [];
  const heredocs = []; // those that begin behind the end of this line
  let [at, found, hasFunction] = [0, null, false];

  const newCommand = (sign, level) => {
    const made = { words: [], next: null, isGroup: false, sign, level, from: null, to: null, end: null };
    level.push(made);
    all.push(made);
    return made;
  };
  // `sign`: "" for none, "(", "$(", "<(", ">(", "=(". A bracket has the command and the word being read, `by`: the redirection of the next word, and
  // `pattern`: "" where one of case may stand, "(" behind its bracket, null elsewhere.
  const begin = (sign) => open.push({ sign, command: newCommand(sign, []), word: null, by: "", pattern: null });
  const isQuoted = () => !open.at(-1).command;
  const innermost = () => open.at(isQuoted() ? -2 : -1); // the bracket: quotes stand in one, never in others
  const match = (pattern) => { // what it finds right here: [all of it, its groups…], [] for nothing
    pattern.lastIndex = at;
    return pattern.exec(text) ?? [];
  };
  const goOn = (count) => { // so many letters are read
    at += count;
    return true;
  };
  const add = (letters, isSure = true) => {
    const bracket = innermost();
    if (!bracket.word) [bracket.word, bracket.by] = [{ text: "", bare: "", isSure: false, by: bracket.by }, ""];
    bracket.command.from ??= at;
    const { word } = bracket;
    word.text += letters;
    word.bare += isQuoted() ? "x".repeat(letters.length) : letters;
    word.isSure ||= isSure;
  };
  const endWord = () => {
    const bracket = innermost();
    if (!bracket.word) return;
    const { words } = bracket.command;
    const { bare } = bracket.word;
    words.push(bracket.word);
    bracket.word = null;
    bracket.command.to = at;
    if (bare === "{" && words[0].bare === "function" && words.length === 3) dropHead(words); // function f { … }
    else if (bare === "in" && nameIn(words) === "case") bracket.pattern = "";
    else if (bare === "esac") bracket.pattern = null;
  };
  // These are the head of a function, or the 2 of 2>, and no words of a command: the value cannot stand in them.
  const dropWords = (words) => {
    if (words.some(({ bare }) => bare.includes(MARK))) found = null;
    words.length = 0;
  };
  const dropHead = (words) => {
    hasFunction = true;
    dropWords(words);
  };
  const endCommand = (by) => {
    endWord();
    const bracket = innermost();
    const { command } = bracket;
    const isPiped = by === "|" || by === "|&";
    if (!isPiped && !command.words.length && !command.isGroup) return; // a line may end behind a |
    command.end = { at, by };
    [bracket.command, bracket.by] = [newCommand(bracket.sign, command.level), ""];
    if (isPiped) command.next = bracket.command;
  };
  const mark = () => {
    add("");
    for (const { word } of open) {
      if (!word) continue;
      word.text += MARK;
      word.bare += MARK;
    }
    const around = open.filter(({ command }) => command).map(({ command }) => ({ command, at: command.words.length }));
    found = { quote: isQuoted() ? open.at(-1).sign : "", around, all };
    return goOn(1);
  };

  // One more piece of the text; false where nobody can tell what a shell makes of it.
  const step = () => {
    const [sign, behind] = [text[at], text[at + 1]];
    if (sign === MARK) return mark();
    const { sign: quote } = open.at(-1);
    if (quote === "'" || quote === "$'") {
      const isEscape = sign === "\\" && quote === "$'";
      if (isEscape && [undefined, "'", MARK].includes(behind)) return false; // \' ends it for dash, not for bash
      if (sign === "'") open.pop();
      else add(sign);
      return goOn(isEscape ? 2 : 1);
    }
    if (sign === "\\") {
      if ([undefined, MARK].includes(behind)) return false; // it would take the quote away
      if (behind !== "\n") add(behind);
      return goOn(2);
    }
    if (sign === "`") {
      const [piece] = match(OLD_COMMAND);
      if (!piece) return false;
      add("`", isQuoted());
      return goOn(piece.length);
    }
    if (sign === "$") return stepBehindDollar(behind);
    if (sign === '"') {
      add("");
      if (isQuoted()) open.pop();
      else open.push({ sign });
      return goOn(1);
    }
    if (!isQuoted()) return stepInCommand(sign);
    add(sign);
    return goOn(1);
  };

  const stepBehindDollar = (behind) => {
    const piece = match(NAME)[0] ?? match(SUM)[0];
    if (piece === "$$" && ["(", "{"].includes(text[at + 2])) return false; // bash begins a command there, or a name
    if (piece && isQuoted() && /'[^']*"[^']*'/.test(piece)) return false; // "${x//'"'/}": dash and zsh end the text there
    if (piece) {
      add(piece, isQuoted());
      return goOn(piece.length);
    }
    if (behind === "(" && text[at + 2] !== "(") {
      add("$(", isQuoted());
      begin("$(");
      return goOn(2);
    }
    if (["{", "(", "[", "\\"].includes(behind)) return false; // $[1 + 2] of bash
    if (behind === MARK && !isQuoted()) return false; // $'…' would come of the $ and the value's quotes
    if (behind === "'" && !isQuoted()) {
      add("");
      open.push({ sign: "$'" });
      return goOn(2);
    }
    add("$");
    return goOn(1);
  };

  const stepInCommand = (sign) => {
    const bracket = innermost();
    const { word, command: { words } } = bracket;
    if (sign === " " || sign === "\t") {
      if (/^\w+\[[^\]]*$/.test(word?.bare ?? "") && nameAt(words) === words.length) return false; // x[1 + 2]=…
      endWord();
      return goOn(1);
    }
    if (sign === "'") {
      add("");
      open.push({ sign });
      return goOn(1);
    }
    if (sign === "#" && !word) return skipComment();
    if (sign === "\n") return endLine(bracket);
    if (bracket.sign === "=(" && "&|;<>".includes(sign)) return false; // a list of values has none
    const isTwice = text[at + 1] === sign;
    if ("&|()<>".includes(sign) && isInTest(bracket)) {
      if ("<>".includes(sign) && text[at + 1] === "(") return false; // [[ -r <( … ) ]]: that command is not read here
      const operator = isTwice && "&|".includes(sign) ? sign + sign : sign;
      endWord();
      add(operator);
      endWord();
      return goOn(operator.length);
    }
    if (sign === ";") {
      const isOfCase = isTwice || text[at + 1] === "&"; // ;; or ;&
      endCommand(text.slice(at, at + (isOfCase ? 2 : 1)));
      if (isOfCase) bracket.pattern = "";
      return goOn(isOfCase ? 2 : 1);
    }
    if (match(REDIRECTION).length) return redirect(bracket);
    if (sign === "&" || (sign === "|" && bracket.pattern === null)) {
      const operator = text.slice(at, at + (isTwice || text.startsWith("|&", at) ? 2 : 1));
      endCommand(operator);
      return goOn(operator.length);
    }
    if (sign === "<" || sign === ">") { // <( )
      add(`${sign}(`);
      begin(`${sign}(`);
      return goOn(2);
    }
    if (sign === "(") return openBracket(bracket);
    if (sign === ")") return closeBracket(bracket);
    add(sign);
    return goOn(1);
  };

  const skipComment = () => {
    const end = text.indexOf("\n", at);
    const comment = text.slice(at, end < 0 ? text.length : end);
    return !comment.includes(MARK) && goOn(comment.length);
  };
  const redirect = (bracket) => {
    const isHeredoc = text.startsWith("<<", at) && text[at + 2] !== "<";
    const piece = match(isHeredoc ? HEREDOC : REDIRECTION);
    if (!piece.length) return false;
    const word = bracket.word?.bare ?? "";
    if (word !== MARK && /^[\d\x00]+$/.test(word)) { // 2>; a value beside the 2 may be a number too, one alone is kept apart (languages.js)
      dropWords([bracket.word]);
      bracket.word = null;
    }
    endWord();
    const [written] = piece;
    if (isHeredoc) {
      heredocs.push(piece);
      bracket.command.to = at + written.length; // the word behind it is a part of it
    } else bracket.by = written;
    return goOn(written.length);
  };
  const endLine = (bracket) => {
    if (bracket.sign === "=(" || isInTest(bracket)) endWord();
    else endCommand("\n");
    at += 1;
    while (heredocs.length) { // what stands in one the shell reads in its own way
      const [, isTabbed, isPlain, end] = heredocs.shift();
      const last = new RegExp(`^${isTabbed ? "\\t*" : ""}${end.replace(/[.-]/g, "\\$&")}$`, "m").exec(text.slice(at));
      if (!last) return false;
      const body = text.slice(at, at + last.index);
      if (body.includes(MARK) || (!isPlain && hasOpenEscape(body.slice(0, -1)))) return false;
      at += body.length + last[0].length;
    }
    return true;
  };
  const openBracket = (bracket) => {
    const { word, command } = bracket;
    if (bracket.pattern !== null && !word) { // (a) of case
      bracket.pattern = "(";
      return goOn(1);
    }
    if (text[at + 1] === "(") {
      const [sum] = match(SUM);
      if (!sum) return false; // ((a) || (b)): commands, or a sum with the value in it
      add(sum);
      return goOn(sum.length);
    }
    if (word?.bare.endsWith("=")) { // x=(a b)
      add("(");
      begin("=(");
      return goOn(1);
    }
    const [nothing] = match(NO_WORDS);
    if (nothing) {
      endWord();
      dropHead(command.words);
      return goOn(nothing.length);
    }
    if (word) return false; // @(a|b)
    command.isGroup = true;
    command.from ??= at;
    begin("(");
    return goOn(1);
  };
  const closeBracket = (bracket) => {
    endWord();
    if (bracket.pattern !== null) {
      if (open.length > 1 && bracket.pattern === "") return false; // an old bash takes it for the end of the $( )
      endCommand(")");
      bracket.pattern = null;
      return goOn(1);
    }
    if (!bracket.sign) return false;
    open.pop();
    if (bracket.sign !== "(") add(")", false);
    else innermost().command.to = at + 1;
    return goOn(1);
  };

  begin("");
  while (at < text.length && step());
  for (; open.length; open.pop()) endWord(); // what is not closed yet
  return found && { ...found, hasFunction, rest: text.slice(at) };
}
