<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The window of a step (design of the editor, E2; plan 16, Task 3): over the whole height, Input |
     the middle | Output. Input and Output show what came in and how the step ended (its state, its
     items) in the editor's last run, or in the run of the tab Runs (mode "run"; design of runs, B7;
     StepData); the middle has the tabs Parameters (the form of the step's parameters, fields.js) and
     Settings (how it handles a failed item: On error and Retry, B2); a start step's Parameters end with
     its Action on failure (failure.js; plan 17). In mode "run" and for a reader
     the middle is read only, and a run's step is neither renamed nor deleted. A change is the editor's at once (and one step of undo); Save stores it.
     A field shows what is stored and leaves alone what is being typed (stored.js); a JSON with a mistake stays in its
     field until it is mended (unkept.js). The problems of the step stand at their fields, those of a field that is not
     shown at the top. Escape, × or a click beside it closes it; the window takes the focus (tabindex -1), so a click on
     its text keeps Escape and Delete in it, and what it covers is inert meanwhile. -->
<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { focusBeside } from "../focusBack.js";
import { oneAtATime } from "../oneAtATime.js";
import { t, tn } from "../texts.js";
import Icon from "../canvas/Icon.vue";
import { iconOfType } from "../canvas/stepIcons.js";
import { NOT_A_NUMBER, addressOf, fillInsAt, fromField, outOfRange, removeRow, shown, toField, unitOf } from "./fields.js";
import { groupsOf, placed, placeOf, tidied, without } from "./groups.js";
import { ticked } from "./ticked.js";
import { usesPicker } from "./choicesPicker.js";
import ChoicesPicker from "./ChoicesPicker.vue";
import OfferedField from "./OfferedField.vue";
import RowsField from "./RowsField.vue";
import { patternSample } from "./datePattern.js";
import { FIELD_TYPE, fileExpression } from "../run/schema.js";
import { addName, fieldNames } from "./inputFields.js";
import { loadKey, missingFor, neededValues, slotOf } from "./loaded.js";
import { stepKey } from "./stepNav.js";
import RunHere from "./RunHere.vue";
import StepData from "../run/StepData.vue";
import ItemsView from "../run/ItemsView.vue";
import NewCredential from "./NewCredential.vue";
import WebhookTokens from "./WebhookTokens.vue";
import JiraHook from "./JiraHook.vue";
import MailLooks from "./MailLooks.vue";
import CodeField from "./CodeField.vue";
import CronField from "./CronField.vue";
import InputBefore from "../run/InputBefore.vue";
import { MARKS, goesOn, runStatus, stepThatFailed } from "../run/history.js";
import { touchFirst } from "../touch.js";
import { openingTab, outputLine } from "./tabs.js";
import { actionOf, choiceOf, savedProblem, stepChoices, workflowOptions } from "./failure.js";
import { addressesOf, isCalled } from "./webhook.js";
import FormFields from "./FormFields.vue";
import DataFields from "./DataFields.vue";
import PeoplePicker from "./PeoplePicker.vue";
import VariablesPicker from "./VariablesPicker.vue";
import FormLogin from "./FormLogin.vue";
import ConditionRows from "./ConditionRows.vue";
import HowMany from "../build/HowMany.vue";
import NamedRows from "./NamedRows.vue";
import { combineOf, conditionIn, isOlder, nowOf, questions, readerFor, switchIn } from "./preview.js";
import ExprField from "./ExprField.vue";
import { api } from "../api.js";
import { PACKAGE_ENDS, neighbours, outputWords } from "../graph.js";
import { whyRefused } from "../saving.js";
import { copyText } from "./clipboard.js";
import { asCode, asJson, chosenIn, expressionAround, putInto, withoutBraces } from "./insert.js";
import { asHeld, asParameter, exampleOf, lackedBy } from "./languages.js";
import { coverInert } from "./inert.js";
import { backToCaret, vStored } from "./stored.js";
import { dropText, keepText, unkept } from "./unkept.js";
import Unlisted from "./Unlisted.vue";
import WaitForAll from "./WaitForAll.vue";
import BuildWindow from "../build/BuildWindow.vue";
import { useBuilding } from "../build/useBuilding.js";
import { BUILD } from "../canvas/icons.js";

const props = defineProps({
  node: { type: Object, required: true },
  // the side it was reached by (its side button or Alt and an arrow): the focus stays on that side's button, so the
  // next press goes on (review of 7. 12.: in the name field, Alt and an arrow is the field's own on a Mac)
  arrivedBy: { type: String, default: "" },
  type: { type: Object, required: true },
  problems: { type: Array, default: () => [] },
  readOnly: { type: Boolean, default: false },
  run: { type: Object, default: null }, // the editor's last run, or the run of the tab Runs, as the API reads it
  mode: { type: String, default: "edit" }, // "edit" or "run" (the tab Runs: read only, no rename or delete)
  files: { type: Function, default: () => "" }, // the address of a run's file by its id ("": none)
  steps: { type: Array, default: () => [] }, // the flow's steps
  workflow: { type: String, default: "" }, // none in the maker of steps, which shows how the window will look
  origin: { type: String, default: "" }, // the instance's public address (a Webhook step's addresses)
  switches: { type: Object, default: () => ({}) }, // {uat, production}: whether they are on
  mayListen: { type: Boolean, default: false }, // one who may run it listens for a test call
  listening: { type: Object, default: null }, // {until, problem} while this step listens
  mayPreview: { type: Boolean, default: false }, // an editor of the workflow sees the result of an expression
  edges: { type: Array, default: () => [] }, // the flow's connections
  pins: { type: Object, default: () => ({}) }, // the editor's pinned outputs, by step (plans 30, 53)
  runButton: { type: Object, default: null }, // Run in its head (RunHere): null where nothing runs from here
  starts: { type: Array, default: null }, // the starts to choose from, when the run asked for here may begin with several
});
// Data typed by hand to pin (plan 53): the field's text and what is wrong with it.
const typing = ref(false);
const typedText = ref("");
const typedProblem = ref("");
const emit = defineEmits(["change", "setting", "credential", "rename", "close", "remove", "listen", "stop-listening",
  "run-before", "run-to", "run-all", "stop-run", "start-with", "pin", "pin-last", "unpin", "pin-typed", "go"]);
const stepOfRun = computed(() => props.run?.steps.find((step) => step.node_id === props.node.id) || null);
const ran = computed(() => Boolean(stepOfRun.value));
const locked = computed(() => props.readOnly || props.mode === "run");
// The tab Settings (On error, Retry): not for a start step, nor for a step that only fails (plan 18).
const hasSettings = props.type.group !== "trigger" && props.type.settings_tab !== false;
// The whole input at once (On error does not apply), unless a choice makes it item by item (plan 20, I4).
const wholeBatch = computed(() => Boolean(props.type.batch) && !(props.type.by_item_when
  && props.node.params?.[props.type.by_item_when.param] === props.type.by_item_when.value));
const tab = ref(openingTab(props.problems, hasSettings));
const TABS = hasSettings ? ["parameters", "settings"] : ["parameters"];
// The tabs of the middle as tabs (review of plan 16, M13): arrows move between them, one in the Tab order.
function onTabKey(event) {
  const index = TABS.indexOf(tab.value);
  const step = { ArrowRight: 1, ArrowLeft: -1, Home: -index, End: TABS.length - 1 - index }[event.key];
  if (step === undefined) return;
  event.preventDefault();
  tab.value = TABS[(index + step + TABS.length) % TABS.length];
  nextTick(() => box.value?.querySelector(`[data-step-tab="${tab.value}"]`)?.focus());
}
// Its pin overrides what it gave (the owner, 11. 12. 2026): shown as an output would be, the only one until unpinned.
const pinnedOutputs = computed(() => props.pins[props.node.id] || null);
const pinned = computed(() => Boolean(pinnedOutputs.value));
const ended = computed(() => (pinned.value
  ? { kind: "ok", text: `${t("Pinned")} · ${tn("{count} item", Object.values(pinnedOutputs.value)
    .reduce((sum, items) => sum + items.length, 0))}` }
  : outputLine(stepOfRun.value)));
const outputNames = computed(() => outputWords(props.node, props.type));
const notRun = computed(() => {
  if (props.mode === "run") return t("This step did not run in this run.");
  if (goesOn(props.run) || props.run?.status === "waiting") return runStatus(props.run);
  if (props.run) return t("This step did not run in the last run.");
  return t("Run the workflow to see the data here.");
});
// Another step that the editor's last run failed at: without it nobody knew why this one has nothing (plan 99).
const failedAt = computed(() => {
  const step = props.mode === "edit" ? stepThatFailed(props.run, props.steps) : null;
  return step?.id === props.node.id ? null : step;
});
// Where the parts stand one under another (a phone) the output is below everything: it comes into view once the run ended and its data are there,
// unless the person went on to something else or scrolled away from Run by then (plan 99).
let broughtTo = null; // how far this itself scrolled the window: it is asked again when the data come, a moment after the title
function bringOutputIntoView() {
  const button = box.value?.querySelector("[data-run-here]");
  if (goesOn(props.run) || !button || document.activeElement !== button) return;
  const isOutOfSight = button.getBoundingClientRect().bottom <= box.value.getBoundingClientRect().top;
  const isScrolledAway = isOutOfSight && box.value.scrollTop !== broughtTo;
  const title = box.value.querySelector("#settings-output-title");
  const isBelow = title && title.getBoundingClientRect().top > window.innerHeight * 0.6;
  if (!isBelow || isScrolledAway) return;
  title.scrollIntoView({ block: "start" });
  broughtTo = box.value.scrollTop;
}
watch([() => props.run?.id, () => goesOn(props.run)], () => nextTick(bringOutputIntoView));
const settings = computed(() => props.node.settings || {});
// The engine's default wait is 1 s (walk._attempts); the window says the same (review of plan 12, M9).
const retry = computed(() => ({ max: 0, wait_seconds: 1, ...(settings.value.retry || {}) }));

// Retry: 0 to 5 more attempts, 1 to 60 s between them (design of runs, B2); 0 attempts takes it away.
function setRetry(name, typed) {
  const number = Math.round(Number(typed));
  if (typed === "" || !Number.isFinite(number)) return;
  const [low, high] = { max: [0, 5], wait_seconds: [1, 60] }[name];
  const next = { ...retry.value, [name]: Math.min(high, Math.max(low, number)) };
  emit("setting", { name: "retry", value: next.max ? next : null });
}
const local = ref({}); // problems of the numbers typed, by parameter
const typedCommand = ref(null); // in a field that has not been left yet: {name, text}
function onTyped({ name, holds }, event) {
  if (holds === "shell") typedCommand.value = { name, text: event.target.value };
}
const commandNow = (param) => (typedCommand.value?.name === param.name ? typedCommand.value.text : String(held(param)));
const box = ref(null);
const shell = ref(null);  // the window with its side buttons, which lie outside its box

// A field of the input into a parameter (plan 18, Task 10): Insert puts it where the focus was last in
// a parameter (else into the first one that takes text), as typed there (the field's change saves it); only into one that
// is shown, and into a JSON as JSON takes it.
let lastField = null;
const notice = ref({ text: "" }); // {text, example, isProblem, param}: what is said of Insert, under the field of `param` when it is of one
// The steps' names as they are now: an earlier step renamed since the run is read by its new name (M9).
const stepNames = computed(() => Object.fromEntries(props.steps.map((one) => [one.id, one.name])));
// Only fields of text take an expression: the browser's own field of a number would be emptied (review of plan 18, I4).
const TAKES_TEXT = "input[type=text]:not([readonly]), input:not([type]):not([readonly]), textarea:not([readonly])";
function onFieldFocus(event) {
  if (event.target.matches?.(TAKES_TEXT)) lastField = event.target;
}
const inCode = (field) => field.closest("[data-code-field]") !== null; // the Code step's program (CodeField)
const inJson = (field) => field.dataset.json !== undefined;
const paramNamed = (name) => props.type.params.find((one) => one.name === name);
const paramOf = (field) => field?.closest("[data-param]")?.dataset.param ?? ""; // the name of the one it is of
const holdsOf = (field) => paramNamed(paramOf(field))?.holds; // a language of its own (nodes/base.py)
const isNumber = (field) => paramNamed(paramOf(field))?.kind === "number";
const say = (text, field = null, { isProblem = false, example = "" } = {}) => { notice.value = { text, example, isProblem, param: paramOf(field) }; };
// How the expression can stand in the text of a field, by what is written there before the place
function exampleIn(field, expression) {
  const [start] = chosenIn(field);
  return exampleOf(holdsOf(field), expression, field.value.slice(0, start));
}
// Nothing is put in, and the window shows how it can be.
function refuse(expression, field, text = t("It cannot go here. Do it like this:"), example = exampleIn(field, expression)) {
  say(text, field, { isProblem: true, example });
  return false;
}
// An expression as the field takes it over its letters from `start` to `end`; null where it cannot stand.
function writtenIn(field, expression, start, end) {
  if (inCode(field)) return asCode(expression, props.node.params.mode);
  if (inJson(field)) return asJson(expression, field.value, start);
  return asHeld(holdsOf(field), expression, field.value, start, end);
}
// An expression over what is chosen in a field; whether it could be put there.
function put(expression, field) {
  let [start, end] = chosenIn(field);
  const around = inCode(field) ? null : expressionAround(field.value, start, end);
  if (around && !around.isEmpty) return putWithin(expression, field, around);
  if (around || isNumber(field)) { // over all of {{ }} with nothing in it, and of a number: beside 5 a 3 would make 53
    [start, end] = around ? [around.from, around.to] : [0, field.value.length];
    field.setSelectionRange(start, end);
  }
  const holds = holdsOf(field);
  if (["sql", "mysql"].includes(holds)) return putParameter(holds, expression, field, [start, end]);
  const written = writtenIn(field, expression, start, end);
  if (written === null) return refuse(expression, field);
  putInto(field, written);
  return true;
}
// Within an expression that is there: a part of that one. What it gives is for its author to see to; where the text has a language, the window says how.
function putWithin(expression, field, { from }) {
  const part = withoutBraces(expression);
  putInto(field, inJson(field) ? JSON.stringify(part).slice(1, -1) : part);
  const to = expressionAround(field.value, field.selectionStart)?.to ?? from;
  const lacked = lackedBy(holdsOf(field), field.value.slice(from, to));
  if (lacked === "%s") say(t("Write only %s here and put the value among the parameters below."), field, { isProblem: true });
  else if (lacked) say(t("Add | {filter} at the end of this expression.", { filter: lacked }), field, { isProblem: true });
  return true;
}
// Into a query of SQL: %s there, and the value among the query's parameters
function putParameter(language, expression, field, [start, end]) {
  if (props.node.params.parameters_list) {
    return refuse(expression, field, t("Write %s here and add the value to the expression below, like this:"), `{{ [json.id, ${withoutBraces(expression)}] }}`);
  }
  const made = asParameter(language, expression, field.value, start, end);
  if (!made) return refuse(expression, field);
  field.setSelectionRange(made.start, made.end);
  putInto(field, made.text);
  const rows = held(paramNamed("parameters"));
  const before = Array.from({ length: made.number }, (_none, at) => rows[at] ?? { value: "" }); // a %s that has no row yet is left one
  emit("change", { query: field.value, parameters: [...before, { value: made.value }, ...rows.slice(made.number + made.taken)] });
  const number = made.number + 1;
  say(made.number > rows.length ? t("The value is parameter {number}, under the query. Fill in the empty ones before it.", { number })
    : t("The value is parameter {number}, under the query.", { number }), field);
  return true;
}
// The name of a field into a setting that asks for one: with its value the step looked for a field called so, or made one (plan 95).
function putName(name, field) {
  const names = field.closest("[data-takes-names]");
  if (names !== field) { // where they are offered the field takes it itself
    names.dispatchEvent(new CustomEvent("put-name", { detail: name }));
    return;
  }
  field.select();
  putInto(field, name);
  field.dispatchEvent(new Event("change", { bubbles: true }));
  field.focus();
}
function insertExpression(text, name = null) {
  const seen = (field) => field.offsetParent !== null;
  const all = [...(box.value?.querySelectorAll(TAKES_TEXT.split(", ").map((one) => `[data-param] ${one}`).join(", ")) || [])].filter(seen);
  const clicked = lastField && box.value?.contains(lastField) && seen(lastField) ? lastField : null;
  // a text before a number: the code of an answer stands before the answer
  const field = clicked ?? all.find((one) => !isNumber(one)) ?? all[0];
  say(field ? "" : t("Click into a field that takes text first."));
  if (!field) return;
  if (name !== null && field.closest("[data-takes-names]")) {
    putName(name, field);
    return;
  }
  backToCaret(field);
  if (put(text, field)) field.dispatchEvent(new Event("change", { bubbles: true }));
  field.focus();
}
// A file of the input into the setting that takes one, by its key (the owner, 27. 12.); a step without such a setting gets the
// file's name where the focus was last.
async function insertFile(key) {
  const param = props.type.params.find((one) => one.from_input === "file" && shown(one, props.type.params, props.node.params));
  if (!param) {
    insertExpression(fileExpression(key));
    return;
  }
  commit(param, param.several ? addName(props.node.params[param.name], key) : key);
  await nextTick();
  box.value?.querySelector(`#param-${param.name}`)?.focus();
}
// A field dropped: the browser has put its expression there and chosen it. It is taken away again and put in as Insert does it: within an expression as a part
// of that one, and into a number, a JSON, a program or another language as each of them takes it.
function onDropped(event) {
  const { target: field, inputType } = event;
  if (inputType !== "insertFromDrop") return;
  const dropped = field.value.slice(field.selectionStart, field.selectionEnd);
  // nothing else that has {{ in it is a field of the panel
  const isField = inJson(field) ? dropped.includes("{{") : dropped.startsWith("{{ ") && dropped.endsWith(" }}");
  if (!isField) return;
  say("");
  putInto(field, "");
  put(dropped, field);
}
// And one dropped on a setting that asks for a name: that one, not its expression
function onDrop(event) {
  const field = event.target.closest?.("[data-takes-names]");
  const name = event.dataTransfer?.getData(FIELD_TYPE);
  if (!name || !field?.matches(TAKES_TEXT)) return;
  event.preventDefault();
  putName(name, field);
}

// The preview of expressions (plan 18, Task 9): what a parameter with {{ }} gives for the first item
// of the step's input in the run shown (the editor's last run, or the tab Runs' run), in the editor for the workflow as
// it is now.
const previews = ref({}); // name -> {text} | {error} | {note} | {count} | {rows, together} (preview.js)
const now = computed(() => (props.mode === "edit" ? nowOf(props.node, props.type.inputs || [], props.edges, props.steps) : null));
const wanted = computed(() => (props.mayPreview ? questions(props.type, props.node.params) : []));
// `asked`: {value}, or {values, conditions, item…} (web/api/workflows.py PreviewBody)
const preview = (asked) => api.preview(props.workflow, { ...asked, run: props.run?.id ?? null, node: props.node.id, now: now.value });
const previewing = oneAtATime(async ({ isStale }) => {
  // a run begins, and the one shown may be deleted for it: asked again once the new one is here
  if (props.runButton?.isHeld && !props.runButton.goesOn) return true;
  const next = {};
  let areHere = true;
  for (const { name, body: asked, read, quiet } of wanted.value) {
    const say = (note) => { if (!quiet) next[name] = { note }; };
    if (!props.run && !Object.keys(props.pins).length) {
      say(t("Run the workflow to see the result."));
      continue;
    }
    const { status, body } = await preview(asked);
    if (isStale()) return true;
    if (status !== 200) say(whyRefused(status, body));
    else if (!body.ran) say(notRun.value);
    else Object.assign(next, read(body));
    areHere &&= status === 200;
  }
  previews.value = next;
  return areHere;
});
// How the fields of an earlier step go into a parameter (EarlierData): tried on the run that is shown.
const readerOf = (name) => readerFor(name, async (value) => (props.mayPreview ? preview({ value }) : null));
// When one of these changes the previews are asked for again: also when the run ends, for while the step has no data they say that it goes on (notRun).
const previewedFrom = [() => JSON.stringify(wanted.value), () => JSON.stringify(now.value), () => JSON.stringify(props.pins),
  () => props.run?.id, () => props.run?.steps.length, () => goesOn(props.run), () => props.runButton?.isHeld];
watch(previewedFrom, () => previewing.ask(300), { immediate: true });

// The value of a row put together by clicking (plan 91), in a window over this one; what it gives goes into the row, or a new one.
const { building, stepsBefore, itemsOf, variables } = useBuilding(props, { names: stepNames, readerOf,
  focusOn: ({ param, index, landed = index }) => box.value?.querySelectorAll(`[data-param="${param.name}"] [data-build-row]`)[landed]?.focus() });
const isBuilt = (param) => (param.built || param.kind === "conditions" || (param.kind === "pairs" && !param.plain_values))
  && !locked.value && props.mayPreview;
// What the window opens with: a row of a name and a value, a condition, or a value alone (Switch's)
const opened = computed(() => {
  const { param, index, group } = building.value;
  if (param.kind === "text") return { value: String(held(param)) };
  const rows = held(param);
  const row = rows[index];
  if (param.kind === "pairs") return { name: row?.name ?? "", value: String(row?.value ?? "") };
  const { left, ...condition } = conditionIn(row);
  const groups = removeRow(rows, index).length ? groupsOf(rows).length : 0; // the only condition has none to choose
  return { value: String(left), condition, operators: param.choices, group, groups };
});
function useBuilt(made) {
  const { param, index } = building.value;
  const rows = held(param);
  const row = { ...rows[index], ...made };
  if (param.kind === "text") commit(param, made.value);
  else if (param.kind === "conditions") {
    const landed = placeOf(rows, index, row);
    Object.assign(building.value, { landed, isMoved: index < rows.length && landed !== index });
    commit(param, placed(rows, index, row));
  } else commit(param, [...rows.slice(0, index), row, ...rows.slice(index + 1)]);
  building.value = null;
}

// The addresses of a Webhook step (plan 18, Task 2): test, UAT and production, and Copy.
const ADDRESS_LABELS = { test: "Test", uat: "UAT", production: "Production" };
const hookAddresses = computed(() => (isCalled(props.type.type) ? addressesOf(props.origin, props.node, props.switches) : []));
const copied = ref(""); // the address copied last: another path, and it is no longer said
async function copy(row, event) {
  await copyText(row.url, event.target.closest(".settings-address")?.querySelector("input"));
  copied.value = row.url;
}
const listenUntil = computed(() => (props.listening?.until
  ? new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" })
    .format(new Date(props.listening.until)) : ""));

// Action on failure of a start step (not On error itself; plan 17, Task 8).
const startStep = computed(() => props.type.group === "trigger" && props.type.type !== "errorTrigger");
const choice = computed(() => choiceOf(settings.value));
const ownSteps = computed(() => stepChoices(props.steps));
const listed = ref(null); // the workflows the reader may choose, once loaded
const callable = ref(null); // the workflows Run a workflow may run (plan 20), once loaded
const usable = ref({}); // slot -> the credentials the person may use there (plan 21), once loaded
const saved = ref(null); // what the API says of this step's saved choice: {workflow, name, problem}
const unlisted = ref(false); // one of the lists did not come: said, never shown as an empty one
const workflowChoices = computed(() => workflowOptions(listed.value || [], choice.value.workflow,
  t("A workflow you cannot see"), saved.value));
const missingStep = computed(() => choice.value.run === "step" && !ownSteps.value.some((step) => step.id === choice.value.node));
const failureText = computed(() => {
  if (choice.value.run === "step") {
    const step = ownSteps.value.find((one) => one.id === choice.value.node);
    return `${t("Run a step On error of this workflow")}: ${step ? step.name : "—"}`;
  }
  if (choice.value.run === "workflow") {
    const chosen = workflowOptions(listed.value || [], choice.value.workflow, "", saved.value)
      .find((one) => one.id === choice.value.workflow);
    return chosen?.name ? `${t("Run another workflow")}: ${chosen.name}` : t("Run another workflow");
  }
  return t("None");
});
function choose(next) {
  emit("setting", { name: "on_failure", value: actionOf(next, settings.value.on_failure) });
}
function failureProblems() {
  const why = savedProblem(choice.value, saved.value);
  return [...new Set([...(missingStep.value ? [t("The chosen step On error is not in the workflow.")] : []),
    ...(why ? [why] : []), ...problemsOf("on_failure")])];
}

// A field's problems with a place in its code (plan 81: CodeField lists those itself), and the others.
function placedProblems(name) {
  return props.problems.filter((problem) => problem.field === name && problem.line);
}
function unplacedProblems(name) {
  const placed = new Set(placedProblems(name).map((problem) => problem.message));
  return problemsOf(name).filter((message) => !placed.has(message));
}
// The last run's error of this step on a line of its code (plan 81), as long as the code is the one that ran: lines put
// in above it moved the mark to another one.
function runErrorOf(name) {
  const error = props.run?.steps?.find((step) => step.node_id === props.node.id && step.error)?.error;
  const code = props.run?.definition?.nodes.find((node) => node.id === props.node.id)?.params?.[name];
  return error?.line ? { line: error.line, message: error.message, code } : null;
}

// The text typed into a field that is no value yet (unkept.js); the window of a run shows the run's step, not that.
const typedIn = (name) => (locked.value ? null : unkept(props.node, name));

function problemsOf(name) {
  const typed = [local.value[name], typedIn(name)?.problem].filter(Boolean).map((problem) => t(problem));
  // of the number kept, not of what is typed over it
  const param = paramNamed(name) ?? {};
  const refusal = typed.length ? "" : outOfRange(param, props.node.params?.[name], unitOf(param, props.type.params, props.node.params));
  const found = props.problems.filter((problem) => problem.field === name).map((problem) => problem.message);
  return [...new Set([...typed, refusal, ...found])].filter(Boolean);
}
// The problems with no place in the window now (of no field, of one that is not shown, as a credential of a choice since
// unticked, or of a tab the step has not): at the top, by their label - the window a refused save opened said nothing
// (audit of 24. 12. 2026). `slot`: a credential to take away.
const SETTING_LABELS = { on_error: "On error", retry: "Retries", on_failure: "Action on failure" };
const placedSettings = computed(() => ["name", ...(hasSettings ? ["retry"] : []),
  ...(hasSettings && !wholeBatch.value ? ["on_error"] : []), ...(startStep.value ? ["on_failure"] : [])]);
const topProblems = computed(() => {
  const slots = (props.type.credentials || []).map((one) => one.name);
  const fields = new Map([...props.type.params, ...(props.type.credentials || [])].map((one) => [one.name, one]));
  return props.problems.filter(({ field }) => !(placedSettings.value.includes(field)
    || (fields.has(field) && shown(fields.get(field), props.type.params, props.node.params)))).map(({ field, message }) => {
    const label = fields.get(field)?.label ?? (SETTING_LABELS[field] && t(SETTING_LABELS[field])) ?? "";
    return { text: label ? `${label}: ${message}` : message, slot: slots.includes(field) && !locked.value ? field : null };
  });
});
// What the step holds of a parameter, as its field shows it.
function held(param) {
  const value = toField(param, props.node.params[param.name]);
  return param.kind === "conditions" ? tidied(value) : value; // an API client may have numbered the groups with a gap
}
// Its hint and problems tied to a field for a screen reader; and the attributes of a field of its own.
function saidOf(param) {
  const wrong = problemsOf(param.name).length > 0;
  return { "aria-invalid": wrong ? "true" : null,
    "aria-describedby": [param.hint && `hint-${param.name}`, wrong && `problem-${param.name}`].filter(Boolean).join(" ") || null };
}
const attrsOf = (param) => ({ id: `param-${param.name}`, required: Boolean(param.required), "data-takes-names": param.names_fields ? "" : null, ...saidOf(param) });

// `bad`: the browser could not read what was typed (a number field reports "" then; review M4).
function commit(param, typed, bad = false) {
  typedCommand.value = null;
  const result = bad ? { problem: NOT_A_NUMBER } : fromField(param, typed, props.node.params[param.name]);
  if (result.problem && (param.kind === "json" || param.expression)) { // the browser's own field of a number does not tell what is typed in it
    keepText(props.node, param.name, typed, result.problem);
    return;
  }
  dropText(props.node, param.name);
  local.value = { ...local.value, [param.name]: result.problem || "" };
  if (!result.problem) emit("change", { [param.name]: result.value });
}

// The items the Input panel shows (plan 65): a field of the input offers the names of their fields.
const inputItems = ref([]);
// The names in the input by what a field takes of it (inputFields.js), worked out once for all fields.
const inputNames = Object.fromEntries(["field", "list", "file"].map((kind) => [kind, computed(() => fieldNames(inputItems.value, kind))]));
// Each param that offers values (plan 64), with the names of the input for a field of the input (plan 65) and the
// choices loaded from the service (plan 67): by name, the param as the offered field takes it - also while there is
// nothing to offer yet: a field that changed into another one as the names came lost its focus and what was typed.
const offered = computed(() => Object.fromEntries(props.type.params
  .filter((param) => param.from_input || param.suggestions?.length || param.load).map((param) => {
    const names = (param.from_input ? inputNames[param.from_input].value : []).map((name) => ({ value: name, label: name }));
    return [param.name, { ...param, suggestions: [...(param.suggestions || []), ...names, ...(loadedFor(param)?.choices || [])] }];
  })));

// A rows param's columns that name a field of the input (plan 66 with plan 65): their names, by column.
function columnNames(param) {
  return Object.fromEntries((param.columns || []).filter((column) => column.from_input)
    .map((column) => [column.name, inputNames[column.from_input].value]));
}

// Choices loaded from the service (plan 67): by key (the field, the credential, what it needs), while the window
// is open; a failure by field, said under it.
const loaded = ref({});
const loading = ref({});
const loadProblems = ref({});
function loadedFor(param) {
  return param.load ? loaded.value[loadKey(param, props.node, props.type)] || null : null;
}
function loadMissing(param) {
  const missing = missingFor(param, props.node, props.type);
  if (!missing) return "";
  return missing.what === "credential" ? t("Choose the step's credential first.")
    : t("Choose {field} first.", { field: missing.field });
}
async function loadChoices(param, button) {
  const key = loadKey(param, props.node, props.type);
  loading.value = { ...loading.value, [param.name]: true };
  loadProblems.value = { ...loadProblems.value, [key]: "" };
  try {
    const found = await api.lookup(props.workflow, props.type.type, param.name,
      props.node.credentials[slotOf(props.type)], neededValues(param, props.node));
    loaded.value = { ...loaded.value, [key]: found };
    if (!found.choices.length) loadProblems.value = { ...loadProblems.value, [key]: t("The service gave no choice.") };
    await nextTick();
    // its list opens on the field, unless somebody writes elsewhere by now: the rest of a sentence went into it
    if ([button, document.body, null].includes(document.activeElement)) box.value?.querySelector(`#param-${param.name}`)?.focus();
  } catch (refused) {
    loadProblems.value = { ...loadProblems.value, [key]: whyRefused(refused.status, refused.body) };
  } finally {
    loading.value = { ...loading.value, [param.name]: false };
  }
}

// Now written in a date pattern, in the step's time zone (its param "zone"; plan 64).
function sampleOf(param) {
  const zone = props.type.params.find((one) => one.name === "zone");
  return patternSample(held(param), new Date(), zone ? held(zone) : "UTC");
}

function removeAt(param, index) {
  commit(param, (param.kind === "conditions" ? without : removeRow)(held(param), index));
  focusBeside(box.value.querySelector(`[data-param="${param.name}"]`), index);
}

// Back or forward in the flow (the owner, 7. 12.), to the steps right before and after this one: one step there opens at
// once; of several, a list to choose from.
const beside = computed(() => neighbours({ nodes: props.steps, edges: props.edges }, props.node.id));
const choosing = ref(null);  // "before" | "after" while its list is open
async function goTo(id, side) {
  await leaveField();
  choosing.value = null;
  emit("go", id, side);
}
// The words of a side's button: the step it goes to when there is one.
function sideLabel(side) {
  return side === "before" ? t("Previous step") : t("Next step");
}
function sideTitle(side) {
  const found = beside.value[side];
  if (found.length !== 1) return sideLabel(side);
  const name = found[0].name;
  return side === "before" ? t("Previous step: {name}", { name }) : t("Next step: {name}", { name });
}
function stepTo(side) {
  const found = beside.value[side];
  if (found.length === 1) goTo(found[0].id, side);
  else if (found.length > 1) choosing.value = choosing.value === side ? null : side;
}
// Alt with an arrow goes back or forward from the keyboard.
function onArrows(event) {
  const side = stepKey(event);
  if (!side) return;
  event.preventDefault();
  stepTo(side);
}

// A change waiting in a field is made (the field left) before the window closes or shows another step.
async function leaveField() {
  if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
  await nextTick();
}

async function close() {
  await leaveField();
  emit("close");
}

// Escape closes the window wherever the focus is (on the page behind it too); the window's own key
// handler stops it first when the focus is in the window.
function onEscape(event) {
  if (creating.value || building.value) return; // another window is over it: its Escape is that one's (plans 25, 91)
  if (event.key === "Escape" && !event.defaultPrevented) close();
}
// The lists of the window: the credentials the person may use in each slot (read again after one is made: another slot
// of its kind offers it), the workflows they may run. One that did not come is asked for again by the person.
const unread = () => { unlisted.value = true; };
function loadUsable() {
  return Promise.all((props.type.credentials || []).map((slot) => api.usableCredentials(props.workflow, slot.types)
    .then((found) => { usable.value = { ...usable.value, [slot.name]: found.choices }; }, unread)));
}
function loadLists() {
  unlisted.value = false;
  if (!props.workflow) return;
  loadUsable();
  if (props.type.params.some((param) => param.kind === "workflow")) {
    api.callableWorkflows(props.workflow).then((found) => { callable.value = found.choices; }, unread);
  }
  if (startStep.value) {
    api.failureWorkflows(props.workflow).then((found) => {
      listed.value = found.choices;
      saved.value = found.chosen[props.node.id] || null;
    }, unread);
  }
}
// A new credential (plan 25): a window over the editor; made, the slot chooses it, the focus back on its list.
const creating = ref(null);
async function backToSlot(name) {
  creating.value = null;
  await nextTick();
  box.value?.querySelector(`#credential-${name}`)?.focus();
}
async function madeCredential(id) {
  const slot = creating.value.name;
  await loadUsable();
  emit("credential", { slot, value: id });
  await backToSlot(slot);
}
let uncover = () => {};
onMounted(() => {
  uncover = coverInert(shell.value);
  loadLists();
  // the first control with a mouse; on a touch screen the window itself (no keyboard, no zoom)
  // at the end of the line, the other side's button: back is the way on
  const arrived = props.arrivedBy && (shell.value?.querySelector(`[data-step-nav="${props.arrivedBy}"]`)
    || shell.value?.querySelector("[data-step-nav]"));
  if (arrived) arrived.focus();
  else if (touchFirst()) box.value?.focus();
  else box.value?.querySelector("input, select, textarea, button")?.focus();
  window.addEventListener("keydown", onEscape);
});
onBeforeUnmount(() => {
  uncover();
  window.removeEventListener("keydown", onEscape);
  previewing.stop();
});
</script>

<template>
  <div ref="shell" class="settings-backdrop" role="dialog" aria-labelledby="settings-title" @click.self="close" @keydown="onArrows">
    <div ref="box" class="settings-window" tabindex="-1" :data-settings-step="node.id" @keydown.esc.stop="close">
      <div class="settings-head">
        <span class="step-tile" :class="`tile-${type.group}`" aria-hidden="true"><Icon :path="iconOfType(type)" /></span>
        <div class="settings-name">
          <h2 id="settings-title" :class="mode === 'run' ? 'settings-run-name' : 'sr-only'">{{ node.name }}</h2>
          <template v-if="mode !== 'run'">
            <label class="sr-only" for="settings-name">{{ t("Name of the step") }}</label>
            <input id="settings-name" v-stored="node.name" class="settings-name-field" :readonly="readOnly" maxlength="60"
                   autocomplete="off" :aria-invalid="problemsOf('name').length ? 'true' : null"
                   :aria-describedby="problemsOf('name').length ? 'step-name-problem' : null" @change="emit('rename', $event.target.value)">
          </template>
          <span class="settings-kind">{{ type.label }}</span>
        </div>
        <RunHere v-if="runButton" :run-button="runButton" :starts="starts" :step-is-off="settings.disabled === true" @run-to="emit('run-to')"
                 @run-all="emit('run-all')" @stop-run="emit('stop-run')" @start-with="(id) => emit('start-with', id)" />
        <!-- a package's ends come and go with their package -->
        <button v-if="!locked && !PACKAGE_ENDS.includes(type.type)" type="button" class="btn small danger" data-remove-step
                @click="emit('remove')">{{ t("Delete the step") }}</button>
        <button type="button" class="btn icon ghost" :aria-label="t('Close')" @click="close">×</button>
      </div>
      <div v-if="problemsOf('name').length" id="step-name-problem"><p v-for="message in problemsOf('name')" :key="message"
           class="settings-problem" role="alert">{{ message }}</p></div>
      <p v-for="one in topProblems" :key="one.text" class="settings-problem" role="alert" data-top-problem>{{ one.text }}
        <button v-if="one.slot" type="button" class="btn small" :data-take-away="one.slot"
                @click="emit('credential', { slot: one.slot, value: null })">{{ t("Take the credential away") }}</button></p>
      <Unlisted v-if="unlisted" @again="loadLists" />
      <p v-if="notice.text && !notice.param" class="settings-note" role="status" data-settings-notice>{{ notice.text }}</p>
      <div class="settings-panes">
        <section class="settings-pane settings-data" aria-labelledby="settings-input-title">
          <h3 id="settings-input-title">{{ t("Input") }}</h3>
          <StepData v-if="ran" :key="`in-${run.id}-${run.status}-${run.steps.length}`" :run="run.id" :node="node.id"
                    :steps="run.steps" :files="files" part="input" :insertable="!locked" :names="stepNames" :reader-of="readerOf"
                    @insert="insertExpression" @insert-file="insertFile" @items="(items) => (inputItems = items)" @shown="bringOutputIntoView" />
          <!-- not run yet: what the steps before it gave in the last run (plan 26) -->
          <InputBefore v-else-if="mode === 'edit' && type.group !== 'trigger' && workflow" :run="run" :node="node.id"
                       :edges="edges" :inputs="type.inputs?.length ? type.inputs : ['main']" :input-labels="type.input_labels || {}"
                       :files="files" :insertable="!locked" :may-run="mayListen" :names="stepNames" :pins="pins"
                       :steps="steps" :reader-of="readerOf"
                       @insert="insertExpression" @insert-file="insertFile"
                       @run-before="emit('run-before')" @items="(items) => (inputItems = items)" />
          <p v-else class="settings-note">{{ notRun }}</p>
        </section>
        <section class="settings-pane settings-form" aria-labelledby="settings-form-title">
          <h3 id="settings-form-title" class="sr-only">{{ t("Settings#of a step") }}</h3>
          <div class="settings-tabs" role="tablist" :aria-label="t('Settings#of a step')" @keydown="onTabKey">
            <button type="button" role="tab" id="step-tab-parameters" data-step-tab="parameters" aria-controls="step-panel-parameters"
                    :aria-selected="tab === 'parameters'" :tabindex="tab === 'parameters' ? 0 : -1"
                    @click="tab = 'parameters'">{{ t("Parameters") }}</button>
            <button v-if="hasSettings" type="button" role="tab" id="step-tab-settings" data-step-tab="settings"
                    aria-controls="step-panel-settings" :aria-selected="tab === 'settings'" :tabindex="tab === 'settings' ? 0 : -1"
                    @click="tab = 'settings'">{{ t("Settings#of a step") }}</button>
          </div>
          <div v-show="tab === 'parameters'" id="step-panel-parameters" role="tabpanel" aria-labelledby="step-tab-parameters"
               @focusin="onFieldFocus" @input="onDropped" @drop="onDrop"
               data-step-panel="parameters">
          <p v-if="!type.params.length" class="settings-note">{{ t("This step has nothing to set.") }}</p>
          <div v-for="param in type.params" v-show="shown(param, type.params, node.params)" :key="param.name"
               class="field settings-field" :data-param="param.name">
            <!-- a step's menu that fills several fields at once, one Undo, at the first of them (plan 64); buttons, not a
                 select, whose arrows would fill in as they move (review of plans 64-67) -->
            <div v-if="fillInsAt(type, param.name).length && !locked" class="settings-fill-in" role="group"
                 :aria-labelledby="`fill-in-${param.name}`">
              <span :id="`fill-in-${param.name}`">{{ t("Fill in for") }}</span>
              <button v-for="fill in fillInsAt(type, param.name)" :key="fill.label" type="button" class="btn small"
                      :data-fill-in="fill.label" @click="emit('change', fill.values)">{{ fill.label }}</button>
            </div>
            <template v-if="param.kind === 'switch'">
              <label class="check-line"><input type="checkbox" v-bind="saidOf(param)" :checked="held(param)"
                     :disabled="locked" @change="commit(param, $event.target.checked)"> <span>{{ param.label }}</span></label>
            </template>
            <!-- a long list, or one by groups: chips and a panel to search and tick (plan 73) -->
            <div v-else-if="usesPicker(param)" class="settings-picker" role="group" :data-choices="param.name"
                 :aria-labelledby="`label-${param.name}`" v-bind="saidOf(param)">
              <span :id="`label-${param.name}`" class="field-label">{{ param.label }}<span v-if="param.required"
                    aria-hidden="true"> *</span></span>
              <ChoicesPicker :param="param" :value="held(param)" :locked="locked"
                             @change="commit(param, $event)" />
            </div>
            <fieldset v-else-if="param.kind === 'choices'" class="settings-choices" :data-choices="param.name"
                      v-bind="saidOf(param)">
              <legend class="field-label">{{ param.label }}<span v-if="param.required" aria-hidden="true"> *</span></legend>
              <label v-for="choice in param.choices" :key="choice.value" class="check-line">
                <input type="checkbox" :value="choice.value" :disabled="locked"
                       :checked="held(param).includes(choice.value)"
                       @change="commit(param, ticked(held(param), [choice.value], $event.target.checked))">
                <span>{{ choice.label }}</span></label>
            </fieldset>
            <FormFields v-else-if="param.kind === 'form_fields'" :label="param.label" :fields="held(param)"
                        :locked="locked" @change="commit(param, $event)" />
            <DataFields v-else-if="param.kind === 'data_fields'" :label="param.label" :fields="held(param)"
                        :locked="locked" @change="commit(param, $event)" />
            <PeoplePicker v-else-if="param.kind === 'people'" :param="param" :value="node.params[param.name]"
                          :workflow="workflow" :locked="locked" :invalid="problemsOf(param.name).length > 0"
                          @change="commit(param, $event)" />
            <VariablesPicker v-else-if="param.kind === 'variables' || param.kind === 'variable'" :param="param"
                             :value="node.params[param.name]" :workflow="workflow" :locked="locked"
                             :invalid="problemsOf(param.name).length > 0"
                             @change="commit(param, $event)" />
            <!-- rows of the step's own columns (plan 66: Sort, Summarize, Switch, the SQL steps) -->
            <template v-else-if="param.kind === 'rows'">
              <span class="field-label">{{ param.label }}<span v-if="param.required" aria-hidden="true"> *</span></span>
              <RowsField :param="param" :rows="held(param)" :locked="locked" :names="columnNames(param)" :said="previews[param.name]?.rows"
                         :waiting="isOlder(previews[param.name], switchIn(type, node.params))" @change="commit(param, $event)" />
            </template>
            <NamedRows v-else-if="param.kind === 'pairs'" :param="param" :rows="held(param)" :locked="locked" :built="isBuilt(param)" :offered="offered[param.name]"
                       :said="previews[param.name]?.rows" @change="commit(param, $event)" @remove="(index) => removeAt(param, index)"
                       @build="(index) => { building = { param, index }; }" />
            <ConditionRows v-else-if="param.kind === 'conditions'" :param="param" :rows="held(param)" :locked="locked" :built="isBuilt(param)"
                           :combine="combineOf(type.params, param.name, node.params)" :said="previews[param.name]"
                           @change="commit(param, $event)" @remove="(index) => removeAt(param, index)"
                           @build="(index, group) => { building = { param, index, group }; }" />
            <template v-else>
              <label :for="`param-${param.name}`">{{ param.label }}<span v-if="param.required" aria-hidden="true"> *</span></label>
              <select v-if="param.kind === 'choice'" v-bind="attrsOf(param)" :value="held(param)"
                      :disabled="locked" @change="commit(param, $event.target.value)">
                <option v-for="choice in param.choices" :key="choice.value" :value="choice.value">{{ choice.label }}</option>
              </select>
              <span v-else-if="param.kind === 'workflow'" class="settings-workflow">
                <select v-bind="attrsOf(param)" :disabled="locked" data-workflow-choice
                        @change="commit(param, $event.target.value)">
                  <option value="" :selected="!node.params[param.name]">{{ t("Choose a workflow") }}</option>
                  <!-- none of the list, or the list is not here yet -->
                  <option v-if="node.params[param.name] && !callable?.some((one) => one.id === node.params[param.name])"
                          :value="String(node.params[param.name])" selected>
                    {{ callable ? t("A workflow not offered here (id {id})", { id: node.params[param.name] })
                      : t("Workflow (id {id})", { id: node.params[param.name] }) }}</option>
                  <option v-for="one in callable || []" :key="one.id" :value="String(one.id)"
                          :selected="one.id === node.params[param.name]">{{ one.name }}</option>
                </select>
                <a v-if="node.params[param.name]" class="btn small" :href="`/workflows/${node.params[param.name]}/editor`"
                   target="_blank" rel="noopener" data-workflow-open>{{ t("Open it") }}</a>
              </span>
              <textarea v-else-if="param.kind === 'json'" v-stored="typedIn(param.name)?.text ?? held(param)"
                        v-bind="attrsOf(param)" rows="6" spellcheck="false" class="code" data-json :readonly="locked"
                        @change="commit(param, $event.target.value)"></textarea>
              <!-- a Schedule's cron, built by clicking (plan 63) -->
              <CronField v-else-if="param.kind === 'text' && param.cron" v-bind="attrsOf(param)"
                         :value="held(param)" :locked="locked"
                         @update="commit(param, $event)" />
              <!-- the Code step's JavaScript: line numbers, what is wrong underlined and listed (plan 81) -->
              <CodeField v-else-if="param.code === 'javascript'" v-bind="attrsOf(param)"
                         :rows="param.lines" :value="String(held(param))"
                         :locked="locked" :mode="String(node.params.mode || 'all')"
                         :problems="placedProblems(param.name)" :run-error="runErrorOf(param.name)"
                         @change="commit(param, $event)" />
              <!-- {{ }} marked in colour (plan 43), also in a command, a query and a page -->
              <ExprField v-else-if="param.kind === 'text' && param.lines" v-bind="attrsOf(param)" :rows="param.lines"
                         :class="{ code: param.code }" :spellcheck="param.code ? 'false' : null"
                         :value="held(param)" :readonly="locked"
                         @input="onTyped(param, $event)" @blur="typedCommand = null" @change="commit(param, $event.target.value)" />
              <!-- a time picked with the browser's own picker, kept as HH:MM (plan 64: Schedule's At) -->
              <input v-else-if="param.widget === 'time'" v-stored="held(param)" v-bind="attrsOf(param)"
                     type="time" step="60" :readonly="locked" @change="commit(param, $event.target.value)">
              <!-- an address before the value (Akamai's API host before a call's path; plan 71) and values offered in a
                   list under the field (plan 64); only for a field that has them, the others as before -->
              <span v-else-if="(param.kind === 'text' || param.kind === 'number')
                      && (param.address_of || offered[param.name])" class="settings-addressed">
                <span v-if="addressOf(param, node, usable)" class="settings-address-before" data-address-before>{{
                  addressOf(param, node, usable) }}</span>
                <OfferedField v-if="offered[param.name]" v-bind="attrsOf(param)" :param="offered[param.name]"
                              :several="Boolean(param.several)"
                              :value="typedIn(param.name)?.text ?? held(param)" :locked="locked"
                              :numeric="param.kind === 'number' && !param.signed" autocomplete="off"
                              @change="commit(param, $event)" />
                <ExprField v-else v-bind="attrsOf(param)" :value="held(param)"
                           :readonly="locked" autocomplete="off" @change="commit(param, $event.target.value)" />
              </span>
              <span v-else-if="isBuilt(param)" class="settings-built">
                <ExprField v-bind="attrsOf(param)" :value="held(param)" autocomplete="off" @change="commit(param, $event.target.value)" />
                <button type="button" class="btn icon ghost" data-build-value :title="t('Build by clicking')" aria-haspopup="dialog"
                        :aria-label="t('Build by clicking')" @click="building = { param }"><Icon :path="BUILD" /></button>
              </span>
              <ExprField v-else-if="param.kind === 'text' || param.expression" v-bind="attrsOf(param)"
                         :numeric="param.kind === 'number' && !param.signed" :value="typedIn(param.name)?.text ?? held(param)" :readonly="locked" autocomplete="off"
                         @change="commit(param, $event.target.value)" />
              <input v-else v-stored="held(param)" v-bind="attrsOf(param)"
                     :type="param.kind === 'number' ? 'number' : 'text'" :readonly="locked" autocomplete="off"
                     @change="commit(param, $event.target.value, Boolean($event.target.validity?.badInput))">
            </template>
            <p v-if="param.hint" :id="`hint-${param.name}`" class="hint">{{ param.hint }}</p>
            <p v-if="notice.text && notice.param === param.name" :class="notice.isProblem ? 'settings-problem' : 'settings-note'"
               :role="notice.isProblem ? 'alert' : 'status'" data-settings-notice>{{ notice.text }}
              <code v-if="notice.example" class="settings-example">{{ notice.example }}</code></p>
            <p v-if="param.joins && groupsOf(node.params[param.joins] || []).length > 1" class="hint" data-groups-said>{{ held(param) === "any"
              ? t("Within a group one condition that is met is enough; every group has to be met.")
              : t("Within a group all conditions have to be met; one group that is met is enough.") }}</p>
            <!-- its choices loaded from the service with the step's credential (plan 67) -->
            <div v-if="param.load && !locked" class="settings-load" :data-load="param.name">
              <button type="button" class="btn small" :disabled="Boolean(loadMissing(param)) || loading[param.name]"
                      :aria-describedby="loadMissing(param) ? `load-why-${param.name}` : null"
                      @click="loadChoices(param, $event.currentTarget)">{{ loading[param.name] ? t("Loading…") : t("Load from the service") }}</button>
              <span v-if="loadMissing(param)" :id="`load-why-${param.name}`" class="hint">{{ loadMissing(param) }}</span>
              <span v-else-if="loadedFor(param)" class="hint" data-loaded>{{ loadedFor(param).more
                ? t("Loaded: {count}, and there are more. Type the one that is not among them.", { count: loadedFor(param).choices.length })
                : t("Loaded: {count}", { count: loadedFor(param).choices.length }) }}</span>
            </div>
            <p v-if="loadProblems[loadKey(param, node, type)]" class="settings-problem" role="alert" data-load-problem>{{
              loadProblems[loadKey(param, node, type)] }}</p>
            <!-- a date pattern written now, as a run would write it (plan 64) -->
            <p v-if="param.sample === 'date_pattern' && sampleOf(param)" class="hint" data-pattern-sample>{{
              t("Now: {sample}", { sample: sampleOf(param) }) }}</p>
            <p v-if="previews[param.name] && !previews[param.name].rows && !typedIn(param.name)" class="settings-preview" :data-preview="param.name"
               :class="{ 'is-waiting': previews[param.name].of && isOlder(previews[param.name], switchIn(type, node.params)) }">
              <template v-if="previews[param.name].text !== undefined">{{ t("Result: {value}", { value: previews[param.name].text }) }}</template>
              <span v-else-if="previews[param.name].error" class="settings-problem">{{ previews[param.name].error }}</span>
              <HowMany v-else-if="previews[param.name].count" :count="previews[param.name].count" />
              <template v-else>{{ previews[param.name].note }}</template>
            </p>
            <div v-if="problemsOf(param.name).length" :id="`problem-${param.name}`">
              <p v-for="message in (param.code === 'javascript' ? unplacedProblems(param.name) : problemsOf(param.name))" :key="message"
                 class="settings-problem" role="alert">{{ message }}</p></div>
            <WaitForAll v-if="param.holds === 'shell'" :command="commandNow(param)" :locked="locked" @change="commit(param, $event)" />
          </div>
          <!-- A step's credentials (plan 21): what the person may use there; the values never come here. -->
          <div v-for="slot in type.credentials || []" v-show="shown(slot, type.params, node.params)"
               :key="`credential-${slot.name}`" class="field settings-field" :data-credential-slot="slot.name">
            <label :for="`credential-${slot.name}`">{{ slot.label }}</label>
            <span class="settings-workflow">
              <select :id="`credential-${slot.name}`" :disabled="locked" data-credential-choice
                      :aria-invalid="problemsOf(slot.name).length ? 'true' : null"
                      :aria-describedby="problemsOf(slot.name).length ? `credential-${slot.name}-problem` : null"
                      @change="emit('credential', { slot: slot.name, value: $event.target.value ? Number($event.target.value) : null })">
                <option value="" :selected="!(node.credentials || {})[slot.name]">{{ t("None#a credential") }}</option>
                <!-- none of the list, or the list is not here yet -->
                <option v-if="(node.credentials || {})[slot.name]
                              && !usable[slot.name]?.some((one) => one.id === node.credentials[slot.name])"
                        :value="String(node.credentials[slot.name])" selected>
                  {{ usable[slot.name] ? t("A credential you may not use here (id {id})", { id: node.credentials[slot.name] })
                    : t("Credential (id {id})", { id: node.credentials[slot.name] }) }}</option>
                <option v-for="one in usable[slot.name] || []" :key="one.id" :value="String(one.id)"
                        :selected="one.id === (node.credentials || {})[slot.name]">{{ one.name }} · {{ one.project }}</option>
              </select>
              <!-- a window over the editor: the credential this workflow's by default (plans 24 and 25) -->
              <button v-if="!locked" type="button" class="btn small" aria-haspopup="dialog" data-credential-new
                      @click="creating = slot">{{ t("New credential") }}</button>
            </span>
            <!-- what the definition says of it, e.g. Email received without its mailbox (review of plan 23, M8) -->
            <div v-if="problemsOf(slot.name).length" :id="`credential-${slot.name}-problem`">
              <p v-for="message in problemsOf(slot.name)" :key="message" class="settings-problem" role="alert">{{ message }}</p></div>
          </div>
          <section v-if="isCalled(type.type)" class="settings-addresses" data-addresses>
            <h3 class="settings-addresses-title">{{ t("Addresses") }}</h3>
            <p v-if="!hookAddresses.length" class="hint">{{ t("Fill in the path first.") }}</p>
            <div v-for="row in hookAddresses" :key="row.kind" class="settings-address" :data-address="row.kind">
              <span class="settings-address-kind">{{ t(ADDRESS_LABELS[row.kind]) }}
                <span v-if="row.off" class="badge">{{ t("Off") }}</span></span>
              <span class="settings-address-line">
                <input class="settings-address-url" :value="row.url" readonly :aria-label="t(ADDRESS_LABELS[row.kind])">
                <button type="button" class="btn small" :data-copy="row.kind" @click="copy(row, $event)">
                  {{ copied === row.url ? t("Copied.") : t("Copy") }}</button>
                <a v-if="type.type === 'formTrigger'" class="btn small" :href="row.url" target="_blank" rel="noopener"
                   :data-open="row.kind">{{ t("Open") }}</a></span>
              <span class="hint">{{ row.kind === "test" ? t("Answers once while you listen.")
                : t("Answers the version saved there while it is on.") }}</span>
              <span v-if="row.kind === 'test' && mayListen && !locked" class="settings-listen">
                <button v-if="!listening?.until" type="button" class="btn small" data-listen
                        @click="emit('listen')">{{ type.type === "formTrigger" ? t("Listen for a test send")
                          : t("Listen for a test call") }}</button>
                <template v-else>
                  <span role="status" data-listening>{{ t("Listening… until {time}", { time: listenUntil }) }}</span>
                  <button type="button" class="btn small" data-listen-stop @click="emit('stop-listening')">{{ t("Stop") }}</button>
                </template>
              </span>
              <p v-if="row.kind === 'test' && listening?.problem" class="settings-problem" role="alert">{{ listening.problem }}</p>
            </div>
          </section>
          <WebhookTokens v-if="type.type === 'webhookTrigger'" :node="node" :workflow="workflow" :locked="locked" />
          <JiraHook v-if="type.type === 'jiraTrigger'" :node="node" :type="type" :workflow="workflow"
                    :origin="origin" :locked="locked" />
          <FormLogin v-if="type.type === 'formTrigger' && node.params?.auth === 'password'" :node="node"
                     :workflow="workflow" :locked="locked" />
          <MailLooks v-if="type.type === 'emailTrigger'" :node="node" :workflow="workflow" />
          <fieldset v-if="startStep" class="settings-failure" data-failure-action>
            <legend>{{ t("Action on failure") }}</legend>
            <p class="hint">{{ t("When a run in production fails") }}</p>
            <p v-if="locked" class="settings-note" data-failure-text>{{ failureText }}</p>
            <template v-else>
              <label class="check-line"><input type="radio" name="on-failure" value="none" :checked="choice.run === 'none'"
                     @change="choose({ run: 'none' })"> <span>{{ t("None") }}</span></label>
              <label class="check-line"><input type="radio" name="on-failure" value="step" :checked="choice.run === 'step'"
                     :disabled="!ownSteps.length && choice.run !== 'step'"
                     @change="choose({ run: 'step', node: ownSteps[0].id })"> <span>{{ t("Run a step On error of this workflow") }}</span></label>
              <select v-if="choice.run === 'step'" class="settings-failure-choice" data-failure-step
                      :aria-label="t('Run a step On error of this workflow')" :value="missingStep ? '' : choice.node"
                      @change="choose({ run: 'step', node: $event.target.value })">
                <option v-if="missingStep" value="" disabled>—</option>
                <option v-for="step in ownSteps" :key="step.id" :value="step.id">{{ step.name }}</option>
              </select>
              <p v-if="!ownSteps.length" class="hint">{{ t("Add a step On error first.") }}</p>
              <label class="check-line"><input type="radio" name="on-failure" value="workflow" :checked="choice.run === 'workflow'"
                     :disabled="!workflowChoices.length && choice.run !== 'workflow'"
                     @change="choose({ run: 'workflow', workflow: workflowChoices[0].id })"> <span>{{ t("Run another workflow") }}</span></label>
              <select v-if="choice.run === 'workflow'" class="settings-failure-choice" data-failure-workflow
                      :aria-label="t('Run another workflow')" :value="choice.workflow"
                      @change="choose({ run: 'workflow', workflow: Number($event.target.value) })">
                <option v-for="row in workflowChoices" :key="row.id" :value="row.id">{{ row.name }}</option>
              </select>
              <p v-if="listed && !workflowChoices.length" class="hint">{{ t("No workflow with a step On error that you may run.") }}</p>
            </template>
            <p v-for="message in failureProblems()" :key="message" class="settings-problem" role="alert">{{ message }}</p>
          </fieldset>
          </div>
          <div v-if="hasSettings" v-show="tab === 'settings'" id="step-panel-settings" role="tabpanel" aria-labelledby="step-tab-settings"
               data-step-panel="settings">
          <!-- turned off (the owner, 4. 12.): here too, for a keyboard (review minor 8); never a start step -->
          <label class="check-line">
            <input type="checkbox" data-setting-off :checked="settings.disabled === true" :disabled="locked"
                   @change="emit('setting', { name: 'disabled', value: $event.target.checked ? true : null })">
            <span>{{ t("Turned off: a run passes its items on without running this step") }}</span></label>
          <fieldset class="settings-failure" data-failure>
            <legend>{{ t("When an item fails") }}</legend>
            <!-- A step of the whole input fails as one: the run stops (review of plan 18, M3). -->
            <p v-if="wholeBatch" class="settings-note" data-batch-note>{{ t("This step takes all its items at once: when it fails, the run stops.") }}</p>
            <div v-else class="field settings-field">
              <label for="setting-on-error">{{ t("On error") }}</label>
              <select id="setting-on-error" :value="settings.on_error || 'stop'" :disabled="locked"
                      @change="emit('setting', { name: 'on_error', value: $event.target.value === 'stop' ? null : $event.target.value })">
                <option value="stop">{{ t("Stop the run") }}</option>
                <option value="continue">{{ t("Go on with the item as it came") }}</option>
                <option value="error_output">{{ t("Send it to the output Error") }}</option>
              </select>
              <p v-for="message in problemsOf('on_error')" :key="message" class="settings-problem" role="alert">{{ message }}</p>
            </div>
            <div class="settings-row">
              <span class="field settings-field"><label for="setting-retry">{{ t("Retries") }}</label>
                <input id="setting-retry" v-stored="retry.max || 0" type="number" min="0" max="5" :readonly="locked"
                       aria-describedby="retry-hint" @change="setRetry('max', $event.target.value)"></span>
              <span class="field settings-field"><label for="setting-wait">{{ t("Seconds between them") }}</label>
                <input id="setting-wait" v-stored="retry.wait_seconds || 1" type="number" min="1" max="60"
                       aria-describedby="retry-hint" :readonly="locked || !retry.max"
                       @change="setRetry('wait_seconds', $event.target.value)"></span>
            </div>
            <p id="retry-hint" class="hint">{{
              t("0 to 5 retries, 1 to 60 seconds between them. What the service did before its answer was lost is done again.") }}</p>
            <p v-for="message in problemsOf('retry')" :key="message" class="settings-problem" role="alert">{{ message }}</p>
          </fieldset>
          </div>
        </section>
        <section class="settings-pane settings-data" aria-labelledby="settings-output-title">
          <h3 id="settings-output-title">{{ t("Output") }}<span v-if="ran || mode === 'run' || pinned" class="settings-state"
              :class="`state-${ended.kind}`" data-step-state><span aria-hidden="true">{{ MARKS[ended.kind] }}</span> {{ ended.text }}</span></h3>
          <div v-if="failedAt" class="settings-failed-at" role="alert" data-failed-at>
            <p class="settings-problem">{{ t("The run failed at the step {step}: {error}", { step: failedAt.name, error: run.error || "" }) }}</p>
            <button type="button" class="btn small" @click="emit('go', failedAt.id, '')">{{ t("Open the step") }}</button>
          </div>
          <p v-if="pinned" class="settings-note" data-pinned>{{ t("Pinned: runs from the editor take this output and do not run the step, until you unpin it or save.") }}
            <button type="button" class="btn small" data-unpin @click="emit('unpin')">{{ t("Unpin") }}</button></p>
          <p v-else-if="!locked" class="settings-note settings-buttons">
            <button v-if="ran" type="button" class="btn small" data-pin @click="emit('pin')">{{ t("Pin this output") }}</button>
            <!-- the workflow's newest run that gave its whole output (plan 75), another one than the editor shows -->
            <button type="button" class="btn small" data-pin-last @click="emit('pin-last')">{{
              ran ? t("Pin an earlier run's output") : t("Pin the last run's output") }}</button>
            <button type="button" class="btn small" data-pin-type :aria-expanded="typing ? 'true' : 'false'"
                    @click="typing = !typing">{{ t("Type data to pin") }}</button></p>
          <div v-if="typing && !pinned && !locked" data-pin-typed>
            <label class="field settings-field"><span>{{ t("Items as JSON: a list of objects, or one object") }}</span>
              <textarea v-model="typedText" rows="6" spellcheck="false" placeholder='[{"order": 7}]'></textarea></label>
            <p v-if="typedProblem" class="settings-problem" role="alert">{{ typedProblem }}</p>
            <p class="settings-note settings-buttons"><button type="button" class="btn small primary" data-pin-typed-save
                    @click="emit('pin-typed', typedText, (problem) => { typedProblem = problem; if (!problem) typing = false; })">{{ t("Pin") }}</button>
              <button type="button" class="btn small ghost" @click="typing = false">{{ t("Cancel") }}</button></p>
          </div>
          <div v-if="pinned" class="step-data" data-pinned-output>
            <ItemsView v-for="(items, name) in pinnedOutputs" :key="name"
                       :title="Object.keys(pinnedOutputs).length > 1 ? outputNames[name] ?? name : ''"
                       :items="items" :count="items.length" :shown="items.length" :files="files" />
          </div>
          <StepData v-else-if="ran" :key="`out-${run.id}-${run.status}-${run.steps.length}`" :run="run.id" :node="node.id"
                    :steps="run.steps" :files="files" part="output" :words="outputNames" @shown="bringOutputIntoView" />
          <p v-else class="settings-note">{{ notRun }}</p>
        </section>
      </div>
    </div>
    <template v-for="side in ['before', 'after']" :key="side">
      <div v-if="beside[side].length" class="step-nav" :class="`step-nav-${side}`">
        <button type="button" class="btn icon step-nav-button" :data-step-nav="side"
                :aria-expanded="beside[side].length > 1 ? choosing === side : null"
                :aria-label="sideLabel(side)" :title="sideTitle(side)"
                @click="stepTo(side)">{{ side === "before" ? "‹" : "›" }}</button>
        <ul v-if="choosing === side" class="step-nav-list" :data-step-nav-list="side">
          <li v-for="one in beside[side]" :key="one.id">
            <button type="button" class="btn ghost small" :data-step-nav-to="one.id" @click="goTo(one.id, side)">{{ one.name }}</button></li>
        </ul>
      </div>
    </template>
    <NewCredential v-if="creating" :workflow="workflow" :types="creating.types" @made="madeCredential"
                 @close="backToSlot(creating.name)" />
    <BuildWindow v-if="building" v-bind="opened" :items="inputItems" :steps="stepsBefore" :items-of="itemsOf" :variables="variables"
                 :ask="preview" @use="useBuilt" @close="building = null" />
</div>
</template>
