<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The window of a step (design of the editor, E2; plan 16, Task 3): over the whole height, Input |
     the middle | Output. Input and Output show what came in and how the step ended (its state, its
     items) in the editor's last run, or in the run of the tab Runs (mode "run"; design of runs, B7;
     StepData); the middle has the tabs Parameters (the form of the step's parameters, fields.js) and
     Settings (how it handles a failed item: On error and Retry, B2); a start step's Parameters end with
     its Action on failure (failure.js; plan 17). In mode "run" and for a reader
     the middle is read only, and a run's step is neither renamed nor deleted. A change is the editor's at once (and one step of undo); Save stores it.
     The problems of the last save stand at their fields. Escape, × or a click beside it closes it;
     the window takes the focus (tabindex -1), so a click on its text keeps Escape and Delete in it. -->
<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { t, tn } from "../texts.js";
import Icon from "../canvas/Icon.vue";
import { iconOfType } from "../canvas/stepIcons.js";
import { NOT_A_NUMBER, addRow, addressOf, fillInsAt, fromField, removeRow, setRow, shown, toField } from "./fields.js";
import { usesPicker } from "./choicesPicker.js";
import ChoicesPicker from "./ChoicesPicker.vue";
import OfferedField from "./OfferedField.vue";
import RowsField from "./RowsField.vue";
import { patternSample } from "./datePattern.js";
import { fieldNames } from "./inputFields.js";
import { loadKey, missingFor, neededValues, slotOf } from "./loaded.js";
import { stepKey } from "./stepNav.js";
import StepData from "../run/StepData.vue";
import ItemsView from "../run/ItemsView.vue";
import NewCredential from "./NewCredential.vue";
import WebhookTokens from "./WebhookTokens.vue";
import JiraHook from "./JiraHook.vue";
import MailLooks from "./MailLooks.vue";
import CodeField from "./CodeField.vue";
import CronField from "./CronField.vue";
import InputBefore from "../run/InputBefore.vue";
import { touchFirst } from "../touch.js";
import { openingTab, outputLine } from "./tabs.js";
import { actionOf, choiceOf, savedProblem, stepChoices, workflowOptions } from "./failure.js";
import { FORM_PREFIXES, addresses } from "./webhook.js";
import { FIELD_KINDS, FORM_CONDITIONS, NO_VALUE_CONDITIONS, addField, conditionChoices, moveField, removeField, setCondition,
  setField } from "./formFields.js";
import DataFields from "./DataFields.vue";
import PeoplePicker from "./PeoplePicker.vue";
import VariablesPicker from "./VariablesPicker.vue";
import FormLogin from "./FormLogin.vue";
import { previewed } from "./preview.js";
import ExprField from "./ExprField.vue";
import { api } from "../api.js";
import { copyText } from "./clipboard.js";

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
  files: { type: String, default: "" },
  steps: { type: Array, default: () => [] }, // the flow's steps (the steps On error an action may run)
  workflow: { type: [Number, String], default: null }, // the workflow (the workflows an action may run)
  origin: { type: String, default: "" }, // the instance's public address (a Webhook step's addresses)
  switches: { type: Object, default: () => ({}) }, // {uat, production}: whether they are on
  mayListen: { type: Boolean, default: false }, // one who may run it listens for a test call
  listening: { type: Object, default: null }, // {until, problem} while this step listens
  mayPreview: { type: Boolean, default: false }, // an editor of the workflow sees the result of an expression
  edges: { type: Array, default: () => [] }, // the editor's connections (a step's input before it runs, plan 26)
  // the steps right before and after it in the flow, [{id, name}] (the owner, 7. 12.: back and forward from here)
  before: { type: Array, default: () => [] },
  after: { type: Array, default: () => [] },
  pins: { type: Object, default: () => ({}) }, // the editor's pinned outputs, by step (plans 30, 53)
});
// Data typed by hand to pin (plan 53): the field's text and what is wrong with it.
const typing = ref(false);
const typedText = ref("");
const typedProblem = ref("");
const emit = defineEmits(["change", "setting", "credential", "rename", "close", "remove", "listen", "stop-listening",
  "run-before", "pin", "pin-last", "unpin", "pin-typed", "go"]);
const ran = computed(() => Boolean(props.run && props.run.steps.some((step) => step.node_id === props.node.id)));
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
const stepOfRun = computed(() => props.run?.steps.find((step) => step.node_id === props.node.id) || null);
// Its pin overrides what it gave (the owner, 11. 12. 2026): shown as an output would be, the only one until unpinned.
const pinnedOutputs = computed(() => props.pins[props.node.id] || null);
const pinned = computed(() => Boolean(pinnedOutputs.value));
const ended = computed(() => (pinned.value
  ? { kind: "ok", text: `${t("Pinned")} · ${tn("{count} item", Object.values(pinnedOutputs.value)
    .reduce((sum, items) => sum + items.length, 0))}` }
  : outputLine(stepOfRun.value, t, tn)));
const MARKS = { ok: "✓", danger: "!", muted: "–" };
const notRun = computed(() => {
  if (props.mode === "run") return t("This step did not run in this run.");
  if (props.run) return t("This step did not run in the last run.");
  return t("Run the workflow to see the data here.");
});
const settings = computed(() => props.node.settings || {});
// The engine's default wait is 1 s (walk._attempts); the window says the same (review of plan 12, M9).
const retry = computed(() => ({ max: 0, wait_seconds: 1, ...(settings.value.retry || {}) }));

// Retry: 0 to 5 more attempts, 1 to 60 s between them (design of runs, B2); 0 attempts takes it away.
function setRetry(name, typed) {
  const number = Math.round(Number(typed));
  const [low, high] = name === "max" ? [0, 5] : [1, 60];
  if (!Number.isFinite(number)) return;
  const next = { ...retry.value, [name]: Math.min(high, Math.max(low, number)) };
  emit("setting", { name: "retry", value: next.max ? next : null });
}
const local = ref({}); // problems of what was typed, by parameter
const box = ref(null);
const shell = ref(null);  // the window with its side buttons, which lie outside its box

