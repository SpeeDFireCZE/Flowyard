// SPDX-License-Identifier: AGPL-3.0-or-later
// Where a value may stand in a command of a shell as one word of it (plan 95; languages.js writes it there). In quotes of its own a value is one word to
// the shell, and that is what is promised. It is refused where a shell reads no word (a comment, a heredoc, a sum), and where the word goes at once to
// something known to run it: sh -c '…', ssh, awk, echo … | sh. What a script does with a variable, a file or an option is for its author to see to.
import { ASSIGNED, BEFORE_A_NAME, MARK, VARIABLE, nameAt, nameIn, read } from "./shellWords.js";

const SHELL = /^(?:ba|da|a|z|k|fi)?sh$/;
// These put together what they are given and run it, here or on another computer, or read it as a text of their own; make works out $(shell …)
const AGAIN = /^(?:eval|watch|trap|alias|parallel|tmux|screen|adb|cmd(?:\.exe)?|(?:g|b|re)?make|just|nft|salt(?:-ssh|-call)?|p[ds]sh|clush|dsh|mosh|autossh)$/;
const MAKE = /^(?:g|b|re)?make$/;
// And these behind a word of theirs: rails runner '…'
const AGAIN_BEHIND = [[/^rails$/, /^r(?:unner)?$/], [/^redis-cli$/, /^eval(?:sha)?$/i], [/^(?:bq|influx)$/, /^query$/], [/^wp$/, /^(?:query|eval)$/],
  [/^git$/, /^(?:foreach|filter-branch|bisect)$/]];
// But behind such an option of theirs stands a name. Not behind the -s of tmux: it runs #(…) of a new session's.
const TAKES_A_NAME = [[MAKE, /^(?:-C|--directory)$/], [/^tmux$/, /^-t$/]];
// These run none of what they are given, nor read it as a language: grep sh, apt-get install jq, mail -s "Disk '…'"
const RUNS_NONE = new RegExp(String.raw`^(?:[ef]?grep|rg|p(?:grep|kill)|killall|ls|cat|cp|mv|rm|mkdir|touch|test|\[\[?|echo|printf|logger|wall|mailx?|curl|wget|wc|sort|uniq|head`
  + String.raw`|tail|tee|cut|tr|base64|(?:md5|sha\d*)sum|chpasswd|apt(?:-get)?|yum|dnf|apk|pip3?|systemctl|service|which|type|man)$`);
