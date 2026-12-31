// SPDX-License-Identifier: AGPL-3.0-or-later
// The tick under a command that leaves something in the background (the owner, 30. 12. 2026: "ticked, the wait is there; not ticked, it is not").
import { describe, expect, it, test } from "vitest";
import { backgroundIn, setWait } from "./waiting.js";

const LEFT = [ // [what stands there, what it is once ticked]
  ["a &", "a & wait $!"], ["a&", "a& wait $!"], ["a & \n", "a & wait $! \n"], ["nohup ./a.sh > /dev/null 2>&1 &", "nohup ./a.sh > /dev/null 2>&1 & wait $!"],
  ["a & b &", "a & b & wait"], ["a &\nb &\n", "a &\nb & wait\n"], ["( a; b ) &", "( a; b ) & wait $!"], ["a | b &", "a | b & wait $!"], ["a && b &", "a && b & wait $!"],
  // the exit code of the command in the foreground stays: behind a ; or on a line of its own the wait hid its failure
  ["a & b", "a & b && wait $!"], ["a & b;", "a & b && wait $!;"], ["a & b # why", "a & b && wait $! # why"], ["a & # why", "a & wait $! # why"], ["a & ( b )", "a & ( b ) && wait $!"],
  ["cd /srv && a & echo started", "cd /srv && a & echo started && wait $!"], ["a &\ncat > f <<E\nx & y\nE", "a &\ncat > f <<E && wait $!\nx & y\nE"],
  ["cat > f <<E &\nx & y\nE", "cat > f <<E & wait $!\nx & y\nE"], ["a & b > f 2>&1", "a & b > f 2>&1 && wait $!"], ["a & b | c", "a & b | c && wait $!"], ["a & b || c", "a & b || c && wait $!"],
  // a loop leaves as many as it goes round; what an if starts may not run, and then there is no $!
  ["for i in 1 2; do a $i & done", "for i in 1 2; do a $i & done && wait"], ["while read x; do a & done < f", "while read x; do a & done < f && wait"],
  ["for i in 1 2\ndo\n  a &\ndone\n", "for i in 1 2\ndo\n  a &\ndone && wait\n"], ["while x; do { a & } done", "while x; do { a & } done && wait"], ["if x; then a & fi", "if x; then a & fi && wait"],
  ["if x; then { a & } fi", "if x; then { a & } fi && wait"], ["{ a & }; b", "{ a & }; b && wait"],
  ["case x in a) b & ;; *) c ;; esac", "case x in a) b & ;; *) c ;; esac && wait"], ["x && { a & }", "x && { a & } && wait"],
  ["for i in 1 2; do b; done; a &", "for i in 1 2; do b; done; a & wait $!"], ["for i in 1 2; do a; done &", "for i in 1 2; do a; done & wait $!"], ["{ a; } | b &", "{ a; } | b & wait $!"],
  ["b | while read x; do c; done; a &", "b | while read x; do c; done; a & wait $!"], ["echo for you &", "echo for you & wait $!"],
  // of those before only a wait for all is one for all
  ["a & wait; b &", "a & wait; b & wait $!"], ["a & b & wait $!; c &", "a & b & wait $!; c & wait"], ["for i in 1 2; do wait; a & done", "for i in 1 2; do wait; a & done && wait"],
  // nor one that may be passed over, or that another shell runs
  ["a & x && wait; b &", "a & x && wait; b & wait"], ["a & wait | b; c &", "a & wait | b; c & wait"], ["a & wait & b &", "a & wait & b & wait"], ["a & wait &", "a & wait & wait"], ["a & wait $! &", "a & wait $! & wait"],
  ["a & wait && b &", "a & wait && b & wait"], ["for i in 1 2; do a & x && break; wait; done; b &", "for i in 1 2; do a & x && break; wait; done; b & wait"],
  ["a & > wait x", "a & > wait x && wait $!"], ["a & wait | b", "a & wait | b && wait $!"], ["a & p=$!; wait $p | tee log", "a & p=$!; wait $p | tee log && wait $!"],
  ["a & for p in $!; do wait $p; done | b", "a & for p in $!; do wait $p; done | b && wait $!"], ["a & { wait; } | b", "a & { wait; } | b && wait $!"],
  // where one may have waited for it, a second wait $! ends with 127 to bash, though all went well
  ["a & b || wait", "a & b || wait && wait"], ["a & x && wait; c", "a & x && wait; c && wait"], ["a & x && wait && c", "a & x && wait && c && wait"],
  ["a & if x; then wait; fi", "a & if x; then wait; fi && wait"], ["a & if x; then wait $!; fi; b", "a & if x; then wait $!; fi; b && wait"],
  // what waits for one of several stays, and what stands behind it is run as late as before
  ["a & b & wait $!", "a & b & wait $! && wait"], ["a & b & wait $!; c", "a & b & wait $!; c && wait"], ["a &\nb &\nwait $!\nc\n", "a &\nb &\nwait $!\nc && wait\n"],
  ["a & b & x; wait $! && c", "a & b & x; wait $! && c && wait"], ["a & b & wait $! || c", "a & b & wait $! || c && wait"],
  // before an && a shell overlooks its set -e in a loop, a branch or a list: it went on where it had stopped
  ["set -e\na &\nfor i in 1 2; do b; c; done", "set -e\na &\nfor i in 1 2; do b; c; done; wait $!"], ["set -eu\nif x; then a & fi", "set -eu\nif x; then a & fi; wait"],
  ["set -euo pipefail\na & ( b; c ) # why", "set -euo pipefail\na & ( b; c ); wait $! # why"], ["set -o errexit; a & { b; c; }", "set -o errexit; a & { b; c; }; wait $!"],
  ["set -e\na & b | while read x; do c; d; done\n", "set -e\na & b | while read x; do c; d; done; wait $!\n"], ["set -e; a & echo $(b; c)", "set -e; a & echo $(b; c); wait $!"],
  ["set -e\na & b", "set -e\na & b && wait $!"], ["set -e; set +e; a & { b; c; }", "set -e; set +e; a & { b; c; } && wait $!"], ["set -o pipefail; a & { b; c; }", "set -o pipefail; a & { b; c; } && wait $!"],
  ["set -- -e; a & { b; c; }", "set -- -e; a & { b; c; } && wait $!"], ["echo set -e; a & { b; c; }", "echo set -e; a & { b; c; } && wait $!"],
  ["set -e; a & if b && ! c; then d; fi", "set -e; a & if b && ! c; then d; fi; wait $!"], ["set -e; a & while [ ! -f x ]; do b; done", "set -e; a & while [ ! -f x ]; do b; done; wait $!"],
  ["set -e; a & b && c", "set -e; a & b && c && wait $!"], ["( set -e; b; c ); a & { b; c; }", "( set -e; b; c ); a & { b; c; } && wait $!"],
  // where a failure is hidden from it, or nobody can tell whether it holds, or a trap runs at each: all of it stays as it was
  ["set -e; a & for i in 1 2; do b && c; done", "set -e; a & for i in 1 2; do b && c; done; (exit $?) && wait $!"], ["set -e; a & b && { c; d; } # why", "set -e; a & b && { c; d; }; (exit $?) && wait $! # why"],
  ["set -e; a & { b; ! c; }", "set -e; a & { b; ! c; }; (exit $?) && wait $!"], ["set -e; a & if b; then c || d; fi;", "set -e; a & if b; then c || d; fi; (exit $?) && wait $!;"],
  ["if x; then set -e; fi\na & { b; c; }\n", "if x; then set -e; fi\na & { b; c; }; (exit $?) && wait $!\n"], ["x && set -e; a & { b; c; }", "x && set -e; a & { b; c; }; (exit $?) && wait $!"],
  ["set $opts; a & { b; c; }", "set $opts; a & { b; c; }; (exit $?) && wait $!"], ["a & for i in 1 2; do set -e; b; c; done", "a & for i in 1 2; do set -e; b; c; done; (exit $?) && wait $!"],
  ["a & ( set -e; b; c )", "a & ( set -e; b; c ); (exit $?) && wait $!"], ["shopt -so errexit; a & { b; c; }", "shopt -so errexit; a & { b; c; }; (exit $?) && wait $!"],
  ["trap 'x' ERR; a & b", "trap 'x' ERR; a & b; (exit $?) && wait $!"], ["trap 'x' ERR; a & b & c", "trap 'x' ERR; a & b & c; (exit $?) && wait"],
  ["if x; then set -e; fi; a & b", "if x; then set -e; fi; a & b && wait $!"], ["trap 'b' ERR; a &", "trap 'b' ERR; a & wait $!"], ["trap 'b' EXIT; a & c", "trap 'b' EXIT; a & c && wait $!"],
  ["cd /srv || exit 1\na &", "cd /srv || exit 1\na & wait $!"], ["exec > log 2>&1\na &", "exec > log 2>&1\na & wait $!"], ["a & ( exit 3 )", "a & ( exit 3 ) && wait $!"],
  ["a {{ json.x | shell_quote }} &", "a {{ json.x | shell_quote }} & wait $!"], ["curl http://x/?a=1&b=2", "curl http://x/?a=1&b=2 && wait $!"], // which a shell takes for one in the background
];
const WAITED = [ // [what stands there, what it is once the tick is gone]
  ["a & wait", "a &"], ["a & wait $!", "a &"], ["a &\nwait", "a &"], ["a & b & wait", "a & b &"], ["a & b && wait $!", "a & b"], ["a & b; wait", "a & b"], ["a & b; wait;", "a & b;"],
  ["a & # why\nwait $!", "a & # why"], ["a & b # why\nwait", "a & b # why"], ["for i in 1 2; do a & done; wait", "for i in 1 2; do a & done"], ["a & wait 2>/dev/null", "a &"],
  ["trap 'x' ERR; a & b; wait", "trap 'x' ERR; a & b"], ["if x; then set -e; fi; a & { b; c; }; wait", "if x; then set -e; fi; a & { b; c; }"],
  ["a & wait $!; b & wait $!", "a & wait $!; b &"], ["a & b & wait $!; wait", "a & b & wait $!"], // each has its own
];
const BY_HAND = [ // it waits in a way of its own, which is not for the window to change: the tick has the wait at the end alone (the owner, 30. 12.)
  "a & wait; echo ok", "a &\nwait\necho ok", "a & wait && echo ok", "a & b; wait; echo ok", "a & x; wait && c", "a & x\nwait && c", "a & x; wait\nc", "a & # why\nwait; b", "a & wait $!; c",
  "a & p=$!\nb & q=$!\nwait $p && wait $q", "for i in 1 2; do a $i & pids=\"$pids $!\"; done; wait $pids", "a & b & wait %1 %2", "a & wait $(jobs -p)", "a & wait; wait", "a & wait %1",
  "a &\nif wait $!; then b; else c; fi", "a &\nif ! wait $!; then b; fi", "a & wait $! || b", "a & r=0; wait $! || r=$?; exit $r", "a &\nwait $!\nexit $?", "for i in 1 2; do a & wait; done",
  "f() { a & }\nf; f; wait", "f() { a & wait; }\nf", "a & wait '$!'",
];
const NONE = ["", "ls -l", "a && b", "a || b", "a 2>&1", "a >&2", "a &> x", "a &>> x", "a |& b", "echo 'a & b'", 'echo "a & b"', "echo a \\& b", "# a &", "ls # a &", "sh -c 'a &'",
  "cat <<E\na & b\nE", "[[ a & b ]]", "echo {{ json.a & json.b }}", "case x in a) b ;& c) d ;; esac", "wait", "a; wait",
  "ssh web 'a &' && b",
  // not finished
  "a & b &&", "a & b |", "a & b \\", "a & echo 'b", "a & (b", "a & $(b", "a & echo {{ json.name }", "a & {{", "a & [[ -f x", "a &!", "a & !", "for i in 1 2; do a &", "a & }",
  "cat f\n| grep x", "a & | b", "do & wait"]; // no command

