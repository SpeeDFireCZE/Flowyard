// SPDX-License-Identifier: AGPL-3.0-or-later
// What Insert writes into a command, a query and an address (plan 95); a command is run by a real shell, with values that would harm it.
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, describe, expect, it, test } from "vitest";
import { asHeld, asParameter, exampleOf, lackedBy } from "./languages.js";

const VALUE = "{{ json.name }}";
const caretIn = (marked) => [marked.replace("¦", ""), marked.indexOf("¦")];
// `marked` with the caret at its ¦, and what stands there once the value is put in; null when it is not
function put(holds, marked, expression = VALUE) {
  const [text, at] = caretIn(marked);
  const written = asHeld(holds, expression, text, at);
  return written === null ? null : `${text.slice(0, at)}${written}${text.slice(at)}`;
}

describe("a command", () => {
  const folder = mkdtempSync(join(tmpdir(), "flowyard-insert-"));
  afterAll(() => rmSync(folder, { recursive: true, force: true }));
  const quoted = (value) => (/^[\w@%+:,./-][\w@%+=:,./-]*$/.test(value) ? value : `'${value.replaceAll("'", `'"'"'`)}'`); // the filter shell_quote
  const run = (marked, value) => execFileSync("bash", ["-c", put("shell", marked).replace("{{ json.name | shell_quote }}", () => quoted(value))],
    { cwd: folder, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
  const EVIL = ["x; touch HARM; echo ", "$(touch HARM)", "`touch HARM`", "'; touch HARM; echo '", '"; touch HARM; echo "', "\ntouch HARM\n", "it's $HOME * \\", "a[$(touch HARM)]", "touch HARM/e;#"];

  it.each([
    ["printf '%s|' ¦", "a b|"], ["printf '%s|' /backup/¦.tgz", "/backup/a b.tgz|"], ["printf '%s|' \"Hello ¦!\"", "Hello a b!|"], ["printf '%s|' 'it is ¦'", "it is a b|"],
    ["# don't forget the logs\nprintf '%s|' /backup/¦.tgz", "/backup/a b.tgz|"], ["cd . # it's here\nprintf '%s|' \"¦\"", "a b|"], ["# a 5\" disk\nprintf '%s|' ¦", "a b|"],
    ["x=\"$(printf '%s|' ¦)\"; printf %s \"$x\"", "a b|"], ["x=\"$(printf '%s|' \"<¦>\")\"; printf %s \"$x\"", "<a b>|"], ["[ \"$(printf %s \"¦\")\" = 'a b' ] && printf same", "same"],
    ["cat <<EOF >/dev/null\nit's done\nEOF\nprintf '%s|' ¦", "a b|"], ["cat <<-'end.1' >/dev/null\n\tit's\n\tend.1\nprintf '%s|' \"¦\"", "a b|"], ["cat <<< ¦", "a b\n"],
    ["printf $'a\\\\' >/dev/null; printf '%s|' ¦", "a b|"], ["printf '%s|' $'a\\tb ¦'", "a\tb a b|"], ["printf '%s|' \"a\\\"¦\"", 'a"a b|'], ["printf '%s|' it\\'s ¦", "it's|a b|"],
    ["printf '%s|' \"${PWD:+x}\" \"¦\"", "x|a b|"], ["printf '%s|' `echo it` ¦", "it|a b|"], ["printf '%s|' $((1 + (2))) ¦", "3|a b|"], ["printf '%s|' \"$\" \"$¦\"", "$|$a b|"],
    ["(cd . && printf '%s|' ¦)", "a b|"], ["if true; then printf '%s|' ¦; fi", "a b|"], ["printf '%s|' '' \"\" ¦", "||a b|"], ["case ¦ in a*) printf yes;; esac", "yes"],
    ["[[ ¦ == a* && 1 -eq 1 ]] && printf yes", "yes"], ["[ \"¦\" = 'a b' ] && printf yes", "yes"], ["printf 'a\\na b\\n' | grep -c \"¦\"", "1\n"], ["printf '%s|' ¦ | cat", "a b|"],
    ["sh -c 'printf \"%s|\" \"$1\"' x ¦", "a b|"], ["export X=¦; printf '%s|' \"$X\"", "a b|"], ["X=¦; sh -c 'printf \"%s|\" \"$1\"' x \"$X\"", "a b|"], ["x=\"$(printf '%s|' '(case' ¦)\"; printf %s \"$x\"", "(case|a b|"],
    ["printf 'a b\\n' | awk -v x=\"¦\" '$0 == x'", "a b\n"], ["printf 'a b\\n' > x.txt; sed 's/a/c/' x.txt \"¦\" 2>/dev/null", "c b\n"], ["x=(1 ¦); printf '%s|' \"${x[@]}\"", "1|a b|"], ["f() { printf '%s|' \"$1\"; }; f ¦", "a b|"],
    ["printf '%s|' {{ json[\"it's\"] | length }} ¦", null]])("%j gives the value to the command as it is, and never runs it", (marked, said) => {
    if (said === null) {
      expect(put("shell", marked)).toContain("{{ json.name | shell_quote }}");
      return;
    }
    let told = "";
    try {
      told = run(marked, "a b");
    } catch (error) {
      told = error.stdout; // sed of a file that is not there
    }
    expect(told).toBe(said);
    for (const value of EVIL) {
      try {
        run(marked, value);
      } catch { // it may end with an error, as a comparison does
      }
      expect(existsSync(join(folder, "HARM")), value).toBe(false);
    }
  });

  // A value of letters alone has no quotes, and a shell read it together with what stands beside it: $DB and _PASSWORD, ~ and root, 2 and >file
  const SHELLS = ["bash", "dash", "zsh"].filter((shell) => existsSync(`/bin/${shell}`) || existsSync(`/usr/bin/${shell}`));
  const PLAIN = ["_PASSWORD", "x", "1", "2", ":h", "HOME", "b,../c", "1..3", "root", "esac", "+", "-n", "@", "a=b", "0"];
  it.each([["$x¦", "abc¦"], ["$x¦.log", "abc¦.log"], ["$1¦", "first¦"], ["$x:¦", "abc:¦"], ["${x}¦", "abc¦"], ["$x/¦", "abc/¦"], ["\"$x¦\"", "abc¦"], ["\"~¦\"", "~¦"],
    ["\"{a,¦}\"", "{a,¦}"], ["a¦b", "a¦b"], ["¦>out.txt; cat out.txt", "¦"], ["\"¦\">out.txt; cat out.txt", "¦"], ["¦ >out.txt; cat out.txt", "¦"], ["--a=¦", "--a=¦"], ["$(echo q)¦", "q¦"]])(
    "a plain value stays itself in every shell: %s", (written, wanted) => {
      for (const shell of SHELLS) {
        for (const value of PLAIN) {
          const command = put("shell", `x=abc; printf '<%s>' ${written}`).replace("{{ json.name | shell_quote }}", () => quoted(value));
          const args = [...(shell === "zsh" ? ["-f"] : []), "-c", command, "name", "first"];
          expect(execFileSync(shell, args, { cwd: folder, encoding: "utf8", env: { PATH: "/usr/bin:/bin", HOME: "/of-me" } }), `${shell}: ${command}`).toBe(`<${wanted.replace("¦", value)}>`);
        }
      }
    });

  // -n alone is an operator to [[, and there none of the value's
  it.each(["-n", "-f", "=", "x", "a=b", "-eq"])("as a text in [[ ]], also %s", (value) => {
    for (const shell of SHELLS.filter((one) => one !== "dash")) {
      for (const [written, wanted] of [["[[ ¦ = x ]]", value === "x"], ["[[ ! ¦ = x ]]", value !== "x"], ["[[ a = b || ¦ = x ]]", value === "x"], ["[[ -n ¦ ]]", true], ["[[ x = ¦ ]]", value === "x"]]) {
        const command = put("shell", `${written} && echo yes || echo no`).replace("{{ json.name | shell_quote }}", () => quoted(value));
        expect(execFileSync(shell, ["-c", command], { cwd: folder, encoding: "utf8", env: { PATH: "/usr/bin:/bin" } }), `${shell}: ${command}`).toBe(wanted ? "yes\n" : "no\n");
      }
    }
  });

  it.each(["$#x", "$+x", "$^x", "$x[1]", "$?"])("apart from %s, which zsh reads as far as the name goes", (before) => {
    expect(put("shell", `echo ${before}¦`)).toBe(`echo ${before}""{{ json.name | shell_quote }}`);
  });

  it("keeps a command's name one: runA=1 would be a variable, and what stands behind it the command", () => {
    writeFileSync(join(folder, "runA=1"), "#!/bin/sh\necho it runs\n", { mode: 0o755 });
    const command = put("shell", "PATH=.:$PATH; run¦ echo").replace("{{ json.name | shell_quote }}", () => quoted("A=1"));
    for (const shell of SHELLS) expect(execFileSync(shell, ["-c", command], { cwd: folder, encoding: "utf8" }), shell).toBe("it runs\n");
  });

  it("nowhere where it would be run (shell.test.js)", () => {
    expect(put("shell", "sh -c 'echo ¦'")).toBeNull();
  });
  it.each(['{{ vars.ssh }} "ls ¦"', "{{ vars.ssh | shell_quote }} ls ¦", "echo ¦ | {{ json.tool }}", "sudo {{ json.tool }} ¦", "A=1 {{ json.tool }} ¦"])(
    "nor among the words of a command that an expression names, which may be any: %s", (marked) => {
      expect(put("shell", marked)).toBeNull();
    });
  it.each(["echo {{ json.a | shell_quote }} ¦", "ssh-keygen -R {{ json.a | shell_quote }} && echo ¦", "cp {{ json.a | shell_quote }} /srv/¦", "sed -i {{ json.a | shell_quote }} ¦", "for f in {{ json.a }}; do echo ¦; done", "/opt/{{ json.script }}.sh ¦", "/srv/{{ json.a | shell_quote }}/run.sh ¦"])(
    "behind an expression that is a word of it: %s", (marked) => {
      expect(put("shell", marked)).toContain("{{ json.name | shell_quote }}");
    });
  it("not within quotes of their own in a text of a JSON: what reads that has a language of its own", () => {
    for (const marked of ["curl -d '{\"query\": \"{ user(name: \\\"¦\\\") { id } }\"}' x", "curl -d \"{\\\"q\\\": \\\"select 1 where host = '¦'\\\"}\" x"]) expect(put("shell", marked), marked).toBeNull();
    for (const marked of ["curl -d '{\"text\": \"it is ¦\"}' x", "curl -d \"{\\\"text\\\": \\\"it's ¦\\\"}\" x", "curl -d '{\"a\": \"b\", \"c\": \"¦\"}' x"]) expect(put("shell", marked), marked).not.toBeNull();
    for (const marked of ['f(filter: "{\\"a\\": \\"¦\\"}")', "f(q: \"select '¦'\")"]) expect(put("graphql", marked), marked).toBeNull();
    for (const marked of ['f(name: "¦")', 'f(name: "say \\"hi\\" ¦")', "f(name: \"it's ¦\")"]) expect(put("graphql", marked), marked).not.toBeNull();
    expect(put("jql", 'summary ~ "\\"¦\\""')).not.toBeNull(); // the words of a search
    // but in what people read a name in quotes is a part of the sentence
    for (const marked of ["curl -d \"{\\\"text\\\": \\\"Disk '¦' is full\\\"}\" x", "curl -d '{\"text\": \"The order \\\"¦\\\" came\"}' x"]) expect(put("shell", marked), marked).not.toBeNull();
    expect(put("graphql", "f(title: \"Disk '¦' is full\")")).not.toBeNull();
    for (const marked of ["f(q: \"select a from b where c in ('¦')\")", "f(q: \"SELECT 'x ¦' FROM t\")", "f(q: \"a LIKE '%¦%'\")", "f(q: \"'¦'\")", "f(body: \"<a href='¦'>\")"]) expect(put("graphql", marked), marked).toBeNull();
    for (const marked of ["curl -d \"{\\\"query\\\": \\\"rm '¦'\\\"}\" x", "curl -d \"{\\\"text\\\": \\\"<a href='¦'>\\\"}\" x"]) expect(put("shell", marked), marked).toBeNull();
  });
  it("shows the option of curl that takes any text, where the one that stands there may read a file", () => {
    expect(exampleOf("shell", VALUE, "curl -sS -d ")).toBe("curl --data-raw {{ json.name | shell_quote }} https://example.com");
    expect(exampleOf("shell", VALUE, "curl x; ls ")).toBe("ls {{ json.name | shell_quote }}");
  });
  it("within a JSON that is a word of it as that has a value", () => {
    expect(put("shell", "curl -d '{\"name\": \"¦\"}' x")).toBe("curl -d '{\"name\": \"'{{ json.name | inside_quotes | shell_quote }}'\"}' x");
    expect(put("shell", 'curl -d "{\\"n\\": ¦}" x', "{{ json.n }}")).toBe('curl -d "{\\"n\\": "{{ json.n | tojson | shell_quote }}"}" x');
    expect(put("shell", "echo '{¦}'")).toBe("echo '{'{{ json.name | shell_quote }}'}'"); // not every brace begins one
  });
  it("trimmed first, and its quotes are those of the command", () => {
    expect(put("shell", 'echo "Hello ¦!"', "{{ json.name | trim }}")).toBe('echo "Hello "{{ json.name | trim | shell_quote }}"!"');
    expect(put("shell", "rm -- ¦")).toBe("rm -- {{ json.name | shell_quote }}");
  });
});

// The query and the value of its parameter once it is put in at the ¦, over what stands between two of them
function asked(language, marked) {
  const start = marked.indexOf("¦");
  const end = marked.lastIndexOf("¦");
  const query = marked.replaceAll("¦", "");
  const made = asParameter(language, VALUE, query, start, end === start ? start : end - 1);
  return made && [`${query.slice(0, made.start)}${made.text}${query.slice(made.end)}`, made.value, made.number, made.taken];
}

describe("a query of SQL", () => {
  it.each([
    ["sql", "SELECT * FROM t WHERE a = ¦", "SELECT * FROM t WHERE a = %s", VALUE, 0], ["sql", "a = %s AND b LIKE '%%x' AND c = ¦ AND d = %s", "a = %s AND b LIKE '%%x' AND c = %s AND d = %s", VALUE, 1],
    ["sql", "-- customer's orders\nSELECT * FROM t WHERE id = ¦ AND state = 'paid'", "-- customer's orders\nSELECT * FROM t WHERE id = %s AND state = 'paid'", VALUE, 0],
    ["sql", "/* it's */ SELECT ¦", "/* it's */ SELECT %s", VALUE, 0], ["sql", "/* a /* b */ it's */ SELECT ¦", "/* a /* b */ it's */ SELECT %s", VALUE, 0],
    ["mysql", "/* a /* b */ SELECT ¦", "/* a /* b */ SELECT %s", VALUE, 0], ["sql", "/* a /* b /* c */ d */ e */ SELECT ¦", "/* a /* b /* c */ d */ e */ SELECT %s", VALUE, 0],
    ["sql", "SELECT bigint '¦'", "SELECT %s::bigint", VALUE, 0], ["sql", "SELECT 5 % ¦", "SELECT 5 % %s", VALUE, 0], ["sql", "SELECT $$it's$$, ¦", "SELECT $$it's$$, %s", VALUE, 0], ["sql", "SELECT E'it\\'s', ¦", "SELECT E'it\\'s', %s", VALUE, 0],
    ["sql", "SELECT \"it's\" FROM t WHERE a = ¦", "SELECT \"it's\" FROM t WHERE a = %s", VALUE, 0],
    // the whole of a text in quotes is the parameter
    ["sql", "WHERE a = '¦'", "WHERE a = %s", VALUE, 0], ["sql", "WHERE b = %s AND a LIKE '%%¦%' AND c = %s", "WHERE b = %s AND a LIKE %s AND c = %s", `%${VALUE}%`, 1],
    ["sql", "WHERE a = 'it''s ¦ ''here''' AND b", "WHERE a = %s AND b", `it's ${VALUE} 'here'`, 0], ["sql", "WHERE a = '' AND b = ¦", "WHERE a = '' AND b = %s", VALUE, 0],
    ["sql", "WHERE a = '¦ {{ json[\"it's\"] }}'", "WHERE a = %s", `${VALUE} {{ json["it's"] }}`, 0], ["sql", "at > now() - interval '¦ days'", "at > now() - %s::interval", `${VALUE} days`, 0],
    ["sql", "WHERE a LIKE'¦'AND b", "WHERE a LIKE %s AND b", VALUE, 0], ["sql", "SELECT now() AT TIME ZONE '¦'", "SELECT now() AT TIME ZONE %s", VALUE, 0], ["sql", "SELECT date'¦', a", "SELECT %s::date, a", VALUE, 0],
    ["sql", "SELECT uuid '¦'", "SELECT %s::uuid", VALUE, 0], ["sql", "at > now() - INTERVAL '¦' DAY AND b", "at > now() - %s::interval AND b", `${VALUE} DAY`, 0], ["sql", "WHERE data @> '{\"a\": \"¦\"}'", "WHERE data @> %s", "{\"a\": \"{{ json.name | inside_quotes }}\"}", 0],
    ["sql", "SELECT jsonb '{\"a\": [¦]}'", "SELECT %s::jsonb", "{\"a\": [{{ json.name | tojson }}]}", 0], ["sql", "WHERE data->>¦ = 'x'", "WHERE data->>%s = 'x'", VALUE, 0],
    ["sql", "UPDATE {{ \"%s\" | format(json.t) }} SET a = ¦ WHERE id = %s", "UPDATE {{ \"%s\" | format(json.t) }} SET a = %s WHERE id = %s", VALUE, 0],
    ["mysql", "-- a customer's\nSELECT * FROM t WHERE name = '¦'", "-- a customer's\nSELECT * FROM t WHERE name = %s", VALUE, 0], ["mysql", "WHERE a = \"¦\"", "WHERE a = %s", VALUE, 0],
    ["mysql", "# it's\nSELECT 5 --1, `it's`, 'it\\'s', ¦", "# it's\nSELECT 5 --1, `it's`, 'it\\'s', %s", VALUE, 0], ["mysql", "INTERVAL '¦' DAY", "INTERVAL %s DAY", VALUE, 0]])(
    "%s: %j", (language, marked, query, value, number) => {
      expect(asked(language, marked)).toEqual([query, value, number, 0]);
    });

  it.each([["sql", "-- it's ¦"], ["sql", "SELECT 1 -- ¦\nFROM t"], ["sql", "/* ¦ */"], ["sql", "/* a /* b */ ¦ */"], ["sql", "/* a /* b */¦"], ["sql", "/* a /* b /* c */ d */ ¦ */"], ["sql", "SELECT \"¦\""], ["sql", "SELECT $$ ¦ $$"], ["sql", "SELECT $a$ ¦ $a$"], ["sql", "SELECT E'\\'¦'"], ["sql", "SELECT U&'¦'"], ["sql", "SELECT x'¦'"],
    ["sql", "timestamp with time zone '¦'"], ["sql", "WHERE a = 'x¦"], ["sql", "WHERE a = '¦"], ["sql", "WHERE a = 'x¦y' AND b¦ = 1"], ["mysql", "WHERE a = 'it\\'s ¦'"], ["mysql", "WHERE `¦` = 1"], ["mysql", "# ¦"], ["mysql", "WHERE a = _utf8'¦'"],
    // it touches a name, a text in quotes or a %s: a part of that, or nothing at all
    ["sql", "SELECT a¦ FROM t"], ["sql", "WHERE a = ''¦"], ["sql", "WHERE a = ¦'x'"], ["sql", "WHERE a = %¦s"], ["sql", "SELECT E¦'x'"], ["sql", "SELECT interval '¦' day to second"], ["mysql", "WHERE a = 'x'¦"], ["mysql", "WHERE a = ¦`b`"],
    ["sql", "WHERE a = ¦%s"], ["sql", "WHERE příjmení¦ = 1"], ["sql", "WHERE a = ANY('{¦}')"], ["sql", "SELECT {¦"],
    // quotes of its own in the text: a path of XML or JSON, which the value would end
    ["sql", "SELECT xpath('//a[@b=\"¦\"]', x)"], ["sql", "SELECT jsonb_path_query(d, '$.a ? (@ == \"x¦\")')"], ["mysql", "SELECT JSON_EXTRACT(d, '$.\"¦\"')"],
    // a query within the query, which the database runs
    ["sql", "SELECT * FROM crosstab('SELECT a FROM t WHERE b = ¦')"], ["mysql", "PREPARE s FROM 'DELETE FROM t WHERE b = ¦'"]])(
    "%s: %j is no place for one", (language, marked) => {
      expect(asked(language, marked)).toBeNull();
    });

  it("one put over a %s takes the place of its parameter", () => {
    expect(asked("sql", "WHERE a = %s AND b = ¦%s¦")).toEqual(["WHERE a = %s AND b = %s", VALUE, 1, 1]);
    expect(asked("sql", "WHERE a ¦= %s AND b = %s¦")).toEqual(["WHERE a %s", VALUE, 0, 2]);
  });
});

test("into JQL and GraphQL a value goes as a text of theirs, into a text in quotes as what stands between them", () => {
  for (const [holds, marked, filter] of [["jql", "reporter = ¦", "tojson"], ["jql", 'project = "A\\"" AND a = ¦', "tojson"], ["jql", 'summary ~ "¦"', "inside_quotes"], ["jql", "summary ~ 'it\\'s ¦", "inside_quotes"],
    ["graphql", "# the customer's\nquery { a(b: ¦) { id } }", "tojson"], ["graphql", '{ a(b: "¦", c: 1) }', "inside_quotes"], ["graphql", '{ a(b: "x", c: ¦) }', "tojson"], ["graphql", '{ a(b: """it"s""", c: ¦) }', "tojson"]]) {
    expect(put(holds, marked), marked).toBe(marked.replace("¦", `{{ json.name | ${filter} }}`));
  }
  for (const marked of ['{ a(b: """¦""") }', "# ¦\n{ a }", "{ a # it's ¦", '{ a(b: ""¦ c: """x""") }', '{ a(b: ¦"x") }', '{ a(b: "x\\¦"")', '{ a(b: """x \\""" ¦""") }', '{ a(b: """x \\"""¦']) expect(put("graphql", marked), marked).toBeNull();
  expect(put("jql", 'summary ~ "x\\¦"" AND a')).toBeNull(); // a \ would take the value's own away
  expect(put("jql", 'summary ~ "x\\\\¦"')).toBe('summary ~ "x\\\\{{ json.name | inside_quotes }}"');
});

test("of an address: what a name behind the ? is, encoded; elsewhere as it is", () => {
  expect(put("address", "https://x.cz/find?q=¦&n=1")).toBe("https://x.cz/find?q={{ json.name | text | urlencode }}&n=1");
  expect(put("address", "https://x.cz/find?a={{ json.a }}&q=¦", "{{ json.name | trim }}")).toBe("https://x.cz/find?a={{ json.a }}&q={{ json.name | trim | urlencode }}");
  for (const marked of ["¦", "https://x.cz/files/¦", "https://x.cz/find?¦", "https://x.cz/find?q=1&¦", "https://x.cz/find?q=1#¦", '{{ json["a?b="] }}/¦']) { // a path, a whole a=1&b=2, a place in the page
    expect(put("address", marked), marked).toBe(marked.replace("¦", VALUE));
  }
});

test("nowhere beside what the engine reads in its own way: a {, a comment of its own, a statement", () => {
  for (const [holds, marked] of [["shell", "mkdir -p /srv/{¦,x}"], ["shell", "echo a {# it's #} ¦"], ["shell", "echo {% if a %} ¦"], ["shell", "echo \"$¦{#x}\" '#}'"], ["address", "https://x.cz/{¦}"], ["graphql", "{¦}"]]) expect(put(holds, marked), marked).toBeNull();
  expect(put("shell", "echo ${#PATH} ¦")).toBe("echo ${#PATH} {{ json.name | shell_quote }}");
  expect(put("shell", "curl -d '{\"a\": \"x\\¦\"}' x")).toBeNull(); // a \\ of the JSON would take the value's own away
  expect(put("shell", "curl --data-raw='{\"a\": \"¦\"}' x")).toBe("curl --data-raw='{\"a\": \"'{{ json.name | inside_quotes | shell_quote }}'\"}' x");
  expect(put("shell", "DATA='{\"a\": \"¦\"}'")).toBe("DATA='{\"a\": \"'{{ json.name | inside_quotes | shell_quote }}'\"}'");
});

test("where it may not stand, an example of how it may", () => {
  expect(["shell", "sql", "mysql", "jql", "graphql", "address"].map((holds) => exampleOf(holds, "{{ json.name | trim }}"))).toEqual(["ls {{ json.name | trim | shell_quote }}", "WHERE name = %s",
    "WHERE name = %s", "reporter = {{ json.name | trim | tojson }}", "user(name: {{ json.name | trim | tojson }})", "https://example.com/{{ json.name | trim }}"]);
});

test("what an expression written by hand lacks, so that a value stays one", () => {
  for (const [holds, expression, lacked] of [["shell", "{{ json.a | upper }}", "shell_quote"], ["shell", "{{ json.a | shell_quote }}", null], ["shell", "{{ json.a | shell_quote | upper }}", "shell_quote"],
    ["jql", "{{ json.a }}", "tojson"], ["jql", "{{ json.a | inside_quotes }}", null], ["graphql", "{{ json.a|tojson }}", null], ["sql", "{{ json.a | upper }}", "%s"], ["address", "{{ json.a }}", null], [undefined, "{{ json.a }}", null]]) {
    expect(lackedBy(holds, expression), `${holds}: ${expression}`).toBe(lacked);
  }
});

test("into a hash to the letter, blanks and all; into any other text as it came", () => {
  expect(put("exact", "¦", "{{ json.name | trim }}")).toBe(VALUE);
  expect(put("exact", "¦", '{{ json["| trim }}"] | trim }}')).toBe('{{ json["| trim }}"] }}');
  expect(put(undefined, "a ¦", "{{ json.name | trim }}")).toBe("a {{ json.name | trim }}");
});
