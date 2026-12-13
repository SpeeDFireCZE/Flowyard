# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sandbox of the step Code (plan 37, after its review): a process of its own, run as a script
(`python -I code_child.py`, with an empty environment), that imports nothing of Flowyard. It reads JSON lines on
stdin and answers one JSON line each on stdout.

- The first line sets it up: {"code", "names", "steps", "env", "vars", "memory", "max_items", "max_chars"}; the code
  is compiled only (a function's body), within "compile_seconds"; its answer is ["ready"] or an error (plan 81: the
  editor's check of the syntax ends there).
- Each next line is a call: {"args": [...], "seconds": n}; the answer is {"answer": ["ok", <the result>] or [<a kind>,
  <detail>, <line>, <column>] ("thrown", "memory", "time", "deep", "promise", "nothing", "too_many", "too_big"), "log": [<the
  console's lines>, <how many were left out>]} (plan 39; lines written before a throw are kept).

The JavaScript runs in QuickJS (no files, network, modules or timers), with its own memory limit and a CPU time limit
as a backstop: Flowyard keeps the wall clock and ends the process when a call runs past it. The answer is turned into
JSON inside JavaScript, under those limits (a getter or toJSON that never ends is stopped like any other code)."""
import json
import re
import sys

import quickjs

WRAPPER = """var __flowyard = function({names}) {{
{code}
}};
// console (plan 39): after the code's function, so the code's lines keep their numbers
var __log = [], __left = 0;
var __put = function(args) {{
  if (__log.length >= {max_lines}) {{ __left++; return; }}
  const parts = [];
  for (const one of args) {{
    let text;
    try {{ text = typeof one === "string" ? one : JSON.stringify(one); }} catch (error) {{ text = String(one); }}
    parts.push(text === undefined ? String(one) : text);
  }}
  __log.push(parts.join(" ").slice(0, {max_line}));
}};
var console = {{ log: (...args) => __put(args), info: (...args) => __put(args), warn: (...args) => __put(args),
  error: (...args) => __put(args), debug: (...args) => __put(args) }};
var __take = function() {{
  const taken = JSON.stringify([__log, __left]);
  __log = []; __left = 0;
  return taken;
}};
var __run = function(argsJson) {{
  const args = JSON.parse(argsJson);
  args.push(__steps, __env, __vars);
  const result = __flowyard.apply(null, args);
  if (result !== null && (typeof result === "object" || typeof result === "function")
      && typeof result.then === "function") return '["promise"]';
  if (Array.isArray(result) && result.length > {max_items}) return '["too_many"]';
  const text = JSON.stringify(result);
  if (text === undefined) return '["nothing"]';
  if (text.length > {max_chars}) return '["too_big"]';
  return '["ok",' + text + ']';
}};"""
LINE = re.compile(r"<input>:(\d+)(?::(\d+))?")


def _limit_the_process() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (2**30, 2**30))  # a gigabyte: Python, QuickJS and the answer
    except (ImportError, ValueError, OSError):
        pass


def _error(error: Exception) -> list:
    if isinstance(error, quickjs.StackOverflow):
        return ["deep", "", 0, 0]
    words = str(error)
    first = words.splitlines()[0] if words else ""
    if first.startswith("InternalError: interrupted"):
        return ["time", "", 0, 0]
    if first.startswith("InternalError: out of memory"):
        return ["memory", "", 0, 0]
    found = LINE.search(words)
    # the code's own line: the wrapper's first line taken off; its column as it is (the code's lines start the line)
    return ["thrown", first[:300], max(1, int(found.group(1)) - 1) if found else 0,
            int(found.group(2)) if found and found.group(2) else 0]


def main() -> None:
    _limit_the_process()
    setup = json.loads(sys.stdin.readline())
    context = quickjs.Context()
    context.set_memory_limit(int(setup["memory"]))
    context.set_time_limit(float(setup.get("compile_seconds", 5)))  # the wrapper only defines the code: compiles it
    out = sys.stdout
    try:
        context.set("__steps", context.parse_json(json.dumps(setup["steps"])))
        context.set("__env", setup["env"])
        context.set("__vars", context.parse_json(json.dumps(setup.get("vars") or {})))
        if setup.get("vars_closed"):  # not the run's to read: whatever asks `vars` for anything throws
            context.eval("__vars = new Proxy({}, Object.fromEntries("
                         "['get', 'has', 'ownKeys', 'getOwnPropertyDescriptor'].map("
                         "(trap) => [trap, () => { throw new Error(%s); }])));" % json.dumps(setup["vars_closed"]))
        context.eval(WRAPPER.format(names=", ".join(setup["names"]), code=setup["code"],
                                    max_lines=int(setup.get("max_lines", 200)), max_line=int(setup.get("max_line", 1000)),
                                    max_items=int(setup["max_items"]), max_chars=int(setup["max_chars"])))
        run, take = context.get("__run"), context.get("__take")
        ready = ["ready"]
    except (quickjs.JSException, quickjs.StackOverflow) as error:
        run, take, ready = None, None, _error(error)
    out.write(json.dumps(ready) + "\n")
    out.flush()
    for line in sys.stdin:
        if run is None:
            break
        call = json.loads(line)
        context.set_time_limit(float(call["seconds"]) * 4 + 1)  # a backstop: Flowyard keeps the wall clock
        try:
            answer = run(json.dumps(call["args"]))
            answer = answer if isinstance(answer, str) else json.dumps(["nothing"])
        except (quickjs.JSException, quickjs.StackOverflow) as error:
            answer = json.dumps(_error(error))
        try:
            lines = take()
        except (quickjs.JSException, quickjs.StackOverflow):  # out of memory or time: the lines are lost
            lines = "[[], 0]"
        out.write('{"answer": ' + answer + ', "log": ' + (lines if isinstance(lines, str) else "[[], 0]") + "}")
        out.write("\n")
        out.flush()


if __name__ == "__main__":
    main()
