// SPDX-License-Identifier: AGPL-3.0-or-later
// What a command leaves running in the background, and the wait of the shell for it: the tick under SSH command's field (the owner,
// 30. 12. 2026: "ticked, the wait is there; not ticked, it is not"). The text alone says whether it is ticked. The tick has the wait at the very end;
// one that a person wrote before it stays as it is. Setting it changes nothing but that wait, and taking it away gives the text back as it was.
//
// A text is read as a shell runs it: as a list, {kind, items}. An item is one command, {command}, or a list of its own, {list}: what stands
// between { and }, if and fi, do and done. Each has `from` and `to`: where it stands, `by`: the ; or & or the like behind it, and `at`: where
// that is.
import { parts } from "./expressions.js";
import { MARK, hasOpenEscape, nameIn, read } from "./shellWords.js";

// Words that stand before a command, or in the place of one: they open a list of that kind, go on in it, or end it.
const OPENS = new Map([["{", "block"], ["if", "if"], ["case", "case"],
  ["for", "loop"], ["select", "loop"], ["while", "loop"], ["until", "loop"]]);
const HAS_NAMES = /^(?:for|select|case)$/; // the words behind it are no command
const GOES_ON = /^(?:then|else|elif|do|!|time)$/;
const CLOSES = /^(?:\}|fi|done|esac)$/;
const standsBefore = ({ bare }) => OPENS.has(bare) || GOES_ON.test(bare);
// What stands behind a command
const JOINS = /^(?:&&|\|)/; // &&, ||, | and |&: what stands behind belongs to what stands before
const PIPES = /^\|&?$/;
const ENDS_ALL = /^(?:exit|exec|return)$/; // the shell comes to nothing behind it
const IS_FILE = /^[<>]\($/; // <( … ) and >( … ): a command in the background, too
const GUARD = "; (exit $?) &&"; // what stands behind it is run only when what stands before did well, whose failure stays as it was
const WAIT = /^wait$/;

const ownWords = ({ words }) => words.filter(({ by }) => !by); // of a command, without its redirections
const saidBy = (command) => ownWords(command).map(({ bare }) => bare).join(" ");
const isForAll = (command) => saidBy(command) === "wait";
const isForLast = (command) => saidBy(command) === "wait $!";
// Whether a command has such a name. nameIn() passes over an exec, so the first word that is not one of the above is looked at too.
function isCalled(command, name) {
  const first = ownWords(command).find((word) => !standsBefore(word));
  return name.test(nameIn(command.words)) || name.test(first?.bare ?? "");
}

// The commands of a text: `commands`, without those in brackets of their own, and `all` of them. Null where it is not finished, or nobody can
// tell what a shell makes of it.
function commandsIn(text) {
  const pieces = parts(text);
  const hasOpenExpression = pieces.some(({ text: piece, expr }) => expr && !piece.endsWith("}}"));
  if (hasOpenExpression || hasOpenEscape(text)) return null;
  const plain = pieces.map(({ text: piece, expr }) => (expr ? "x".repeat(piece.length) : piece)).join("");
  const made = read(`${plain}\n${MARK}`); // the mark is a command of its own there, unless a quote, a bracket or a [[ is open
  if (!made || made.quote || made.around.length > 1) return null;
  const [{ command, at }] = made.around;
  return at ? null : { ...made, commands: command.level.slice(0, -1) };
}

// A command as an item of the last of `lists`, those it stands in. `isCertain`: in no branch that may not be run; `begins`: where the outermost
// loop around it does, for what stands before it there comes behind it the next time round.
function itemOf(command, lists) {
  const { words, from, to, end } = command;
  const around = words[0]?.bare === "if" ? lists.slice(0, -1) : lists; // what an if asks is run
  const isCertain = !around.some(({ kind }) => kind === "if" || kind === "case");
  const begins = lists.find(({ kind }) => kind === "loop")?.from ?? from;
  return { command, from, to, ...end, isCertain, begins };
}

// Whether a command has to stand behind these words, and none does: do & a, a & !. Behind a do or a then the line may end first.
function lacksCommand(words, end) {
  const last = words.at(-1).bare;
  return GOES_ON.test(last) && (end.by !== "\n" || /^(?:!|time)$/.test(last));
}

// The commands as one list, and `all`: its items that are commands, with those of the lists in it. Null where a list does not end, or a !
// has nothing behind it.
function listOf(commands) {
  const root = { kind: "", items: [] };
  const all = [];
  const open = [root]; // the lists that have not ended yet, the innermost last
  for (const command of commands) {
    const { words, isGroup, from, to, end } = command;
    if (!words.length && !isGroup) return null; // a pipe with nothing before it
    let index = 0; // of the word where the command itself begins
    let closed = null; // the item whose list ends right before that word
    for (; index < words.length; index += 1) {
      const { bare } = words[index];
      if (OPENS.has(bare)) {
        const list = { kind: OPENS.get(bare), items: [], from };
        open.at(-1).items.push({ list, from, to, by: ";", at: end.at }); // until its end says more; if { a; } then b has none
        open.push(list);
        closed = null;
        if (HAS_NAMES.test(bare)) index = words.length;
      } else if (GOES_ON.test(bare)) {
        closed = null;
      } else if (CLOSES.test(bare)) {
        if (open.length === 1) return null;
        open.pop();
        closed = open.at(-1).items.at(-1);
      } else break;
    }
    if (closed) {
      Object.assign(closed, end, { to }); // the words that are left are its redirections
    } else if (index < words.length || isGroup) {
      const item = itemOf(command, open);
      open.at(-1).items.push(item);
      all.push(item);
    } else if (lacksCommand(words, end)) return null;
  }
  return open.length === 1 ? { ...root, all } : null;
}

// The items of a list, those together that &&, || or a pipe join: an & behind the last of them is behind them all.
function joinedIn(items) {
  const found = [];
  let joined = [];
  for (const item of items) {
    joined.push(item);
    if (JOINS.test(item.by)) continue;
    found.push(joined);
    joined = [];
  }
  return found;
}

// Says of each item how many commands in the background it leaves to the shell (`left`), and whether another shell runs it, as each in the background
// or in a pipe (`isApart`); `isInAnother`: that one runs the whole list. Gives `count`: how many the whole list leaves, two for more, and `canWait`:
// whether a wait behind it can wait for them all. It cannot for one that another shell left behind.
function countLeft({ kind, items }, isInAnother = false) {
  let [count, canWait] = [0, true];
  for (const joined of joinedIn(items)) {
    const last = joined.at(-1);
    const isInBackground = last.by === "&"; // all of them
    for (const [index, item] of joined.entries()) {
      item.isApart = isInAnother || isInBackground || PIPES.test(item.by) || PIPES.test(joined[index - 1]?.by);
      const inner = item.list ? countLeft(item.list, item.isApart) : { count: 0, canWait: true };
      if (!inner.canWait || (item.isApart && inner.count)) canWait = false;
      item.left = inner.count;
    }
    if (isInBackground) last.left += 1;
    count += joined.reduce((sum, { left }) => sum + left, 0);
  }
  return { count: kind === "loop" && count ? 2 : count, canWait };
}

// Whether a command is sure to be run, and in this shell: the first of those joined to it, which are not in the background, nor in a pipe.
function isSureToRun(items, index) {
  const isFirst = !JOINS.test(items[index - 1]?.by);
  const isInPipe = PIPES.test(items[index].by);
  const lastJoined = items.slice(index).find(({ by }) => !JOINS.test(by)); // an & behind it is behind them all
  return isFirst && !isInPipe && lastJoined?.by !== "&";
}

// Whether a single command is left in the background before the item at `end`, the one that $! names; not one that a wait before has waited for.
function isOneLeft(items, end = items.length) {
  let count = 0;
  let isNamed = false; // whether $! names one of them
  for (const [index, { command, left, by }] of items.slice(0, end).entries()) {
    const mayWait = !!command && isSureToRun(items, index);
    if (left) {
      count += left;
      isNamed = left === 1 && by === "&";
    } else if (mayWait && isForAll(command)) {
      count = 0;
      isNamed = false;
    } else if (mayWait && isForLast(command) && isNamed) {
      count -= 1;
      isNamed = false;
    }
  }
  return count === 1 && isNamed;
}

// Whether the command at `index` is a wait for all that is left before it.
function isForAllAt(items, index) {
  const { command } = items[index];
  return isForAll(command) || (isForLast(command) && isOneLeft(items, index));
}

// Whether a wait that a person wrote, an item of this list or of one in it, is taken for one for all. So is wait $pids, unless a branch may pass over it:
// for whom that is, nobody can tell.
function isDoneByHand(items, wait) {
  if (wait.isApart) return false; // it knows none of them
  const index = items.indexOf(wait);
  const isPlain = index >= 0 && (isForAll(wait.command) || isForLast(wait.command));
  return isPlain ? isForAllAt(items, index) && isSureToRun(items, index) : wait.isCertain;
}

// Whether something that a text leaves in the background is out of reach of a wait at its end; `made`: its commands, `all`: the items of them.
function isOutOfReach(made, { all }) {
  if (made.all.some(({ sign, end }) => sign && end?.by === "&")) return true; // the shell of those brackets has it
  if (made.all.some(({ sign }) => IS_FILE.test(sign))) return true; // $! names it then, and wait waits for it: for a tee that never ends
  return all.some(({ command }) => isCalled(command, /^(?:disown|coproc)$/)); // the shell lets go of them, or $! names another
}

// Whether such a wait is sure to come, and to know them all: nobody can tell what functions leave there, nor whether the last line is reached where the
// shell may end behind the first of these commands. `place`: that of the first &.
function isEndCertain(made, { all }, place) {
  if (made.hasFunction || all.some(({ command }) => isCalled(command, /^function$/))) return false;
  const begun = Math.min(place, ...all.filter(({ by }) => by === "&").map(({ begins }) => begins));
  return !all.some(({ command, from }) => from > begun && isCalled(command, ENDS_ALL));
}

const LOCKED = { waits: true, isLocked: true, isBlind: false }; // it waits in a way of its own
const LOST = { waits: false, isLocked: true, isBlind: false }; // it does not, and no wait can be added

// {waits: whether the wait at the end of the text waits for all it leaves in the background, isLocked: whether the tick may not change it, isBlind:
// whether the wait, there or to come, tells of no failure, items, all: every command}; null where it leaves nothing there, or nobody can tell.
function waitIn(text) {
  const made = commandsIn(text);
  const list = made && listOf(made.commands);
  if (!list || JOINS.test(list.items.at(-1)?.by)) return null; // not finished
  if (!made.all.some(({ end }) => end?.by === "&")) return null;

  const lost = made.all.some((command) => isCalled(command, WAIT)) ? null : LOST;
  const places = made.commands.filter(({ end }) => end.by === "&").map(({ end }) => end.at); // of the &s, in their order
  const { canWait } = countLeft(list); // it says of each item how many it leaves, and whether it is apart
  if (!places.length || !canWait || isOutOfReach(made, list)) return lost;

  const { items, all } = list;
  const last = items.at(-1);
  const isInBackground = last.by === "&"; // and waits for nobody there
  const isOurs = !!last.command && !isInBackground && isForAllAt(items, items.length - 1) && ["&", ";", "\n", "&&"].includes(items.at(-2)?.by);
  const byHand = all.filter((one) => isCalled(one.command, WAIT) && one.from > places.at(-1) && !(isOurs && one === last));
  if (byHand.some((wait) => isDoneByHand(items, wait))) return LOCKED;
  if (!isEndCertain(made, list, places[0])) return isOurs ? LOCKED : lost;
  // wait $! tells of the failure of the only one, but of none that a wait written before may have waited for: bash knows it no more
  const mayBeWaitedFor = byHand.some(({ isApart }) => !isApart);
  const isBlind = isOurs ? isForAll(last.command) : mayBeWaitedFor || !isOneLeft(items);
  return { waits: isOurs, isLocked: false, isBlind, items, all: made.all };
}

// What a command says of ending the shell at a failure: true for set -e, false for set +e, null where nobody can tell, undefined for nothing.
function endsAtFailure(command) {
  const texts = ownWords(command).map(({ text }) => text.replace(/["']/g, ""));
  if (isCalled(command, /^(?:shopt|(?:un)?setopt)$/)) return texts.some((one) => /^err_?exit$/i.test(one)) ? null : undefined;
  if (!isCalled(command, /^set$/)) return undefined;
  const options = texts.slice(texts.indexOf("set") + 1);
  let said;
  for (const [index, one] of options.entries()) {
    if (/[$`]/.test(one)) return null;
    if (one === "--") break; // the others are no options
    const isLetter = /^[-+][a-z]*e/i.test(one);
    const isName = /^[-+][a-z]*o$/i.test(one) && options[index + 1] === "errexit";
    if (isLetter || isName) said = one[0] === "-";
  }
  return said;
}

// Whether a shell with set -e goes on behind a failure in these commands: one before an && or a ||, or behind a !. What an if or a while asks is no failure.
function isFailureHidden(commands) {
  let isAsked = false;
  for (const { words, end } of commands) {
    const name = words.findIndex((word) => !standsBefore(word));
    const before = words.slice(0, name < 0 ? words.length : name).map(({ bare }) => bare);
    for (const word of before) {
      if (/^(?:if|elif|while|until)$/.test(word)) isAsked = true;
      else if (/^(?:then|else|do)$/.test(word)) isAsked = false;
    }
    if (!isAsked && (before.includes("!") || /^(?:&&|\|\|)$/.test(end?.by))) return true;
  }
  return false;
}

// Whether set -e holds in the last commands of a text; null where nobody can tell.
function isErrexitOn(items, all, lastCommands) {
  let isOn = false;
  for (const command of all) {
    const said = endsAtFailure(command);
    if (said === undefined || (command.sign && !lastCommands.includes(command))) continue; // in other brackets it holds only there
    const index = items.findIndex((one) => one.command === command);
    const isSure = index >= 0 && [";", "\n"].includes(items[index].by) && isSureToRun(items, index);
    if (!isSure || said === null) return null;
    isOn = said;
  }
  return isOn;
}

// What stands between the last command, one in the foreground, and a wait behind it. Behind an && the wait is run only when that did well, so that a
// failure of it stays the failure of all. But in what stands before an && a shell overlooks its set -e, and a trap for failures: a loop went on where it
// had stopped. There a ; does, for behind a failure the shell has ended; where it may not have, the guard.
function jointIn({ items, all }) {
  const hasTrap = all.some((one) => isCalled(one, /^trap$/) && one.words.some(({ text }) => /^Z?ERR$/.test(text)));
  if (hasTrap) return GUARD;
  const joined = joinedIn(items).at(-1);
  const lastCommands = all.filter(({ from }) => from >= joined[0].from); // all in them, those in brackets too
  const isPlain = !joined.some(({ list }) => list) && !lastCommands.some(({ sign, isGroup }) => sign || isGroup);
  if (isPlain) return " &&";
  const isOn = isErrexitOn(items, all, lastCommands);
  if (isOn === false) return " &&";
  return isOn && !isFailureHidden(lastCommands) ? ";" : GUARD;
}

// The text with a wait right behind its last command, before a comment or the text of a here-document. With $! it gives the exit code of the one that
// ran there.
function withWait(text, made) {
  const last = made.items.at(-1);
  const isInBackground = last.by === "&";
  const place = isInBackground ? last.at + 1 : last.to;
  const joint = isInBackground ? "" : jointIn(made);
  const wait = made.isBlind ? "wait" : "wait $!";
  return `${text.slice(0, place)}${joint} ${wait}${text.slice(place)}`;
}

// The text without the wait at its end, and what joined it: an & stays, and then a ; behind the wait goes too. A comment before it stays.
function without(text, { items }) {
  const [before, wait] = items.slice(-2);
  if (text.slice(0, wait.from).trimEnd().endsWith(GUARD)) return text.slice(0, text.lastIndexOf(GUARD, wait.from)) + text.slice(wait.to);
  const isInBackground = before.by === "&";
  const end = isInBackground ? before.at + 1 : before.to; // of what stands before it
  const behind = wait.by === ";" ? wait.at + 1 : wait.to; // the wait and its ;
  const between = text.slice(end, wait.from);
  const comment = (isInBackground ? between : between.replace(before.by, "")).trim();
  if (comment) return `${text.slice(0, wait.from)}${text.slice(behind)}`.trimEnd();
  return text.slice(0, end) + text.slice(isInBackground ? behind : wait.to);
}

// The same as waitIn(), and the text as it would be once `turned`, the tick set or gone. One that would not wait then, or not come back as it was, may
// not be changed.
function offered(text) {
  const made = waitIn(text);
  if (!made || made.isLocked) return made;
  if (made.waits) {
    const turned = without(text, made);
    return offered(turned)?.turned ? { ...made, turned } : LOCKED;
  }
  const turned = withWait(text, made);
  const again = waitIn(turned);
  return again?.waits && !again.isLocked && without(turned, again) === text ? { ...made, turned } : LOST;
}

export function backgroundIn(text) {
  const made = offered(text);
  return made && { waits: made.waits, isLocked: made.isLocked, isBlind: made.isBlind };
}

// The text with a wait for all that runs in the background, or without it.
export function setWait(text, isOn) {
  const made = offered(text);
  return !made || made.isLocked || made.waits === isOn ? text : made.turned;
}