// A field of the input into a parameter (plan 18, Task 10): Insert puts it where the focus was last in
// a parameter (else into the first one that takes text), as typed there (the field's change saves it).
let lastField = null;
// The steps' names as they are now: an earlier step renamed since the run is read by its new name (M9).
const stepNames = computed(() => Object.fromEntries(props.steps.map((one) => [one.id, one.name])));
// Only fields of text take an expression: a number field would be emptied (review of plan 18, I4).
const TAKES_TEXT = "input[type=text]:not([readonly]), input:not([type]):not([readonly]), textarea:not([readonly])";
function onFieldFocus(event) {
  if (event.target.matches?.(TAKES_TEXT)) lastField = event.target;
}
function insertExpression(text) {
  const field = lastField && box.value?.contains(lastField) ? lastField
    : box.value?.querySelector(TAKES_TEXT.split(", ").map((one) => `[data-param] ${one}`).join(", "));
  if (!field) return;
  const start = field.selectionStart ?? field.value.length;
  const end = field.selectionEnd ?? field.value.length;
  field.value = `${field.value.slice(0, start)}${text}${field.value.slice(end)}`;
  field.dispatchEvent(new Event("input", { bubbles: true }));
  field.dispatchEvent(new Event("change", { bubbles: true }));
  field.focus();
  field.setSelectionRange?.(start + text.length, start + text.length);
}

// The preview of expressions (plan 18, Task 9): what a parameter with {{ }} gives for the first item
// of the step's input in the run shown (the editor's last run, or the tab Runs' run).
const previews = ref({}); // name -> {text} | {error} | {note}
let previewTimer = null;
async function refreshPreviews() {
  const wanted = props.mayPreview ? previewed(props.type.params, props.node.params) : [];
  const next = {};
  for (const [name, expression] of wanted) {
    if (!props.run?.id || !props.workflow) {
      next[name] = { note: t("Run the workflow to see the result.") };
      continue;
    }
    try {
      const found = await api.preview(props.workflow, expression, props.run.id, props.node.id);
      if (!found.ran) next[name] = { note: notRun.value };
      else if (found.error) next[name] = { error: found.error };
      else next[name] = { text: found.result };
    } catch {
      next[name] = { note: t("The result could not be read.") };
    }
  }
  previews.value = next;
}
watch(() => [JSON.stringify(props.node.params), props.run?.id], () => {
  window.clearTimeout(previewTimer);
  previewTimer = window.setTimeout(refreshPreviews, 300);
}, { immediate: true });

// The addresses of a Webhook step (plan 18, Task 2): test, UAT and production, and Copy.
const ADDRESS_LABELS = { test: "Test", uat: "UAT", production: "Production" };
const hookAddresses = computed(() => {
  if (props.type.type === "webhookTrigger") return addresses(props.origin, props.node.params?.path, props.switches);
  if (props.type.type === "formTrigger") {
    return addresses(props.origin, props.node.params?.path, props.switches, FORM_PREFIXES);
  }
  return [];
});
// A form's fields (plan 29): rows of kind, label, name, required, hint and a choice's options, each change committed.
const KIND_LABELS = { text: "Text", long_text: "Long text", number: "Number", email: "E-mail", date: "Date",
  choice: "Choice from a list", checkbox: "Checkbox", file: "File", page: "Next page" };
const formFields = (param) => (Array.isArray(props.node.params?.[param.name]) ? props.node.params[param.name] : []);
// a form condition's words, as IF's (steps.OPERATOR_LABELS; plan 76)
const OPERATOR_WORDS = { equals: "equals", not_equals: "does not equal", contains: "contains",
  not_contains: "does not contain", starts_with: "starts with", ends_with: "ends with", is_empty: "is empty",
  is_not_empty: "is not empty" };