const LOST = [ // no wait can be added out here, and there is none
  "(a &)", "x=$(a &)", "(a &); b &", "{ a & } &", "for i in 1 2; do a & done &", "{ a & } && b &", "{ a & b; } | c", "cat f | while read x; do a & done",
  // nor behind what ends the shell, or lets go of it, or in what is called who knows how often
  "a &\nexit 0", "a & [ -f x ] || exit 0; b", "a & exec b", "a & disown", "a\ndisown &", "for i in 1 2; do x || exit; a & done", "f() { a & }\nf 1\nf 2", "function f\n{ a & }\nf",
  // $! is what stands in <( ) then, and a wait for all waits for a tee that never ends
  "exec > >(tee -a log) 2>&1\nfor i in 1 2; do a & done\necho sent", "a &\nwhile read x; do b; done < <(c)", "a & diff <(b) <(c)", "coproc a; b &",
];
const UNKNOWN = ["{ a & wait & } | b &", "(a & wait); b & (c &)", "function f { a & }; f", "a & mapfile x < <(b); wait $!", "a & b > >(c); wait", "a & b & wait $!; exit 0"]; // one is there: whether for all, who knows

describe("a command in the background", () => {
  it.each(LEFT)("%s: ticked it is waited for, and the text comes back", (left, waited) => {
    expect(backgroundIn(left)).toMatchObject({ waits: false, isLocked: false });
    expect(setWait(left, true)).toBe(waited);
    expect(backgroundIn(waited)).toMatchObject({ waits: true, isLocked: false });
    expect(setWait(waited, false)).toBe(left);
  });
  it.each(WAITED)("%s: waits, until the tick is gone", (waited, left) => {
    expect(backgroundIn(waited)).toMatchObject({ waits: true, isLocked: false });
    expect(setWait(waited, false)).toBe(left);
    expect(backgroundIn(left).waits).toBe(false);
  });
  it.each(BY_HAND.map((one) => [one]))("%s: waits by itself, and nobody changes that", (text) => {
    expect(backgroundIn(text)).toMatchObject({ waits: true, isLocked: true });
    for (const isOn of [true, false]) expect(setWait(text, isOn)).toBe(text);
  });
  it.each(LOST.map((one) => [one]))("%s: nobody waits, and none can be added", (text) => {
    expect(backgroundIn(text)).toMatchObject({ waits: false, isLocked: true });
    for (const isOn of [true, false]) expect(setWait(text, isOn)).toBe(text);
  });
  it.each([...NONE, ...UNKNOWN].map((one) => [one]))("%s: there is none, or nobody can tell", (text) => {
    expect(backgroundIn(text)).toBeNull();
    for (const isOn of [true, false]) expect(setWait(text, isOn)).toBe(text);
  });
});

test("of several, a wait for the last one is not for the whole command", () => {
  expect(backgroundIn("a & b & wait $!")).toMatchObject({ waits: false, isLocked: false });
  expect(setWait("a & b & wait $!", false)).toBe("a & b & wait $!");
});

test("a wait without the one it is for tells of no failure", () => {
  const isBlind = (text) => backgroundIn(text).isBlind;
  expect(["a &", "a & b", "a & wait $!"].map(isBlind)).toEqual([false, false, false]);
  expect(["a & b &", "if x; then a & fi", "for i in 1; do a & done", "a & wait", "a & b & wait"].map(isBlind)).toEqual([true, true, true, true, true]);
});

test("a tick set where it is set already changes nothing", () => {
  for (const text of ["a & wait $!", "a & wait; echo ok"]) expect(setWait(text, true)).toBe(text);
  for (const text of ["a &", "a & b"]) expect(setWait(text, false)).toBe(text);
});
