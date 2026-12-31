// SPDX-License-Identifier: AGPL-3.0-or-later
// Where Insert may put a value into a command (plan 95): shell.cases.txt, and what is said of such a place.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it, test } from "vitest";
import { isJson, placeIn } from "./shell.js";

const CASES = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "shell.cases.txt"), "utf8").split("\n").filter((line) => /^[+-] /.test(line));
const TIMES = 2000;
const place = (marked) => placeIn(...marked.replaceAll("⏎", "\n").split("¦"));

describe("a value in a command", () => {
  it.each(CASES.filter((one) => one[0] === "+").map((one) => [one.slice(2)]))("may stand in %s", (marked) => {
    expect(place(marked)).not.toBeNull();
  });
  it.each(CASES.filter((one) => one[0] === "-").map((one) => [one.slice(2)]))("may not stand in %s", (marked) => {
    expect(place(marked)).toBeNull();
  });
});

test("of a place, the quote that is open there and the rest of its word, as the shell gives it to the command", () => {
  const isApart = false;
  expect(place("echo ¦")).toEqual({ quote: "", head: "", tail: "", isApart });
  expect(place('echo "a \\"¦\\" b" c')).toEqual({ quote: '"', head: 'a "', tail: '" b', isApart });
  expect(place("echo x'a ¦ b'y")).toEqual({ quote: "'", head: "xa ", tail: " by", isApart });
  expect(place('x="$(printf %s $\'¦')).toEqual({ quote: "$'", head: "", tail: "", isApart });
  expect(["[[ ¦ = a ]]", "[[ a = b && ¦ = c ]]", "[[ a¦ = b ]]", "[ ¦ = a ]", "[[ a = b ]] && echo ¦", "run¦ a", "./run¦ a"].map((marked) => place(marked).isApart)).toEqual([true, true, false, false, false, true, false]);
});

test("what a script does with a variable, a file or a word of its own is for its author", () => {
  for (const marked of ["X=¦; ssh web \"ls $X\"", "for h in ¦; do ssh web \"ls $h\"; done", "bash -c 'ssh web \"ls $1\"' _ ¦", "cat ¦ | sh"]) expect(place(marked), marked).not.toBeNull();
});

const LONG = [ // [what is read, how]
  ["a ${ } that never ends", () => place(`echo \${${"$aaaaaa".repeat(TIMES)}⏎ls ¦`)],
  ["what may begin a JSON", () => isJson("-a-a-a=".repeat(TIMES))],
  ["what a file may come to", () => place(`echo ¦ | x${" build".repeat(TIMES)}`)],
  ["what may hand a variable on", () => place(`X=¦; make; declare${" -a".repeat(TIMES)}`)],
];
test.each(LONG)("%s takes no longer with each letter more", (_what, reads) => { // the page stood still for whoever opened the step (security review of 30. 12.)
  const from = performance.now();
  reads();
  expect(performance.now() - from).toBeLessThan(1000);
});

test("a long command is read at once", () => {
  const from = performance.now();
  expect(place(`${"echo 'a b' \"$(ls)\" # it's here⏎".repeat(4000)}echo ¦${" | cat".repeat(4000)}`)).not.toBeNull();
  for (const sign of ["$((", "(", "`", "${", "<<", "[[ ", "x=", "$x", "'", "case ", "$(", "sed ", "echo $x|"]) place(`x=¦;${sign.repeat(500)}`);
  expect(performance.now() - from).toBeLessThan(5000);
});
