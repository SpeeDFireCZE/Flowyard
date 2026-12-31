// SPDX-License-Identifier: AGPL-3.0-or-later
// The tick under a command that leaves something in the background, against real shells: what is ticked waits for all of it, and the rest of the
// command is run as it was, as late, and with the same failure (review of plan 97: the texts alone looked right).
import { execFile, spawnSync } from "node:child_process";
import { describe, expect, it } from "vitest";
import { backgroundIn, setWait } from "./waiting.js";

const SHELLS = ["bash", "dash", "zsh"].filter((shell) => spawnSync(shell, ["-c", "exit 0"]).status === 0); // none on Windows
const COMMANDS = 'ok() { echo "$1"; }\nno() { echo "$1"; return 7; }\nsoon() { sleep 0.2; echo "soon $1"; return "${2:-0}"; }\nlate() { sleep 0.6; echo "late $1"; return "${2:-0}"; }\n';
const TOLD = '"$1" -c "$2"; echo "end $?"'; // what is written behind the end nobody waited for

const run = (shell, text) => new Promise((resolve) => {
  execFile("sh", ["-c", TOLD, "sh", shell, COMMANDS + text], { timeout: 20000 }, (_error, stdout) => resolve(stdout.trim().split("\n")));
});

const TICKED = [ // [command, what is seen once it is ticked]
  ["late 1 &", ["late 1", "end 0"]],
  ["late 1 3 &", ["late 1", "end 3"]], // the exit code of the only one
  ["late 1 3 & soon 2 &", ["soon 2", "late 1", "end 0"]],
  ["late 1 & ok 2", ["2", "late 1", "end 0"]],
  ["late 1 & wait &", ["late 1", "end 0"]], // that one waits in the background itself, for nobody
  ["late 1 & no 2", ["2", "end 7", "late 1"]], // its failure stays the failure of all
  ["for i in 1 2; do late $i & done; ok 3", ["3", "late 1", "late 2", "end 0"]],
  ["late 1 & soon 2 & wait $!; ok 3", ["soon 2", "3", "late 1", "end 0"]], // the wait written by hand comes as early as before
  ["set -e\nlate 1 &\nfor i in 1 2; do no $i; ok behind; done", ["1", "end 7", "late 1"]], // it does not go on behind the failure
  ["set -e\nlate 1 &\nfor i in 1 2; do ok $i; done", ["1", "2", "late 1", "end 0"]],
  ["set -e; late 1 3 & { ok 2; }", ["2", "late 1", "end 3"]],
  ["late 1 & if ok 2; then wait; fi; ok 3", ["2", "late 1", "3", "end 0"]], // to wait for it by its name again would be a failure in bash
  ["late 1 & if ok 2; then wait $!; fi", ["2", "late 1", "end 0"]],
  ["late 1 & p=$!; wait $p 2> /dev/null | cat; ok 2", ["2", "late 1", "end 0"]], // that one is another shell, which has no such command
  ["set -e; late 1 & for i in 1 2; do no $i && ok behind; done", ["1", "2", "end 7", "late 1"]], // nor is one hidden that set -e passes over
  ["set -e; late 1 3 & for i in 1 2; do ok $i && ok behind; done", ["1", "behind", "2", "behind", "late 1", "end 3"]],
];

describe.concurrent.each(SHELLS)("%s", (shell) => {
  it.each(TICKED)("%s", async (text, wanted) => {
    expect(backgroundIn(text)).toMatchObject({ waits: false, isLocked: false });
    const seen = await run(shell, setWait(text, true));
    const sorted = text.startsWith("for") ? [...seen.slice(0, 1), ...seen.slice(1, -1).sort(), ...seen.slice(-1)] : seen; // the two end at once
    expect(sorted).toEqual(wanted);
  });
});