// the field a form field's condition names (plan 44)
const controllerOf = (param, field) => formFields(param).find((one) => one.name === field.show_if?.field) || null;
const changeFields = (param, fields) => commit(param, fields);
const copied = ref("");
async function copy(row, event) {
  await copyText(row.url, event.target.closest(".settings-address")?.querySelector("input"));
  copied.value = row.kind;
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
// The last run's error of this step on a line of its code (plan 81).
function runErrorOf() {
  const error = props.run?.steps?.find((step) => step.node_id === props.node.id && step.error)?.error;
  return error?.line ? { line: error.line, message: error.message } : null;
}

function problemsOf(name) {
  return [...(local.value[name] ? [t(local.value[name])] : []),
    ...props.problems.filter((problem) => problem.field === name).map((problem) => problem.message)];
}

// One box of a parameter of many choices ticked or not: the ticked ones after it (fields.js keeps their order).
function tick(param, value, on) {
  const ticked = toField(param, props.node.params[param.name]).filter((one) => one !== value);
  return on ? [...ticked, value] : ticked;
}

// `bad`: the browser could not read what was typed (a number field reports "" then; review M4).
function commit(param, typed, bad = false) {
  const result = bad ? { problem: NOT_A_NUMBER } : fromField(param, typed, props.node.params[param.name]);
  local.value = { ...local.value, [param.name]: result.problem || "" };
  if (!result.problem) emit("change", { name: param.name, value: result.value });
}

// A "Fill in for" chosen: its fields at once, one Undo (plan 64); buttons, not a select, whose arrows would fill in
// as they move (review of plans 64-67).
function fillIn(fill) {
  emit("change", { values: fill.values });
}

// The items the Input panel shows (plan 65): a field of the input offers the names of their fields.
const inputItems = ref([]);
// Each param that offers values (plan 64), with the names of the input for a field of the input (plan 65) and the
// choices loaded from the service (plan 67): by name, the param as the offered field takes it; none when there is
// nothing to offer (a plain field then).
const offered = computed(() => Object.fromEntries(props.type.params.flatMap((param) => {
  const names = (param.from_input ? fieldNames(inputItems.value, param.from_input) : [])
    .map((name) => ({ value: name, label: name }));
  const suggestions = [...(param.suggestions || []), ...names, ...(loadedFor(param) || [])];
  return suggestions.length ? [[param.name, { ...param, suggestions }]] : [];
})));

// A rows param's columns that name a field of the input (plan 66 with plan 65): their names, by column.
function columnNames(param) {
  return Object.fromEntries((param.columns || []).filter((column) => column.from_input)
    .map((column) => [column.name, fieldNames(inputItems.value, column.from_input)]));
}

// Choices loaded from the service (plan 67): by key (the field, the credential, what it needs), while the window
// is open; a failure by field, said under it.
const loaded = ref({});
const loading = ref({});
const loadProblems = ref({});
// Another step in the window: the input's items and the lists loaded were the last one's.
watch(() => props.node.id, () => {
  inputItems.value = [];
  loaded.value = {};
  loadProblems.value = {};
});
function loadedFor(param) {
  return param.load ? loaded.value[loadKey(param, props.node, props.type)] || null : null;
}
function loadMissing(param) {
  const missing = missingFor(param, props.node, props.type);
  if (!missing) return "";
  return missing.what === "credential" ? t("Choose the step's credential first.")
    : t("Choose {field} first.", { field: missing.field });
}
async function loadChoices(param) {
  const key = loadKey(param, props.node, props.type);
  loading.value = { ...loading.value, [param.name]: true };
  loadProblems.value = { ...loadProblems.value, [key]: "" };
  try {
    const found = await api.lookup(props.workflow, props.type.type, param.name,
      props.node.credentials[slotOf(props.type)], neededValues(param, props.node));
    loaded.value = { ...loaded.value, [key]: found };
    if (!found.length) loadProblems.value = { ...loadProblems.value, [key]: t("The service gave no choice.") };
    await nextTick();
    box.value?.querySelector(`#param-${param.name}`)?.focus();  // its list opens on the field
  } catch (error) {
    loadProblems.value = { ...loadProblems.value, [key]: t(error.message) };
  } finally {
    loading.value = { ...loading.value, [param.name]: false };
  }
}

// Now written in a date pattern, in the step's time zone (its param "zone"; plan 64).
function sampleOf(param) {
  const zone = props.type.params.find((one) => one.name === "zone");
  return patternSample(toField(param, props.node.params[param.name]),
    new Date(), zone ? toField(zone, props.node.params.zone) : "UTC");
}

function rows(param) {
  return toField(param, props.node.params[param.name]);
}

function changeRows(param, value) {
  emit("change", { name: param.name, value });
}

// The row's button goes with the row: the focus stays in the window, not on the page.
async function removeTheRow(param, index) {
  changeRows(param, removeRow(rows(param), index));
  await nextTick();
  box.value?.focus();
}

// Back or forward in the flow (the owner, 7. 12.): one step there opens at once; of several, a list to choose from.
const choosing = ref(null);  // "before" | "after" while its list is open
async function goTo(id, side = "") {
  await leaveField();
  choosing.value = null;
  emit("go", id, side);
}
function stepsOn(side) {
  return side === "before" ? props.before : props.after;
}
// The words of a side's button: the step it goes to when there is one.
function sideLabel(side) {
  return side === "before" ? t("Previous step") : t("Next step");
}
function sideTitle(side) {
  const found = stepsOn(side);
  if (found.length !== 1) return sideLabel(side);
  const name = found[0].name;
  return side === "before" ? t("Previous step: {name}", { name }) : t("Next step: {name}", { name });
}
function stepTo(side) {
  const found = stepsOn(side);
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
  if (creating.value) return; // the window of a new credential is over it: its Escape is that window's (plan 25)
  if (event.key === "Escape" && !event.defaultPrevented) close();
}
// What the person may use in each slot, read again after a credential is made (another slot of its kind offers it).
function loadUsable() {
  if (!props.workflow) return Promise.resolve();
  return Promise.all((props.type.credentials || []).map((slot) => api.usableCredentials(props.workflow, slot.types)
    .then((found) => (usable.value = { ...usable.value, [slot.name]: found.choices }))
    .catch(() => (usable.value = { ...usable.value, [slot.name]: [] }))));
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
onMounted(() => {
  loadUsable();
  if (props.workflow && props.type.params.some((param) => param.kind === "workflow")) {
    api.callableWorkflows(props.workflow).then((found) => (callable.value = found.choices)).catch(() => (callable.value = []));
  }
  if (startStep.value && props.workflow) {
    api.failureWorkflows(props.workflow).then((found) => {
      listed.value = found.choices;
      saved.value = found.chosen[props.node.id] || null;
    }).catch(() => (listed.value = []));
  }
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
  window.removeEventListener("keydown", onEscape);
  window.clearTimeout(previewTimer);
});
</script>

<template>
  <div ref="shell" class="settings-backdrop" @click.self="close" @keydown="onArrows">
    <div ref="box" class="settings-window" tabindex="-1" role="dialog" aria-modal="true" aria-labelledby="settings-title"
         :data-settings-step="node.id" @keydown.esc.stop="close">
      <div class="settings-head">
        <span class="step-tile" :class="`tile-${type.group}`" aria-hidden="true"><Icon :path="iconOfType(type)" /></span>
        <div class="settings-name">
          <h2 id="settings-title" :class="mode === 'run' ? 'settings-run-name' : 'sr-only'">{{ node.name }}</h2>
          <template v-if="mode !== 'run'">
            <label class="sr-only" for="settings-name">{{ t("Name of the step") }}</label>
            <input id="settings-name" class="settings-name-field" :value="node.name" :readonly="readOnly" maxlength="60"
                   autocomplete="off" @change="emit('rename', $event.target.value)">
          </template>
          <span class="settings-kind">{{ type.label }}</span>
        </div>
        <button v-if="!locked" type="button" class="btn small danger" data-remove-step @click="emit('remove')">{{ t("Delete the step") }}</button>
        <button type="button" class="btn icon ghost" :aria-label="t('Close')" @click="close">×</button>
      </div>
      <p v-for="message in problemsOf(null)" :key="message" class="settings-problem" role="alert">{{ message }}</p>
      <div class="settings-panes">
        <section class="settings-pane settings-data" aria-labelledby="settings-input-title">
          <h3 id="settings-input-title">{{ t("Input") }}</h3>
          <StepData v-if="ran" :key="`in-${run.id}-${run.status}-${run.steps.length}`" :run="run.id" :node="node.id"
                    :steps="run.steps" :files="files" compact part="input" :insertable="!locked" :names="stepNames"
                    @insert="insertExpression" @items="(items) => (inputItems = items)" />
          <!-- not run yet: what the steps before it gave in the last run (plan 26) -->
          <InputBefore v-else-if="mode === 'edit' && type.group !== 'trigger' && workflow" :run="run" :node="node.id"
                       :edges="edges" :inputs="type.inputs?.length ? type.inputs : ['main']" :input-labels="type.input_labels || {}"
                       :files="files" :insertable="!locked" :may-run="mayListen" :names="stepNames" :pins="pins"
                       :steps="steps"
                       @insert="insertExpression"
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
               @focusin="onFieldFocus"
               data-step-panel="parameters">
          <p v-if="!type.params.length" class="settings-note">{{ t("This step has nothing to set.") }}</p>
          <div v-for="param in type.params" v-show="shown(param, type.params, node.params)" :key="param.name"
               class="field settings-field" :data-param="param.name">
            <!-- a step's menu that fills several fields at once, at the first of them (plan 64); not stored -->
            <div v-if="fillInsAt(type, param.name).length && !locked" class="settings-fill-in" role="group"
                 :aria-labelledby="`fill-in-${param.name}`">
              <span :id="`fill-in-${param.name}`">{{ t("Fill in for") }}</span>
              <button v-for="fill in fillInsAt(type, param.name)" :key="fill.label" type="button" class="btn small"
                      :data-fill-in="fill.label" @click="fillIn(fill)">{{ fill.label }}</button>
            </div>
            <template v-if="param.kind === 'switch'">
              <label class="check-line"><input type="checkbox" :checked="toField(param, node.params[param.name])"
                     :disabled="locked" @change="commit(param, $event.target.checked)"> <span>{{ param.label }}</span></label>
            </template>
            <!-- a long list, or one by groups: chips and a panel to search and tick (plan 73) -->
            <div v-else-if="usesPicker(param)" class="settings-picker" role="group" :data-choices="param.name"
                 :aria-labelledby="`label-${param.name}`" :aria-invalid="problemsOf(param.name).length ? 'true' : null">
              <span :id="`label-${param.name}`" class="field-label">{{ param.label }}<span v-if="param.required"
                    aria-hidden="true"> *</span></span>
              <ChoicesPicker :param="param" :value="toField(param, node.params[param.name])" :locked="locked"
                             @change="commit(param, $event)" />
            </div>
            <fieldset v-else-if="param.kind === 'choices'" class="settings-choices" :data-choices="param.name"
                      :aria-invalid="problemsOf(param.name).length ? 'true' : null">
              <legend class="field-label">{{ param.label }}<span v-if="param.required" aria-hidden="true"> *</span></legend>
              <label v-for="choice in param.choices" :key="choice.value" class="check-line">
                <input type="checkbox" :value="choice.value" :disabled="locked"
                       :checked="toField(param, node.params[param.name]).includes(choice.value)"
                       @change="commit(param, tick(param, choice.value, $event.target.checked))">
                <span>{{ choice.label }}</span></label>
            </fieldset>
            <fieldset v-else-if="param.kind === 'form_fields'" class="settings-form-fields" data-form-fields>
              <legend class="field-label">{{ param.label }}</legend>
              <p v-if="!formFields(param).length" class="hint">{{ t("No field yet.") }}</p>
              <div v-for="(field, index) in formFields(param)" :key="index" class="settings-form-field" :data-form-field="index">
                <span class="settings-form-field-line">
                  <select :aria-label="t('Kind of the field')" :value="field.kind" :disabled="locked"
                          @change="changeFields(param, setField(formFields(param), index, 'kind', $event.target.value))">
                    <option v-for="kind in FIELD_KINDS" :key="kind" :value="kind">{{ t(KIND_LABELS[kind]) }}</option>
                  </select>
                  <input :aria-label="t('Label')" :placeholder="t('Label')" :value="field.label" :readonly="locked"
                         @change="changeFields(param, setField(formFields(param), index, 'label', $event.target.value))">
                  <input :aria-label="t('Name in the item')" :placeholder="t('Name in the item')" :value="field.name"
                         :readonly="locked" class="code" spellcheck="false"
                         @change="changeFields(param, setField(formFields(param), index, 'name', $event.target.value))">
                </span>
                <span class="settings-form-field-line">
                  <label class="check-line"><input type="checkbox" :checked="field.required" :disabled="locked"
                         @change="changeFields(param, setField(formFields(param), index, 'required', $event.target.checked))">
                    <span>{{ t("Required") }}</span></label>
                  <input :aria-label="t('Hint')" :placeholder="t('Hint')" :value="field.hint" :readonly="locked"
                         @change="changeFields(param, setField(formFields(param), index, 'hint', $event.target.value))">
                  <template v-if="!locked">
                    <button type="button" class="btn icon ghost" :aria-label="t('Move up')" :disabled="index === 0"
                            @click="changeFields(param, moveField(formFields(param), index, -1))">↑</button>
                    <button type="button" class="btn icon ghost" :aria-label="t('Move down')"
                            :disabled="index === formFields(param).length - 1"
                            @click="changeFields(param, moveField(formFields(param), index, 1))">↓</button>
                    <button type="button" class="btn icon ghost" :aria-label="t('Remove the field')"
                            @click="changeFields(param, removeField(formFields(param), index))">×</button>
                  </template>
                </span>
                <!-- shown only when an earlier field has a value (plan 44) -->
                <span v-if="field.kind !== 'page' && conditionChoices(formFields(param), index).length"
                      class="settings-form-field-line" data-form-condition>
                  <label class="check-line"><input type="checkbox" :checked="Boolean(field.show_if)" :disabled="locked"
                         @change="changeFields(param, setCondition(formFields(param), index, $event.target.checked
                           ? { field: conditionChoices(formFields(param), index).at(-1).name, is: '' } : null))">
                    <span>{{ t("Show only when") }}</span></label>
                  <template v-if="field.show_if">
                    <select :aria-label="t('Field')" :value="field.show_if.field" :disabled="locked"
                            @change="changeFields(param, setCondition(formFields(param), index,
                              { field: $event.target.value, is: '' }))">
                      <option v-for="one in conditionChoices(formFields(param), index)" :key="one.name"
                              :value="one.name">{{ one.label || one.name }}</option>
                    </select>
                    <!-- by a condition (plan 76); a checkbox's Ticked or Not ticked says it already -->
                    <select v-if="controllerOf(param, field)?.kind !== 'checkbox'" :aria-label="t('Condition')"
                            :value="field.show_if.operator || 'equals'" :disabled="locked" data-form-condition-operator
                            @change="changeFields(param, setCondition(formFields(param), index,
                              { field: field.show_if.field, operator: $event.target.value, is: field.show_if.is }))">
                      <option v-for="one in FORM_CONDITIONS" :key="one" :value="one">{{ t(OPERATOR_WORDS[one]) }}</option>
                    </select>
                    <template v-if="NO_VALUE_CONDITIONS.includes(field.show_if.operator)" />
                    <select v-else-if="controllerOf(param, field)?.kind === 'choice' || controllerOf(param, field)?.kind === 'checkbox'"
                            :aria-label="t('Has the value')" :value="field.show_if.is" :disabled="locked"
                            @change="changeFields(param, setCondition(formFields(param), index,
                              { field: field.show_if.field, operator: field.show_if.operator, is: $event.target.value }))">
                      <template v-if="controllerOf(param, field).kind === 'checkbox'">
                        <option value="on">{{ t("Ticked") }}</option>
                        <option value="">{{ t("Not ticked") }}</option>
                      </template>
                      <template v-else>
                        <option value="">—</option>
                        <option v-for="option in controllerOf(param, field).options" :key="option" :value="option">
                          {{ option }}</option>
                      </template>
                    </select>
                    <input v-else :aria-label="t('Has the value')" :placeholder="t('Has the value')"
                           :value="field.show_if.is" :readonly="locked"
                           @change="changeFields(param, setCondition(formFields(param), index,
                             { field: field.show_if.field, operator: field.show_if.operator, is: $event.target.value }))">
                  </template>
                </span>
                <textarea v-if="field.kind === 'choice'" :aria-label="t('Options, one a line')" rows="3"
                          :placeholder="t('Options, one a line')" :value="field.options.join('\n')" :readonly="locked"
                          @change="changeFields(param, setField(formFields(param), index, 'options', $event.target.value))"></textarea>
              </div>
              <button v-if="!locked" type="button" class="btn small" data-form-field-add
                      @click="changeFields(param, addField(formFields(param), 'text'))">+ {{ t("Add a field") }}</button>
            </fieldset>
            <DataFields v-else-if="param.kind === 'data_fields'" :label="param.label" :fields="formFields(param)"
                        :locked="locked" @change="(fields) => changeFields(param, fields)" />
            <PeoplePicker v-else-if="param.kind === 'people'" :param="param" :value="node.params[param.name]"
                          :workflow="String(workflow || '')" :locked="locked" :invalid="problemsOf(param.name).length > 0"
                          @change="(chosen) => emit('change', { name: param.name, value: chosen })" />
            <VariablesPicker v-else-if="param.kind === 'variables' || param.kind === 'variable'" :param="param"
                             :value="node.params[param.name]" :workflow="String(workflow || '')" :locked="locked"
                             :invalid="problemsOf(param.name).length > 0"
                             @change="(chosen) => emit('change', { name: param.name, value: chosen })" />
            <!-- rows of the step's own columns (plan 66: Sort, Summarize, Switch, the SQL steps) -->
            <template v-else-if="param.kind === 'rows'">
              <span class="field-label">{{ param.label }}<span v-if="param.required" aria-hidden="true"> *</span></span>
              <RowsField :param="param" :rows="rows(param)" :locked="locked" :names="columnNames(param)"
                         @change="(value) => changeRows(param, value)" />
            </template>
            <template v-else-if="param.kind === 'pairs' || param.kind === 'conditions'">
              <span class="field-label">{{ param.label }}<span v-if="param.required" aria-hidden="true"> *</span></span>
              <div v-for="(row, index) in rows(param)" :key="index" class="settings-row">
                <template v-if="param.kind === 'pairs'">
                  <input :aria-label="t('Name')" :value="row.name" :readonly="locked" :placeholder="t('Name')"
                         @change="changeRows(param, setRow(rows(param), index, 'name', $event.target.value))">
                  <ExprField :aria-label="t('Value')" :value="row.value" :readonly="locked" :placeholder="t('Value')"
                             @change="changeRows(param, setRow(rows(param), index, 'value', $event.target.value))" />
                </template>
                <template v-else>
                  <ExprField :aria-label="t('Value')" :value="row.left" :readonly="locked" :placeholder="t('Value')"
                             @change="changeRows(param, setRow(rows(param), index, 'left', $event.target.value))" />
                  <select :aria-label="t('Comparison')" :value="row.operator" :disabled="locked"
                          @change="changeRows(param, setRow(rows(param), index, 'operator', $event.target.value))">
                    <option v-for="choice in param.choices" :key="choice.value" :value="choice.value">{{ choice.label }}</option>
                  </select>
                  <ExprField :aria-label="t('Compare with')" :value="row.right" :readonly="locked"
                             :placeholder="t('Compare with')"
                             @change="changeRows(param, setRow(rows(param), index, 'right', $event.target.value))" />
                </template>
                <button v-if="!locked" type="button" class="btn icon ghost" :aria-label="t('Remove the row')"
                        @click="removeTheRow(param, index)">×</button>
              </div>
              <button v-if="!locked" type="button" class="btn small" @click="changeRows(param, addRow(param, rows(param)))">
                + {{ param.kind === "conditions" ? t("Add a condition") : t("Add a row") }}</button>
            </template>
            <template v-else>
              <label :for="`param-${param.name}`">{{ param.label }}<span v-if="param.required" aria-hidden="true"> *</span></label>
              <select v-if="param.kind === 'choice'" :id="`param-${param.name}`" :value="toField(param, node.params[param.name])"
                      :disabled="locked" @change="commit(param, $event.target.value)">
                <option v-for="choice in param.choices" :key="choice.value" :value="choice.value">{{ choice.label }}</option>
              </select>
              <span v-else-if="param.kind === 'workflow'" class="settings-workflow">
                <select :id="`param-${param.name}`" :disabled="locked" data-workflow-choice
                        :aria-invalid="problemsOf(param.name).length ? 'true' : null"
                        @change="commit(param, $event.target.value)">
                  <option value="" :selected="!node.params[param.name]">{{ t("Choose a workflow") }}</option>
                  <option v-if="node.params[param.name] && callable && !callable.some((one) => one.id === node.params[param.name])"
                          :value="String(node.params[param.name])" selected>
                    {{ t("A workflow not offered here (id {id})", { id: node.params[param.name] }) }}</option>
                  <option v-for="one in callable || []" :key="one.id" :value="String(one.id)"
                          :selected="one.id === node.params[param.name]">{{ one.name }}</option>
                </select>
                <a v-if="node.params[param.name]" class="btn small" :href="`/workflows/${node.params[param.name]}/editor`"
                   target="_blank" rel="noopener" data-workflow-open>{{ t("Open it") }}</a>
              </span>
              <textarea v-else-if="param.kind === 'json'" :id="`param-${param.name}`" rows="6" spellcheck="false"
                        class="code" :value="toField(param, node.params[param.name])" :readonly="locked"
                        :aria-invalid="problemsOf(param.name).length ? 'true' : null"
                        @change="commit(param, $event.target.value)"></textarea>
              <!-- a Schedule's cron, built by clicking (plan 63) -->
              <CronField v-else-if="param.kind === 'text' && param.cron" :id="`param-${param.name}`"
                         :value="toField(param, node.params[param.name])" :locked="locked"
                         @update="commit(param, $event)" />
              <!-- the Code step's JavaScript: line numbers, what is wrong underlined and listed (plan 81) -->
              <CodeField v-else-if="param.kind === 'text' && param.lines && param.code" :id="`param-${param.name}`"
                         :rows="param.lines" :value="String(toField(param, node.params[param.name]) ?? '')"
                         :locked="locked" :required="param.required" :mode="String(node.params.mode || 'all')"
                         :problems="placedProblems(param.name)" :run-error="runErrorOf()"
                         :aria-invalid="problemsOf(param.name).length ? 'true' : null"
                         @change="commit(param, $event)" />
              <!-- {{ }} marked in colour (plan 43); code (JavaScript) is its own language: never marked -->
              <ExprField v-else-if="param.kind === 'text' && param.lines" :id="`param-${param.name}`" :rows="param.lines"
                         :value="toField(param, node.params[param.name])" :readonly="locked" :required="param.required"
                         :aria-invalid="problemsOf(param.name).length ? 'true' : null"
                         @change="commit(param, $event.target.value)" />
              <!-- a time picked with the browser's own picker, kept as HH:MM (plan 64: Schedule's At) -->
              <input v-else-if="param.widget === 'time'" :id="`param-${param.name}`" type="time" step="60"
                     :value="toField(param, node.params[param.name])" :readonly="locked" :required="param.required"
                     :aria-invalid="problemsOf(param.name).length ? 'true' : null"
                     @change="commit(param, $event.target.value)">
              <!-- an address before the value (Akamai's API host before a call's path; plan 71) and values offered in a
                   list under the field (plan 64); only for a field that has them, the others as before -->
              <span v-else-if="(param.kind === 'text' || param.kind === 'number')
                      && (param.address_of || offered[param.name])" class="settings-addressed">
                <span v-if="addressOf(param, node, usable)" class="settings-address-before" data-address-before>{{
                  addressOf(param, node, usable) }}</span>
                <OfferedField v-if="offered[param.name]" :id="`param-${param.name}`" :param="offered[param.name]"
                              :several="Boolean(param.several)"
                              :value="toField(param, node.params[param.name])" :locked="locked"
                              :numeric="param.kind === 'number'" autocomplete="off" :required="param.required"
                              :aria-invalid="problemsOf(param.name).length ? 'true' : null"
                              @change="commit(param, $event)" />
                <ExprField v-else :id="`param-${param.name}`" :value="toField(param, node.params[param.name])"
                           :readonly="locked" autocomplete="off" :required="param.required"
                           :aria-invalid="problemsOf(param.name).length ? 'true' : null"
                           @change="commit(param, $event.target.value)" />
              </span>
              <ExprField v-else-if="param.kind === 'text'" :id="`param-${param.name}`"
                         :value="toField(param, node.params[param.name])" :readonly="locked" autocomplete="off"
                         :required="param.required" :aria-invalid="problemsOf(param.name).length ? 'true' : null"
                         @change="commit(param, $event.target.value)" />
              <input v-else :id="`param-${param.name}`" :type="param.kind === 'number' ? 'number' : 'text'"
                     :value="toField(param, node.params[param.name])" :readonly="locked" autocomplete="off"
                     :required="param.required" :aria-invalid="problemsOf(param.name).length ? 'true' : null"
                     @change="commit(param, $event.target.value, Boolean($event.target.validity?.badInput))">
            </template>
            <p v-if="param.hint" class="hint">{{ param.hint }}</p>
            <!-- its choices loaded from the service with the step's credential (plan 67) -->
            <div v-if="param.load && !locked && workflow" class="settings-load" :data-load="param.name">
              <button type="button" class="btn small" :disabled="Boolean(loadMissing(param)) || loading[param.name]"
                      :aria-describedby="loadMissing(param) ? `load-why-${param.name}` : null"
                      @click="loadChoices(param)">{{ loading[param.name] ? t("Loading…") : t("Load from the service") }}</button>
              <span v-if="loadMissing(param)" :id="`load-why-${param.name}`" class="hint">{{ loadMissing(param) }}</span>
              <span v-else-if="loadedFor(param)" class="hint" data-loaded>{{
                t("Loaded: {count}", { count: loadedFor(param).length }) }}</span>
            </div>
            <p v-if="loadProblems[loadKey(param, node, type)]" class="settings-problem" role="alert" data-load-problem>{{
              loadProblems[loadKey(param, node, type)] }}</p>
            <!-- a date pattern written now, as a run would write it (plan 64) -->
            <p v-if="param.sample === 'date_pattern' && sampleOf(param)" class="hint" data-pattern-sample>{{
              t("Now: {sample}", { sample: sampleOf(param) }) }}</p>
            <p v-if="previews[param.name]" class="settings-preview" :data-preview="param.name">
              <template v-if="previews[param.name].text !== undefined">{{ t("Result: {value}", { value: previews[param.name].text }) }}</template>
              <span v-else-if="previews[param.name].error" class="settings-problem">{{ previews[param.name].error }}</span>
              <template v-else>{{ previews[param.name].note }}</template>
            </p>
            <p v-for="message in (param.code ? unplacedProblems(param.name) : problemsOf(param.name))" :key="message"
               class="settings-problem" role="alert">{{ message }}</p>
          </div>
          <!-- A step's credentials (plan 21): what the person may use there; the values never come here. -->
          <div v-for="slot in type.credentials || []" v-show="shown(slot, type.params, node.params)"
               :key="`credential-${slot.name}`" class="field settings-field" :data-credential-slot="slot.name">
            <label :for="`credential-${slot.name}`">{{ slot.label }}</label>
            <span class="settings-workflow">
              <select :id="`credential-${slot.name}`" :disabled="locked" data-credential-choice
                      :aria-invalid="problemsOf(slot.name).length ? 'true' : null"
                      @change="emit('credential', { slot: slot.name, value: $event.target.value ? Number($event.target.value) : null })">
                <option value="" :selected="!(node.credentials || {})[slot.name]">{{ t("None#a credential") }}</option>
                <option v-if="(node.credentials || {})[slot.name] && usable[slot.name]
                              && !usable[slot.name].some((one) => one.id === node.credentials[slot.name])"
                        :value="String(node.credentials[slot.name])" selected>
                  {{ t("A credential you may not use here (id {id})", { id: node.credentials[slot.name] }) }}</option>
                <option v-for="one in usable[slot.name] || []" :key="one.id" :value="String(one.id)"
                        :selected="one.id === (node.credentials || {})[slot.name]">{{ one.name }} · {{ one.project }}</option>
              </select>
              <!-- a window over the editor: the credential this workflow's by default (plans 24 and 25) -->
              <button v-if="!locked && workflow" type="button" class="btn small" aria-haspopup="dialog" data-credential-new
                      @click="creating = slot">{{ t("New credential") }}</button>
            </span>
            <!-- what the definition says of it, e.g. Email received without its mailbox (review of plan 23, M8) -->
            <p v-for="message in problemsOf(slot.name)" :key="message" class="settings-problem" role="alert">{{ message }}</p>
          </div>
          <section v-if="type.type === 'webhookTrigger' || type.type === 'formTrigger'" class="settings-addresses" data-addresses>
            <h3 class="settings-addresses-title">{{ t("Addresses") }}</h3>
            <p v-if="!hookAddresses.length" class="hint">{{ t("Fill in the path first.") }}</p>
            <div v-for="row in hookAddresses" :key="row.kind" class="settings-address" :data-address="row.kind">
              <span class="settings-address-kind">{{ t(ADDRESS_LABELS[row.kind]) }}
                <span v-if="row.off" class="badge">{{ t("Off") }}</span></span>
              <span class="settings-address-line">
                <input class="settings-address-url" :value="row.url" readonly :aria-label="t(ADDRESS_LABELS[row.kind])">
                <button type="button" class="btn small" :data-copy="row.kind" @click="copy(row, $event)">
                  {{ copied === row.kind ? t("Copied.") : t("Copy") }}</button>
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
          <JiraHook v-if="type.type === 'jiraTrigger' && workflow" :node="node" :type="type" :workflow="workflow"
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
          <div v-show="tab === 'settings'" id="step-panel-settings" role="tabpanel" aria-labelledby="step-tab-settings"
               data-step-panel="settings">
          <!-- turned off (the owner, 4. 12.): here too, for a keyboard (review minor 8); never a start step -->
          <label v-if="hasSettings" class="check-line settings-off">
            <input type="checkbox" data-setting-off :checked="settings.disabled === true" :disabled="locked"
                   @change="emit('setting', { name: 'disabled', value: $event.target.checked ? true : null })">
            <span>{{ t("Turned off: a run passes its items on without running this step") }}</span></label>
          <fieldset v-if="hasSettings" class="settings-failure" data-failure>
            <legend>{{ t("When an item fails") }}</legend>
            <!-- A step of the whole input fails as one: the run stops (review of plan 18, M3). -->
            <p v-if="wholeBatch" class="settings-note" data-batch-note>{{ t("This step takes all its items at once: when it fails, the run stops.") }}</p>
            <div v-else class="field settings-field">
              <label for="setting-on-error">{{ t("On error") }}</label>
              <select id="setting-on-error" :value="settings.on_error || 'stop'" :disabled="locked"
                      @change="emit('setting', { name: 'on_error', value: $event.target.value === 'stop' ? null : $event.target.value })">
                <option value="stop">{{ t("Stop the run") }}</option>
                <option value="continue">{{ t("Go on with the item as it came") }}</option>
                <!-- stored through the API: the editor does not offer it yet, but says it -->
                <option v-if="settings.on_error === 'error_output'" value="error_output">{{ t("Send it to the output Error") }}</option>
              </select>
              <p v-for="message in problemsOf('on_error')" :key="message" class="settings-problem" role="alert">{{ message }}</p>
            </div>
            <div class="settings-row">
              <span class="field settings-field"><label for="setting-retry">{{ t("Retries") }}</label>
                <input id="setting-retry" type="number" min="0" max="5" :value="retry.max || 0" :readonly="locked"
                       @change="setRetry('max', $event.target.value)"></span>
              <span class="field settings-field"><label for="setting-wait">{{ t("Seconds between them") }}</label>
                <input id="setting-wait" type="number" min="1" max="60" :value="retry.wait_seconds || 1"
                       :readonly="locked || !retry.max" @change="setRetry('wait_seconds', $event.target.value)"></span>
            </div>
            <p v-for="message in problemsOf('retry')" :key="message" class="settings-problem" role="alert">{{ message }}</p>
          </fieldset>
          </div>
        </section>
        <section class="settings-pane settings-data" aria-labelledby="settings-output-title">
          <h3 id="settings-output-title">{{ t("Output") }}<span v-if="ran || mode === 'run' || pinned" class="settings-state"
              :class="`state-${ended.kind}`" data-step-state><span aria-hidden="true">{{ MARKS[ended.kind] }}</span> {{ ended.text }}</span></h3>
          <p v-if="pinned" class="settings-note" data-pinned>{{ t("Pinned: runs from the editor take this output and do not run the step, until you unpin it or save.") }}
            <button type="button" class="btn small" data-unpin @click="emit('unpin')">{{ t("Unpin") }}</button></p>
          <p v-else-if="!locked" class="settings-note">
            <button v-if="ran" type="button" class="btn small" data-pin @click="emit('pin')">{{ t("Pin this output") }}</button>
            <!-- not run in the editor: the workflow's newest run that gave its whole output (plan 75) -->
            <button v-else type="button" class="btn small" data-pin-last @click="emit('pin-last')">{{
              t("Pin the last run's output") }}</button>
            <button type="button" class="btn small" data-pin-type :aria-expanded="typing ? 'true' : 'false'"
                    @click="typing = !typing">{{ t("Type data to pin") }}</button></p>
          <div v-if="typing && !pinned && !locked" class="pin-typed" data-pin-typed>
            <label class="field settings-field"><span>{{ t("Items as JSON: a list of objects, or one object") }}</span>
              <textarea v-model="typedText" rows="6" spellcheck="false" placeholder='[{"order": 7}]'></textarea></label>
            <p v-if="typedProblem" class="settings-problem" role="alert">{{ typedProblem }}</p>
            <p class="settings-note"><button type="button" class="btn small primary" data-pin-typed-save
                    @click="emit('pin-typed', typedText, (problem) => { typedProblem = problem; if (!problem) typing = false; })">{{ t("Pin") }}</button>
              <button type="button" class="btn small ghost" @click="typing = false">{{ t("Cancel") }}</button></p>
          </div>
          <div v-if="pinned" class="step-data" data-pinned-output>
            <ItemsView v-for="(items, name) in pinnedOutputs" :key="name"
                       :title="Object.keys(pinnedOutputs).length > 1 ? ((type.output_labels || {})[name] || name) : ''"
                       :items="items" :count="items.length" :shown="items.length" :files="files" />
          </div>
          <StepData v-else-if="ran" :key="`out-${run.id}-${run.status}-${run.steps.length}`" :run="run.id" :node="node.id"
                    :steps="run.steps" :files="files" compact part="output" />
          <p v-else class="settings-note">{{ notRun }}</p>
        </section>
      </div>
    </div>
    <template v-for="side in ['before', 'after']" :key="side">
      <div v-if="stepsOn(side).length" class="step-nav" :class="`step-nav-${side}`">
        <button type="button" class="btn icon step-nav-button" :data-step-nav="side"
                :aria-expanded="stepsOn(side).length > 1 ? choosing === side : null"
                :aria-label="sideLabel(side)" :title="sideTitle(side)"
                @click="stepTo(side)">{{ side === "before" ? "‹" : "›" }}</button>
        <ul v-if="choosing === side" class="step-nav-list" :data-step-nav-list="side">
          <li v-for="one in stepsOn(side)" :key="one.id">
            <button type="button" class="btn ghost small" :data-step-nav-to="one.id" @click="goTo(one.id, side)">{{ one.name }}</button></li>
        </ul>
      </div>
    </template>
    <NewCredential v-if="creating" :workflow="workflow" :types="creating.types" @made="madeCredential"
                 @close="backToSlot(creating.name)" />
</div>
</template>
