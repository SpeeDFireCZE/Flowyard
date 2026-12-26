// SPDX-License-Identifier: AGPL-3.0-or-later
// The Code step's names marked as they are written (plan 81; the owner, 11. 12.: "jako VS Code"): the code read with
// Acorn (MIT, vendored, vetted 11. 12.), a name used that nothing declares - not a declaration, a parameter, the
// mode's names nor the engine's globals - is marked where it stands; a name of n8n's ($, $input, $json, …) is marked as
// n8n's. Scopes are not told apart: a name declared anywhere counts everywhere (no false marks, a few missed). Code
// that does not parse marks no names: the server says where its syntax fails (QuickJS, nodes/code.py).
import { parse } from "acorn";

// QuickJS's own globals (Object.getOwnPropertyNames(globalThis); tests/test_code_check.py compares them)
export const GLOBALS = ["AggregateError", "Array", "ArrayBuffer", "AsyncDisposableStack", "Atomics", "BigInt",
  "BigInt64Array", "BigUint64Array", "Boolean", "DOMException", "DataView", "Date", "DisposableStack", "Error",
  "EvalError", "FinalizationRegistry", "Float16Array", "Float32Array", "Float64Array", "Function", "Infinity",
  "Int16Array", "Int32Array", "Int8Array", "InternalError", "Iterator", "JSON", "Map", "Math", "NaN", "Number",
  "Object", "Promise", "Proxy", "RangeError", "ReferenceError", "Reflect", "RegExp", "Set", "SharedArrayBuffer",
  "String", "SuppressedError", "Symbol", "SyntaxError", "TypeError", "URIError", "Uint16Array", "Uint32Array",
  "Uint8Array", "Uint8ClampedArray", "WeakMap", "WeakRef", "WeakSet", "atob", "btoa", "decodeURI",
  "decodeURIComponent", "encodeURI", "encodeURIComponent", "escape", "eval", "globalThis", "isFinite", "isNaN",
  "parseFloat", "parseInt", "performance", "queueMicrotask", "undefined", "unescape"];
const OWN = ["console", "arguments"];  // the sandbox's console (nodes/code_child.py); a function's arguments
// the names the code's function takes (nodes/code.py NAMES)
const MODE_NAMES = { all: ["items", "files", "steps", "env", "vars"],
  each: ["item", "index", "files", "steps", "env", "vars"] };

function isNode(value) {
  return value !== null && typeof value === "object" && typeof value.type === "string";
}

// Every name a pattern declares (a variable, a parameter, a catch's), its defaults and computed keys read as code.
function bind(pattern, found) {
  if (!pattern) return;
  if (pattern.type === "Identifier") found.declared.add(pattern.name);
  else if (pattern.type === "ObjectPattern") {
    for (const one of pattern.properties) {
      if (one.type === "RestElement") bind(one.argument, found);
      else {
        if (one.computed) visit(one.key, found);
        bind(one.value, found);
      }
    }
  } else if (pattern.type === "ArrayPattern") pattern.elements.forEach((one) => bind(one, found));
  else if (pattern.type === "RestElement") bind(pattern.argument, found);
  else if (pattern.type === "AssignmentPattern") {
    bind(pattern.left, found);
    visit(pattern.right, found);
  } else visit(pattern, found);  // a member of an object as an assignment's target
}

// The children of a node that are no names to know: a property's or a key's name, a label.
function skipped(node, key) {
  if (node.computed) return false;
  return (key === "property" && node.type === "MemberExpression")
    || (key === "key" && ["Property", "MethodDefinition", "PropertyDefinition"].includes(node.type))
    || (key === "label" && ["LabeledStatement", "BreakStatement", "ContinueStatement"].includes(node.type))
    || node.type === "MetaProperty";
}

function visit(node, found) {
  if (!isNode(node)) return;
  switch (node.type) {
    case "Identifier":
      found.used.push(node);
      return;
    case "VariableDeclarator":
      bind(node.id, found);
      visit(node.init, found);
      return;
    case "FunctionDeclaration": case "FunctionExpression": case "ArrowFunctionExpression":
      if (node.id) found.declared.add(node.id.name);
      node.params.forEach((one) => bind(one, found));
      visit(node.body, found);
      return;
    case "ClassDeclaration": case "ClassExpression":
      if (node.id) found.declared.add(node.id.name);
      visit(node.superClass, found);
      visit(node.body, found);
      return;
    case "CatchClause":
      bind(node.param, found);
      visit(node.body, found);
      return;
    default:
  }
  for (const [key, value] of Object.entries(node)) {
    if (key === "type" || key === "loc" || skipped(node, key)) continue;
    if (Array.isArray(value)) value.forEach((one) => visit(one, found));
    else visit(value, found);
  }
}

// [{kind: "unknown" or "n8n", name, line, column (from 1), start, end}] in the code's order.
export function nameMarks(code, mode = "all") {
  let tree;
  try {
    tree = parse(String(code || ""), { ecmaVersion: "latest", sourceType: "script", locations: true,
      allowReturnOutsideFunction: true, allowAwaitOutsideFunction: true });
  } catch {
    return [];
  }
  const found = { declared: new Set(), used: [] };
  visit(tree, found);
  const known = new Set([...GLOBALS, ...OWN, ...(MODE_NAMES[mode] || MODE_NAMES.all), ...found.declared]);
  return found.used.filter((one) => one.name.startsWith("$") || !known.has(one.name))
    .sort((a, b) => a.start - b.start)
    .map((one) => ({ kind: one.name.startsWith("$") ? "n8n" : "unknown", name: one.name, line: one.loc.start.line,
      column: one.loc.start.column + 1, start: one.start, end: one.end }));
}

// The caret's place of a line and a column, each from 1 (a column past its line: the line's end); a column counts
// letters, as the server's, a letter of two halves (an emoji) once.
export function offsetOf(text, line, column) {
  const lines = String(text || "").split("\n");
  if (line > lines.length) return String(text || "").length;
  const before = lines.slice(0, Math.max(0, line - 1)).reduce((sum, one) => sum + one.length + 1, 0);
  return before + [...lines[Math.max(0, line - 1)]].slice(0, Math.max(0, column - 1)).join("").length;
}