// bash works out the names these are given, a[$(…)] of a value too, whatever quotes it is in; what stands behind an exit and the like is a number to zsh
const NAMED = /^(?:let|read|mapfile|readarray|getopts|unset|compgen|wait|integer|float|exit|logout|bye|return|shift|break|continue|repeat)$/;
const NAMED_BEHIND = [[/^(?:printf|print|test|\[\[?)$/, /^-[vRt]$/], [/^set$/, /^[-+]A$/]]; // and an option of these has one behind it
// A shell may work out what printf is to write as a number, '%05d'; as texts alone it writes them: '%-10s: %s%%'
const WRITES_TEXTS = /^(?:[^%$`]|%%|%-?\d*(?:\.\d+)?[sqb])*$/;
const MAKING = /^(?:declare|typeset|local|readonly|export)$/;
const COMPARED = /^-(?:eq|ne|lt|le|gt|ge)$/;
// Variables that are a command to a shell, git, a pager…
const COMMAND_VARIABLE = /^(?:\w+_COMMAND|\w*(?:EDITOR|PAGER)|VISUAL|BROWSER|LESS(?:OPEN|CLOSE)|BASH_ENV|RSYNC_RSH|PS[0-4])\+?=/;
// And those that are numbers by themselves, in zsh most of them: it works out what they are given
const NUMBER_VARIABLE = new RegExp(String.raw`^(?:LINES|COLUMNS|SECONDS|S?RANDOM|OPTIND|ERRNO|E?[UG]ID|SHLVL|HISTSIZE|SAVEHIST|FUNCNEST|TMOUT|LISTMAX`
  + String.raw`|KEYTIMEOUT|BAUD|DIRSTACKSIZE|(?:LOG|MAIL)CHECK|REPORT(?:TIME|MEMORY)|TRY_BLOCK_\w+)\+?=`);
// Options with a program behind them, whatever command has them: php artisan tinker --execute='…'; -c and -e when it looks like one
const PROGRAM_OPTION = /^--(?:[\w-]+-)?(?:exec|execute|eval|command|cmd|query|sql|where|code|expression|hook)$/;
const MAYBE_PROGRAM_OPTION = /^-\w{0,2}[ceE]$/; // but not -name of find

// Commands with a program among their words: behind an option (`by`), for some of them only before other words (`isEarly`: python3 x.py -c is x.py's
// own), and with all that follows it (`isAll`); or behind so many words that are no options (`skipped`), unless an option gave it (`by`, `hasOwn`).
// `takes`, `takesTwo`: options with words of their own; `opens`: one that makes a command of a file called "… |".
const PROGRAMS = [
  { name: SHELL, by: /^-\w*c\w*$/, isEarly: true, takes: /^[-+]\w*[oO]$/ },
  { name: /^(?:su|runuser|flock|script|expect|n?vim?|ex)$/, by: /^(?:[-+]\w*c|--(?:session-)?command)$/ },
  { name: /^sg$/, by: /^-c$/, skipped: 1 },
  { name: /^psql$/, by: /^(?:-\w*[co]|--(?:command|output))$/ }, // -o "|less" is a command
  { name: /^(?:ssh|rsh)$/, by: /^-\w*o$/, takes: /^-\w*[bcDEeFIiJLlmpQRSWw]$/, skipped: 1 },
  { name: /^(?:scp|sftp)$/, by: /^-\w*[oS]$/ },
  { name: /^env$/, by: /^(?:-\w*S|--split-string)$/ },
  { name: /^find$/, by: /^-(?:exec|ok)(?:dir)?$/ },
  { name: /^xargs$/, takes: /^-\w*[aIdEnPsL]$/, skipped: 0 },
  { name: /^rsync$/, by: /^(?:-\w*e|--rsh|--rsync-path)$/ },
  { name: /^g?tar$/, by: /^(?:-\w*I|--(?:to-command|use-compress-program|checkpoint-action|rsh-command|info-script|new-volume-script))$/ },
  { name: /^(?:mysql|mariadb)$/, by: /^(?:-\w*e|--(?:execute|init-command))$/ },
  { name: /^gnuplot$/, by: /^-\w*e$/ },
  { name: /^snowsql$/, by: /^(?:-\w*[qo]|--query)$/ },
  { name: /^(?:clickhouse(?:-client)?|sqlcmd)$/, by: /^(?:-\w*[qQ]|--query)$/ },
  { name: /^mongo(?:sh)?$/, by: /^--eval$/ },
  { name: /^ansible(?:-playbook)?$/, by: /^(?:-\w*[ae]|--(?:args|extra-vars))$/ },
  { name: /^python[\d.]*$/, by: /^-\w*c$/, isEarly: true, takes: /^-\w*[WX]$/, hasOwn: /^-\w*m$/ },
  { name: /^perl[\d.]*$/, by: /^-\w*[eE]$/, isEarly: true, takes: /^-I$/, opens: /^-\w*[np]|<(?:ARGV)?>/ }, // while (<>) opens them, too
  { name: /^(?:ruby|lua|osascript|Rscript|R|groovy|julia)[\d.]*$/, by: /^-\w*[eE]$/, isEarly: true, takes: /^-[ICr]$/ },
  { name: /^(?:node|nodejs)$/, by: /^(?:-\w*[ep]|--eval|--print)$/, isEarly: true, takes: /^(?:-r|--require|--import)$/ },
  { name: /^php[\d.]*$/, by: /^-\w*[rBRE]$/, isEarly: true, takes: /^-\w*[dcz]$/, hasOwn: /^-f$/ },
  { name: /^(?:powershell|pwsh)(?:\.exe)?$/i, by: /^-c(?:ommand)?$/i, isAll: true, takes: /^-(?:ex\w*|v\w*|w\w*)$/i, hasOwn: /^-f(?:ile)?$/i, skipped: 0 },
  { name: /^[gmn]?awk$/, by: /^(?:-e|--source)$/, takes: /^(?:-[vFil]|--(?:assign|field-separator|include|load))$/, hasOwn: /^(?:-\w*f|--file)$/, skipped: 0 },
  { name: /^g?sed$/, by: /^(?:-\w*e|--expression)$/, takes: /^(?:-l|--line-length)$/, hasOwn: /^(?:-\w*f|--file)$/, skipped: 0 },
  { name: /^(?:jq|gojq|yq)$/, by: /^(?:ea?|eval(?:-all)?)$/, takes: /^(?:-L|--indent)$/, takesTwo: /^--(?:arg|argjson|slurpfile|rawfile)$/,
    hasOwn: /^(?:-\w*f|--from-file)$/, skipped: 0 }, // yq e '…', too
  { name: /^(?:sqlite3|duckdb)$/, by: /^-c(?:md)?$/, takes: /^-(?:separator|init|newline|nullvalue)$/, skipped: 1 },
];
// These run what comes to them, or read it as a language of their own; a console of a program does too
const READS_ITS_INPUT = new RegExp(String.raw`^(?:at|batch|crontab|chpasswd|psql|mysql|mariadb|sqlite3|sqlplus|cqlsh|duckdb|isql|hive|beeline|influx|mongo(?:sh)?|sqlcmd`
  + String.raw`|clickhouse(?:-client)?|redis-cli|dc|m4|ed|ex|[sl]?ftp|smbclient|telnet|gdb|gnuplot|tclsh|expect|irb)$`);
const CONSOLE = /^(?:shell|tinker|console|repl)$/;
const SOURCE = /^(?:source|\.)$/;
const nameOf = ({ text }) => text.replace(/^.*\//, "");
const isOption = ({ text }) => /^[-+]./.test(text);
const withoutValue = (option) => option.replace(/=[^]*$/, ""); // --command of --command=…
const isOwn = ({ by }) => !by;
const hasOne = (words, pattern) => words.some(({ text }) => pattern.test(text));
const textsOf = (words) => words.map(({ text }) => text);
const textBefore = (words, at) => words[at - 1]?.text ?? ""; // what the word before that one says
const asWords = (text) => text.replace(/['"]/g, "").split(/[\s()]+/).filter(Boolean).map((one) => ({ text: one, bare: one, isSure: true, by: "" }));

// Whether the word behind these is timeout's own: how long it is to wait, or the value of an option of it, timeout -k 5 ¦ ./x.sh
function isOfTimeout(words) {
  const at = textsOf(words).lastIndexOf("timeout");
  const behind = words.slice(at + 1);
  return at >= 0 && behind.every((one, index) => isOption(one) || /^(?:-[ks]|--(?:kill-after|signal))$/.test(textBefore(behind, index)));
}
// These run the command behind them; a number is a word of theirs, too: nice -n 5
const BEFORE_A_COMMAND = /^(?:sudo|doas|nohup|env|nice|ionice|chrt|taskset|stdbuf|setsid|timeout|\d+[smhd]?)$/;
// Which of a command's own words names it, behind sudo -u web and timeout 5 too (to nameAt() that is the sudo); -1 where none does.
function calledAt(own) {
  const standsBefore = ({ text, bare }) => ASSIGNED.test(bare) || BEFORE_A_NAME.test(bare) || BEFORE_A_COMMAND.test(text);
  const isUser = (at) => /^-\w*[ug]$/.test(textBefore(own, at)); // or a group, sudo -g web
  return own.findIndex((one, at) => !standsBefore(one) && !isOption(one) && !isUser(at) && !isOfTimeout(own.slice(0, at)));
}
// Whether that is the word `at` of `words`, which have those of redirections too
function isTheCommand(words, at) {
  const ownBefore = words.slice(0, at).filter(isOwn);
  return calledAt(words.filter(isOwn)) === ownBefore.length;
}
// That word itself, an empty one for none
function calledBy(words) {
  const own = words.filter(isOwn);
  return own[calledAt(own)] ?? { text: "" };
}
const runsNone = (words) => RUNS_NONE.test(calledBy(words).text);
// Whether a variable names the command, which may be any then: $SSH "ls …"; but ./deploy-$ENV.sh is a script
function isUnknown(words) {
  const { text } = calledBy(words);
  return /\$[^/]*$/.test(text) && !/\.[a-z]\w*$/i.test(text);
}
// The words that may name a command: [[one, those behind it]]. Behind docker exec or find -exec any may, but for what grep is given.
function calls(words) {
  const own = words.filter(isOwn);
  const count = runsNone(own) ? calledAt(own) + 1 : own.length;
  return own.slice(0, count).map((one, at) => [one, own.slice(at + 1)]);
}
// Whether sudo gives the command to a shell of its own, which fills in $HOME and the like: sudo -i ls, sudo -s ls
function isInAnotherShell(words) {
  const at = words.findIndex((one) => /^(?:sudo|doas)$/.test(nameOf(one)));
  if (at < 0) return false;
  const behind = words.slice(at + 1);
  const options = behind.slice(0, Math.max(0, calledAt(behind)));
  return hasOne(options, /^(?:-[a-zA-Z]*[is]\w*|--(?:login|shell))$/);
}
// Whether the word behind these is a command by itself, to a program that runs one: docker exec -it web ¦, chroot /srv ¦
const RUNS_ANOTHER = /^(?:docker(?:-compose)?|podman|nerdctl|kubectl|oc|lxc)$/;
const TAKES_A_WORD = /^(?:-\w*[uewnc]|--(?:user|env|env-file|workdir|detach-keys|index|namespace|container|userspec|groups))$/;
function isCommandOfAnother(words) {
  const own = words.filter(isOwn);
  const isBehindOne = (index) => own.slice(0, index).some((one) => RUNS_ANOTHER.test(nameOf(one)));
  const at = own.findIndex((one, index) => nameOf(one) === "chroot" || (one.text === "exec" && isBehindOne(index)));
  if (at < 0) return false;
  const behind = own.slice(at + 1);
  const others = behind.filter((one, index) => !isOption(one) && !TAKES_A_WORD.test(textBefore(behind, index)));
  return others.length === 1; // the container or the folder alone
}
const programOf = (word) => PROGRAMS.find(({ name }) => name.test(nameOf(word)));

// Whether the last of `words`, those behind the name of a `program`, is what that runs or a part of it; `head`: how that word begins, `isSplit`: it may
// be more of them.
function isItsProgram({ by, isEarly, isAll, takes, takesTwo, hasOwn, opens, skipped }, words, { head, isSplit }) {
  const last = words.length - 1;
  let [others, isGiven] = [0, false]; // words that are no options; whether the program was among the words
  const mayGive = () => !(isEarly && (others || isGiven));
  for (let at = 0; at < last; at += 1) {
    const word = words[at];
    if (opens?.test(word.text) && !others) return true;
    if (by?.test(word.text) && mayGive()) {
      // the word behind it; $x may be empty, and to a shell an option may stand between
      at = words.findIndex((one, index) => index > at && one.isSure && !isOption(one));
      if (isAll || at < 0 || at >= last || opens?.test(words[at].text)) return true;
      isGiven = !skipped;
    } else if (hasOwn?.test(word.text) && mayGive()) {
      isGiven = true;
      at += 1;
    } else if (takes?.test(word.text) || takesTwo?.test(word.text)) {
      at += takesTwo?.test(word.text) ? 2 : 1;
      if (at >= last) return false; // the value of an option
    } else if ((word.isSure || skipped) && word.text && !isOption(word)) others += 1; // sed -i '' of a Mac
  }
  if (head.startsWith("+")) return !!by?.test("+c"); // vim +'…'
  if (head.startsWith("-")) { // --command='…', -e'…', -ne'…'
    if (!by || !mayGive()) return false;
    const letters = /^-\w*/.exec(head)[0];
    const options = Array.from(letters, (_one, index) => letters.slice(0, index + 1));
    return [withoutValue(head), ...options].some((one) => by.test(one));
  }
  if (isSplit && mayGive() && (isEarly || skipped)) return true;
  return skipped !== undefined && !isGiven && (skipped ? others >= skipped : others === 0);
}

// Whether a command takes what comes to it for a file of its own language: kubectl apply -f -, docker build -
function readsAFile(words) {
  const said = textsOf(words).join(" ");
  return / (?:-\w*f|--file(?:name)?)[ =]?(?:-|\/dev\/stdin)(?= |$)/.test(said) || (said.includes(" build ") && said.endsWith(" -"));
}
// Whether a command with these words runs what comes to it from another one.
function runsInput(words) {
  if (isUnknown(words) || (!runsNone(words) && readsAFile(words))) return true;
  return calls(words).some(([word, behind]) => {
    const name = nameOf(word);
    if (READS_ITS_INPUT.test(name) || /^(?:xargs|parallel)$/.test(name)) return true; // the last two make words of it for others
    if (SOURCE.test(name)) return hasOne(behind, /^\/dev\/stdin$/);
    if (/^(?:sudo|doas)$/.test(name)) { // sudo -i, sudo -s: a shell of its own
      const at = calledAt(behind);
      return at < 0 || hasOne(behind.slice(0, at), /^-\w*[is]$/);
    }
    const program = programOf(word);
    if (!program?.isEarly && !/^(?:[rs]sh|su|runuser)$/.test(name)) return false;
    const { by, takes, hasOwn } = program;
    const isAnother = /^[rs]sh$/.test(name); // a command there, a shell when nothing is said
    const takesNext = ({ text }) => takes?.test(text) || (isAnother && by.test(text)); // an option with a word of its own
    const others = behind.filter((one, at) => !isOption(one) && !/^(?:-|\/dev\/stdin)$/.test(one.text) && !(at && takesNext(behind[at - 1])));
    if (isAnother) return others.length < 2 || isRunIn(textsOf(others.slice(1)).join(" "));
    const givenAt = behind.findIndex(({ text }) => by.test(text) || hasOwn?.test(text));
    if (givenAt >= 0) return (SHELL.test(name) || !program.isEarly) && isRunIn(behind.slice(givenAt + 1).find((one) => !isOption(one))?.text ?? "");
    if (name === "runuser") return hasOne(behind, /^-l?$/);
    return name === "su" || !others.length || hasOne(others, CONSOLE) || (SHELL.test(name) && hasOne(behind, /^-\w*s$/));
  });
}
// Whether one of the commands of a text runs what comes to it
const isRunIn = (text) => text.split(/[|;&\n]+/).some((one) => runsInput(asWords(one)));

// Whether the word `at` in [[ ]] is compared as a number there, which bash works out
function isCompared(words, at) {
  const isEnd = ({ bare }) => /^(?:&&|\|\||[()!]|\]\]|\[\[)$/.test(bare);
  const from = words.slice(0, at).map(isEnd).lastIndexOf(true) + 1;
  const to = words.findIndex((one, index) => index > at && isEnd(one));
  return hasOne(words.slice(from, to < 0 ? words.length : to), COMPARED);
}

// Whether one of the quotes in `head` is open at its end, and closed in `tail`
export const isBetweenQuotes = (head, tail) => ["'", '"'].some((quote) => tail.includes(quote) && head.split(quote).length % 2 === 0);
// Whether a value between `head` and `tail` of a word stands in quotes that are the word's own: "a = '…'". What gets that has a language, whichever; a
// JSON is written as one (languages.js).
const isInItsQuotes = (head, tail) => !isJson(head) && isBetweenQuotes(head, tail);

// Whether a command makes variables, and has such an option
const makesWith = ({ words }, option) => MAKING.test(nameIn(words)) && words.some(({ bare }) => option.test(bare));
// Whether it makes numbers of them, or names of others, which a shell works out: declare -i x, declare -n x, integer x of zsh
const makesNumbers = (command) => /^(?:integer|float)$/.test(nameIn(command.words)) || makesWith(command, /^-\w*[inFE]/);
// Whether it makes lists of them: bash reads what declare gives to one, ($(…)), as a list anew
const makesLists = (command) => command.sign === "=(" || makesWith(command, /^-\w*[aA]/);

// curl reads a file for a value that begins with @, and for one of a form with < too: only --data-raw and --form-string take any text
const CURL_READS = /^-\w*[dH]$|^--(?:data(?:-binary|-ascii)?|json|header)$/;
function isFileOfCurl(option, head) {
  const [, short, written] = /^(-[dHF])?([^]*)$/.exec(head);
  if (short === "-F" || /^(?:-\w*F|--form)$/.test(option)) return /^[\w.-]*=?$/.test(written);
  if (option === "--data-urlencode") return !written.includes("=");
  return !written && (!!short || CURL_READS.test(option));
}

// Whether git is given a setting with the place, git -c alias.x=¦ x; not git commit -c ¦
const isSettingOfGit = (words) => words.at(-1)?.text === "-c" && words.slice(1).every((one, at) => isOption(one) || /^-[cC]$/.test(words[at].text));

// Whether the word `at` is a text to printf, the word `name`: one behind what it writes, when that has %s alone
function isTextOfPrintf(words, name, at) {
  let from = name + 1;
  while (/^(?:-v|--)$/.test(words[from]?.text ?? "")) from += words[from].text === "-v" ? 2 : 1;
  if (at <= from) return false;
  const format = words[from].text;
  const written = format.replace(/\$(?:\w+|\{\w+\})/g, ""); // ${GREEN}%s${NC}: colours, but a variable alone may be any format
  return WRITES_TEXTS.test(written) && (written === format || written.includes("%s"));
}

const IN_A_SUBSCRIPT = new RegExp(String.raw`${VARIABLE}\[[^\]]*$`);
// Whether a shell works out what stands behind the `head` of a word, whatever quotes it is in (`bare`: the head with its quotes made x); `by`: the
// redirection the word belongs to
function isWorkedOut({ by, head, bare }) {
  if (/\[[^\]]*$/.test(bare) || /^[<>]&$/.test(by)) return true; // x[…], and a name behind >&: bash does
  if (IN_A_SUBSCRIPT.test(head)) return true; // "$x[…]" in quotes: zsh does
  if (/^=|(?:^|[=:])~[^/]*$/.test(bare)) return true; // =ls is the path of ls to zsh, ~root the home of another
  if (/^\w+\+?=\([^]*\)/.test(bare)) return true; // a=(x)¦: to zsh a command begins there
  return /(?:^|[^$])\{[^{}]*$/.test(bare); // {a,¦}, {1..¦}: of a comma in the value it would make more words
}

// Whether a command hands the variable `name` on to the programs behind it: export X, declare -x X; set -a hands on all of them
const HANDS_ON = /^(?:export\b|(?:declare|typeset|local|readonly) (?:.* )?-\w*x)/;
const HANDS_ON_ALL = /^(?:set (?:.* )?-(?:\w*a|o allexport)\b|setopt (?:.* )?all_?export\b)/i;
function handsOn({ words }, name) {
  const texts = textsOf(words.slice(nameAt(words)));
  const said = texts.join(" ");
  if (HANDS_ON_ALL.test(said)) return true;
  return HANDS_ON.test(said) && texts.some((one) => one === name || one.startsWith(`${name}=`));
}
// Whether a make gets the variable `name`, which a `command` gives a value: VERSION=¦ make, export VERSION=¦; make, VERSION=¦; make V=$VERSION
function isGivenToMake(command, name, all) {
  const makes = all.filter(({ words }) => calls(words).some(([word]) => MAKE.test(nameOf(word))));
  if (!makes.length) return false;
  if (makes.includes(command) || all.some((one) => handsOn(one, name))) return true;
  const isUsed = new RegExp(`\\$\\{?${name}\\b|\``); // make V=$VERSION, or V=$VERSION; make V=$V; what stands in `…` is not read
  return all.some(({ words }) => hasOne(words, isUsed));
}

// Whether a variable is more than a text once it has the value: a command, a number, a list, or a part of what make runs
function isMoreThanAText({ command, called, head, bare, all }) {
  if (COMMAND_VARIABLE.test(bare) || NUMBER_VARIABLE.test(bare) || command.level.some(makesNumbers)) return true;
  if (MAKING.test(called) && all.some(makesLists)) return true;
  const [name] = /^\w*/.exec(head);
  return isGivenToMake(command, name, all);
}

// Whether the word `at` is a name: the command itself, also one that comes out of the bracket `inner`, or a variable's, X_¦=1 and for ¦ in a b. The
// word `name` is the one before it that names the command, `called` what that says.
function isAName({ words, name, called, at, head, tail, inner, isAssigned }) {
  if (/^(?:for|select)$/.test(called) && at === name + 1) return true;
  const before = textsOf(words.slice(0, at));
  const mayBeOne = before.some((one) => /^(?:sudo|doas)$/.test(one)); // to these runA=1 is a variable, whatever quotes it is in
  const isOfAVariable = before.includes("env") || (/^\w*$/.test(head) && (mayBeOne || /^\w*(?:\[[^\]]*\])?\+?=/.test(tail)));
  return !isAssigned && (inner || !head || isOfAVariable) && isTheCommand(words, at);
}

// Whether the command itself, the word `name`, works out what its word `at` says, or reads a file or a setting there
function isReadAnew({ words, name, called, at, option, head, isAssigned, isSplit }) {
  if (NAMED.test(called) || (MAKING.test(called) && !isAssigned)) return true;
  if (NAMED_BEHIND.some(([command, its]) => command.test(called) && its.test(option))) return true;
  switch (called) {
    case "printf": return !isTextOfPrintf(words, name, at);
    case "curl": return isFileOfCurl(option, head);
    case "git": return isSettingOfGit(words.slice(name, at));
    case "[[": return isCompared(words, at);
    case "ldapsearch": return head.includes("("); // (uid=…)
    case "[":
    case "test": return isSplit;
    default: return false;
  }
}

// Whether a word is a program by the option before it, or by the one it begins with: --execute='…', and -c '…' when it looks like one
function isBehindAProgramOption({ option, head, tail }) {
  if (PROGRAM_OPTION.test(option) || PROGRAM_OPTION.test(withoutValue(head))) return true;
  return MAYBE_PROGRAM_OPTION.test(option) && !ASSIGNED.test(head) && /[\s;|&()'"]/.test(head + tail); // not docker run -e X="a …"
}

// Whether the command that `word` may name runs the last of the words `behind` it; `option`: the word before that one
function runsTheLast(word, behind, { option, head, isSplit }) {
  const name = nameOf(word);
  if (!isSplit && TAKES_A_NAME.some(([command, its]) => command.test(name) && its.test(option))) return false;
  if (AGAIN.test(name)) return true;
  if (AGAIN_BEHIND.some(([command, its]) => command.test(name) && hasOne(behind.slice(0, -1), its))) return true;
  const program = programOf(word);
  return !!program && isItsProgram(program, behind, { head, isSplit });
}

// Whether a command runs what stands in its word `at` between `head` and `tail` (`bare`: the head with its quotes made x). `inner`: the bracket it comes
// out of, "" for the value itself; `isSplit`: it may be more words then.
function isGivenToRun({ command, at, head, tail, bare, inner, isSplit, all }) {
  const { words, sign } = command;
  const { by } = words[at];
  if (isWorkedOut({ by, head, bare })) return true;
  if (sign === "=(") return false;
  if (inner === "<(" && words.some((one) => programOf(one) || READS_ITS_INPUT.test(nameOf(one)) || SOURCE.test(one.text))) return true;

  const before = words.slice(0, at);
  const name = nameAt(before);
  const called = before[name]?.text ?? "";
  const option = textBefore(words, at); // the word may be the value of it
  const mayRun = !runsNone(words);
  // curl runs nothing, but a server may read a query in what it sends, though not in a header
  const isSent = called === "curl" && !/^(?:-\w*[HAeu]|--(?:header|user-agent|referer|user))$/.test(option);
  if (called && !/^(?:for|case|select|git)$/.test(called) && (mayRun || isSent) && isInItsQuotes(head, tail)) return true;
  if (by) return by === "<<<" && runsInput(words);

  const isAssigned = ASSIGNED.test(bare) || (MAKING.test(called) && ASSIGNED.test(head)); // export "NAME=…" too
  if (isAName({ words, name, called, at, head, tail, inner, isAssigned })) return true;
  if (isUnknown(before) || isCommandOfAnother(before) || isInAnotherShell(before)) return true;
  if (isAssigned && isMoreThanAText({ command, called, head, bare, all })) return true;
  if (isReadAnew({ words, name, called, at, option, head, isAssigned, isSplit })) return true;
  if (head.includes(":") && before.some((one) => /^(?:scp|rsync)$/.test(nameOf(one)))) return true; // on another computer, whose shell may read it
  if (mayRun && isBehindAProgramOption({ option, head, tail })) return true;
  return calls(words.slice(0, at + 1)).slice(0, -1).some(([word, behind]) => runsTheLast(word, behind, { option, head, isSplit }));
}

// The commands that get what this one prints; of { …; } | sh and for …; do …; done | sh too
function readersOf(command) {
  const { level } = command;
  const ends = level.slice(level.indexOf(command) + 1).filter(({ words: [first] }) => /^(?:\}|done|fi|esac)$/.test(first?.bare ?? ""));
  const found = [];
  for (const from of [command, ...ends]) for (let one = from.next; one; one = one.next) found.push(one);
  return found;
}
// Whether a command may print the value itself; these print what it stands for: a file's text, a list, a number. A ( … ) prints what is in it.
const PRINTS_NONE = new RegExp(String.raw`^(?:[bxz]?cat|g?(?:un)?zip|tar|pg_dump(?:all)?|mysqldump|crontab|[efz]?grep|rg|wc|stat|sort|uniq|head|tail|cut|find|ls|du|df|ps|curl|wget|xz|zstd|bzip2|pv|lsof|p(?:grep|idof)|id|getent`
  + String.raw`|git|docker|podman|kubectl|aws|redis-cli|psql|mysql|systemctl|journalctl|dig|host|openssl|(?:md5|sha\d*)sum)$`);
function isPrinting({ command: { words }, at }) {
  if (at === null || words[at].by === "<<<") return true;
  return !PRINTS_NONE.test(nameOf(calledBy(words))) || words.some((one) => isOwn(one) && /^(?:echo|printf)$/.test(nameOf(one)));
}
const isPrintedToRun = ({ command, head, tail }) => readersOf(command)
  .some(({ isGroup, words }) => isGroup || runsInput(words) || (isInItsQuotes(head, tail) && !runsNone(words)));

// Whether a text is a JSON, by how it begins; behind NAME=, -d or payload= too
export const isJson = (head) => /^(?:-\w)?(?:[\w-]+=){0,2}\s*(?:\{\s*"|\[\s*["{[])/.test(head);

// Whether the value comes to be run: by the command it stands in, or by one that gets what this one prints. `around`, `all`, `rest`: as read() gives them.
function comesToBeRun({ around, all, rest }) {
  let inner = ""; // the bracket that it comes out of
  for (const { command, at: holds } of [...around].reverse()) { // from the innermost, as far as it is printed
    const word = command.words[holds]?.text.includes(MARK) ? command.words[holds] : null; // none in ( … ) of commands
    const at = word && holds;
    const [head, tail] = word?.text.split(MARK) ?? ["", ""];
    const [bare] = word?.bare.split(MARK) ?? [""];
    if (at !== null && isGivenToRun({ command, at, head, tail, bare, inner, isSplit: bare.endsWith("$("), all })) return true;
    if (!isPrinting({ command, at }) && inner !== "<(") return false; // cat <(echo …)
    if (isPrintedToRun({ command, head, tail })) return true;
    if (all.some(({ sign, words }) => sign === ">(" && runsInput(words))) return true; // tee >(sh)
    if (rest.split("|").slice(1).some(isRunIn)) return true; // what is unread
    inner = command.sign === "(" ? "" : command.sign;
  }
  return false;
}

// Where a value is to stand between `before` and `after`: {quote: the one that is open there ("" for none, "$'" for one of bash), head, tail: the rest
// of its word, isApart: whether it needs a "" before it, for run and A=1 would be runA=1, a variable, and -n in [[ -n = x ]] an operator}; null where it
// cannot stand.
export function placeIn(before, after) {
  const found = read(before + MARK + after);
  if (!found || comesToBeRun(found)) return null;
  const { quote, around } = found;
  const { command: { words }, at } = around.at(-1);
  const [head, tail] = words[at].text.split(MARK);
  const isApart = head ? /^\w+$/.test(head) && isTheCommand(words, at) : nameIn(words.slice(0, at)) === "[[";
  return { quote, head, tail, isApart };
}
