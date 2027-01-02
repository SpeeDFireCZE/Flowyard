<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The editor (design of the editor, E2): the bar (back, name, project, environments, tools), the
     canvas and the store of steps. A click on the empty canvas opens the store there; a click on a
     step of the store adds it at that point, a step dragged from it lands where it is let go. Steps
     move by dragging and connect from an output dot to an input dot; Delete removes what is
     selected (never while one types in a field); Ctrl+Z and Ctrl+Shift+Z undo and redo. Steps are copied, cut and
     pasted, put in from a file and taken out to one (pasting.js), packed into packages (packages.js) and given sticky
     notes (notes.js). Unsaved changes are kept for the person on the server as a draft (keeper.js): the bar says when
     they are not, and leaving asks only then. Read only: no store, no changes. Two tabs, kept in the address
     (run/address.js; plan 16): Editor, and Runs - the list of the workflow's runs and the canvas of
     the chosen one, a click on its step opening the step's window with that run's data. -->
<script setup>
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { api, runs, webhookTests } from "./api.js";
import BarMenu from "./BarMenu.vue";
import StartChoice from "./StartChoice.vue";
import { Canvas } from "./canvas/index.js";
import { copyOf } from "./exact.js";
import * as graphs from "./graph.js";
import * as packs from "./packages.js";
import * as pasting from "./pasting.js";
import * as customUpdates from "./customUpdates.js";
import { diff, merge, nothingIn, notTaken } from "./changes.js";
import ChangesPanel from "./changes/ChangesPanel.vue";
import VersionsPanel from "./changes/VersionsPanel.vue";
import SaveDialog from "./changes/SaveDialog.vue";
import WithoutCredentials from "./changes/WithoutCredentials.vue";
import NoteWindow from "./notes/NoteWindow.vue";
import * as notes from "./notes.js";
import { MAX_NOTE, notesOf } from "./versionNotes.js";
import { focusAfter, focusBack } from "./focusBack.js";
import { createKeeper, guardLeaving } from "./keeper.js";
import Icon from "./canvas/Icon.vue";
import ApprovalAnswer from "./run/ApprovalAnswer.vue";
import { FIT, MINUS, PLAY, PLUS, REDO, STOP, TIDY, UNDO } from "./canvas/icons.js";
import { changedPins, filesOf, pinOf, renewed, typedPin, withPins } from "./run/pinning.js";
import { NOTHING_SAID, byStep, interpret, onlyTheSaves, problemsOf, saidOf, whyRefused } from "./saving.js";
import SettingsWindow from "./settings/SettingsWindow.vue";
import StepStore from "./store/StepStore.vue";
import { LOOK_AGAIN } from "./run/feed.js";
import { goesOn, runStatus } from "./run/history.js";
import { startsFor } from "./run/reach.js";
import { useNeighbour } from "./settings/stepNav.js";
import { unkeptOf } from "./settings/unkept.js";
import { addressesOf, isCalled } from "./settings/webhook.js";
import { locationOfTab, tabFromLocation } from "./run/address.js";
import RunCanvas from "./run/RunCanvas.vue";
import RunsList from "./run/RunsList.vue";
import { tidy } from "./tidy.js";
import { missingLabels, nextUnfinished, unfinishedOrder } from "./unfinished.js";
import { changedSince, fromRun, labelled } from "./run/overlay.js";
import { t, tn } from "./texts.js";
import * as stepsFiles from "./stepsFile.js";
import { roomUnder } from "./placing.js";
import { when } from "./when.js";

const props = defineProps({
  workflow: { type: String, required: true },
  readOnly: { type: Boolean, default: false },
  name: { type: String, default: "" },
  project: { type: String, default: "" },
  projectHref: { type: String, default: "" },
  back: { type: String, default: "" },
  preview: { type: Boolean, default: false },
  editorHref: { type: String, default: "" },
  mayRun: { type: Boolean, default: false }, // a runner and up: Run (design of runs, B3)
  origin: { type: String, default: "" }, // the instance's public address (a Webhook step's addresses; plan 18)
  embed: { type: Boolean, default: false }, // only the tab Runs, framed in the workflow's page (plan 28c)
});
// A saved version opened read-only (plan 30: /workflows/<id>/editor?version=<n>): the canvas and each step's window
// show it, Back to the editor opens the newest again.
const viewing = Number(new URLSearchParams(window.location.search).get("version")) || null;
// Read only: the canvas and the windows offer no change then; what comes from elsewhere (a key, a paste, a click on the
// empty canvas) asks this.
const locked = props.readOnly || viewing !== null;
const DRAG_TYPE = "application/x-flowyard-step";
const state = ref("loading");
const types = ref([]);
const loaded = ref({ uat: null, production: null, uatOn: false, productionOn: false, authorGone: [] });
const tick = ref(0);
const store = ref(null); // Steps, while they are open: {at: where they were opened, link: the connection let go there}
const selection = ref({ nodes: [], edges: [] });
const canvas = ref(null);
const openStep = ref(null); // the id of the step whose settings window is open
const { arrivedBy, goNeighbour } = useNeighbour(openStep);
const said = ref(NOTHING_SAID); // what the last save said of the content it sent (saving.js)
// What the content misses as it is built (plan 57), and what in it is odd though a save takes it: the server's check
// shortly after each change; the newest wins.
const checked = ref(byStep([]));
const odd = ref(byStep([]));
let checkTimer = null;
let checkNumber = 0;
// A press on its way: what the check says comes into the bar, and nothing there moves away from under the pointer (the
// release hit something else, and nothing happened).
const press = { over: Promise.resolve(), end: () => {} };
function checkSoon() {
  if (props.preview) return;
  window.clearTimeout(checkTimer);
  checkTimer = window.setTimeout(async () => {
    const mine = ++checkNumber;
    const asked = graphs.now(graph).content;
    const answer = await api.check(props.workflow, graph.definition);
    await press.over;
    if (mine !== checkNumber || answer.status !== 200) return;
    checked.value = byStep(answer.body.problems);
    odd.value = byStep(answer.body.warnings);
    if (asked === said.value.content) said.value = onlyTheSaves(said.value, checked.value);
  }, 600);
}
const status = ref("");
const busy = ref(false);
const changesView = ref(null); // what Changes shows (ChangesPanel.vue), with the definitions compared: {theirs, base}
const mergedMarks = ref({}); // the copies of the last merge, marked as added
// A newer version of a custom step (plan 60): offered, never switched alone; the steps updated are marked until saved.
const updatedMarks = ref({});
const notNow = ref(0);  // Not now changed what is hidden
const updateOffers = computed(() => {
  notNow.value;  // read: Not now asks for the offers again
  if (!tick.value || locked || props.preview) return [];
  return customUpdates.offers(graph, typeMap.value).filter((offer) => !customUpdates.hidden(props.workflow, offer.type));
});

function updateStep(offer) {
  const lost = customUpdates.update(graph, offer, typeMap.value);
  updatedMarks.value = { ...updatedMarks.value, ...Object.fromEntries(offer.nodeIds.map((id) => [id, offer.type])) };
  changed();
  status.value = [t("{name} is on version {version} now: check its settings, then save.", { name: offer.name,
    version: offer.to }), lost.length && t("Not carried over: {fields}.", { fields: lost.join(", ") })].filter(Boolean).join(" ");
}

function updateLater(offer) {
  customUpdates.hide(props.workflow, offer.type);
  notNow.value += 1;
}
const lastRun = ref(null); // the run Run started last, as the API reads it (design of runs, B7)
// Several starts, one to choose: {starts} of Run, {starts, step, stopBefore} of Run to this step; `inWindow`: asked for in a step's window (plan 99)
const startChoice = ref(null);
// The tab, Editor or Runs, and the run chosen in it, kept in the address (plan 16, Task 4).
const where = ref(tabFromLocation(window.location));
const runsList = ref(null);
const newestRun = ref(null); // the list's newest run, chosen when the tab Runs opens without one (review I3)
let runTimer = null;
// The person's unsaved changes kept as a draft (the owner, 7. 12.): the keeper with what it says, and the bar that says
// a draft came back.
const PAGE = graphs.newId();  // this open page among a person's others (flowyard/workflow_drafts.py)
let keeper = null;
const keeping = ref({ name: "kept" });
const unread = ref(false);  // the draft could not be read: nothing is kept until it was
const unsaved = ref(false);  // the content is not what is saved
const newestVersion = ref(1);  // the newest version this page knows
const draftBack = ref(null);  // {at, newer: a version saved meanwhile, or null}
const saving = ref(null);  // the save asked for: {target, same, title, note, asked}
const without = ref(null);  // a save that waits for a yes to go without some credentials: {target, named, items}
let graph = null;  // the content with the version it stands on (graph.js)

// no object's own names among them: a step pasted with the type "constructor" stopped the page
const typeMap = computed(() => Object.assign(Object.create(null),
  Object.fromEntries(types.value.map((type) => [type.type, type]))));
// The graph changes in place (graph.js); after each change (tick) the canvas gets a fresh copy, so
// what it draws follows.
const definition = computed(() => {
  if (!tick.value) return { nodes: [], edges: [] };
  const { nodes, edges } = graph.definition;
  return { ...graph.definition, nodes: nodes.map((node) => ({ ...node })), edges: edges.map((edge) => ({ ...edge })) };
});
const pills = computed(() => {
  const found = [];
  if (loaded.value.uat) {
    found.push({ kind: "uat", on: loaded.value.uatOn, text: t("UAT v{number}", { number: loaded.value.uat }) });
  }
  if (loaded.value.production) {
    found.push({ kind: "production", on: loaded.value.productionOn,
      text: t("Production v{number}", { number: loaded.value.production }) });
  } else {
    found.push({ kind: "none", on: true, text: t("Production: not deployed") });
  }
  return found;
});

function drawAgain() {
  tick.value += 1;
  unsaved.value = graphs.isDirty(graph);
}
function changed(done = true) {
  if (done) drawAgain();
}

// Sticky notes (plan 62; the owner, 8. 12.): the editor's menu adds, edits and removes them; a free one is dragged.
const noting = ref(null);  // {note, step, at} while a note's window is open
function onMenuAction({ action, step, note, at }) {
  if (action === "add-note") noting.value = { note: null, step: step || "", at };
  else if (action === "edit-note") noting.value = { note: notes.findNote(graph, note), at };
  else if (action === "remove-note") changed(notes.removeNote(graph, note));
  else if (action === "pack") packSteps(selection.value.nodes.includes(step) ? selection.value.nodes : [step]);
}
function saveNote(found) {
  const { note } = noting.value;
  const made = note ? notes.updateNote(graph, note.id, found) : notes.addNote(graph, found) !== null;
  if (!note && !made) {
    noting.value.refused = t("A workflow has at most {count} notes.", { count: graphs.MAX_NOTES });  // what was written stays
    return;
  }
  noting.value = null;
  changed(made);
}
function removeNoting() {
  changed(notes.removeNote(graph, noting.value.note.id));
  noting.value = null;
}

// `link`: a connection let go on the canvas there (FlowView): the step chosen comes connected to it.
// Another click on the empty canvas closes Steps again (the owner, 4. 12.); a connection let go opens it anew.
function openStore(at, link = null) {
  if (locked) return;
  store.value = store.value && !link ? null : { at, link };
}

// A choice on the canvas; Steps closes for it (the owner, 7. 12.: a paste then went into the search of Steps).
function choose(chosen) {
  selection.value = chosen;
  if (chosen.nodes.length) store.value = null;
}

// The steps and connections chosen removed. A package chosen whole goes whole (the owner, 7. 12.), asked first when Run
// package steps not chosen call it.
function removeChosen() {
  const ids = selection.value.nodes;
  const whole = packs.wholeIn(graph, ids);
  const steps = whole.reduce((sum, id) => sum + packs.members(graph, id).length, 0);
  const calling = whole.flatMap((id) => packs.callers(graph, id)).filter((id) => !ids.includes(id));
  if (calling.length && !window.confirm(
    tn("Delete the package with its {count} steps and the Run package steps that call it?", steps))) return;
  changed(packs.removeChosen(graph, selection.value));
  selection.value = { nodes: [], edges: [] };
}

const full = () => t(graphs.TOO_MANY, graphs.LIMITS);

// A step added at a point is centred on it.
function addStep(type, position = null) {
  const { at = null, link = null } = store.value || {};
  const point = position || at || canvas.value.centre();
  // added from a package's step or in its frame: in it, connected
  const into = packs.packageFor(graph, point, link, type, canvas.value.sizeOf, canvas.value.headOf);
  const node = graphs.addNode(graph, type, { x: point.x - graphs.STEP_SIZE.width / 2, y: point.y - graphs.STEP_SIZE.height / 2 },
    { link, types: typeMap.value, into });
  if (!node) {
    status.value = full();
    return;
  }
  store.value = null;
  changed();
  openStep.value = node.id; // a step added opens its settings
}

const openNode = computed(() => definition.value.nodes.find((node) => node.id === openStep.value) || null);
// The texts in the steps' fields that are no value yet (a JSON with a mistake): in no definition, so nothing is saved or
// run past them.
const mistyped = computed(() => byStep(unkeptOf(definition.value.nodes, typeMap.value)));
function stopsAtMistyped() {
  const [first] = Object.keys(mistyped.value.steps);
  if (!first) return false;
  status.value = t("A field holds a text that is no valid JSON. Mend it first: it is in no version and no run.");
  openStep.value = first;
  return true;
}
// Each step's problems (saving.problemsOf), and their sentences for its mark on the canvas.
const problems = computed(() => Object.fromEntries(definition.value.nodes
  .map((node) => [node.id, problemsOf(node, said.value, mistyped.value, checked.value, odd.value)]).filter(([, all]) => all.length)));
const warnings = computed(() => Object.fromEntries(Object.entries(problems.value)
  .map(([id, all]) => [id, [...new Set(all.map((item) => item.message))].join(" ")])));
// The label of a step that misses something (plan 57): its fields' and credentials' own labels.
const missing = computed(() => Object.fromEntries(definition.value.nodes
  .filter((node) => (checked.value.steps[node.id] || []).length)
  .map((node) => [node.id, missingLabels(checked.value.steps[node.id], typeMap.value[node.type]).join(", ")])));
const unfinished = computed(() => unfinishedOrder(definition.value.nodes, { ...checked.value.steps, ...mistyped.value.steps }));
let shownUnfinished = null;
function showNextUnfinished() {
  shownUnfinished = nextUnfinished(unfinished.value, shownUnfinished);
  if (shownUnfinished) reveal(shownUnfinished);
}

// A step shown and chosen; one in a folded package once it is unfolded.
async function reveal(id) {
  await canvas.value?.show(id);
  await canvas.value?.select({ nodes: [id] });
}

// A step removed from its bar (the owner, 4. 12.) or its window: one change, as Delete; Undo takes it back.
function removeStep(id) {
  changed(graphs.remove(graph, { nodes: [id] }));
  if (openStep.value === id) openStep.value = null;
}

// The newest version this page knows, and what it holds: what "unsaved" is measured by.
function knowNewest(number, content) {
  newestVersion.value = number;
  if (content) graphs.savedIs(graph, content);
  draftBack.value = null;
}

// The words given to a version, kept until a save took them: a refused one threw them away.
const typedNames = { uat: {}, production: {} };

async function save(target, named, again = false) {
  if (busy.value) return;
  busy.value = true;
  status.value = "";
  // the draft on its way lands before the save, and the save ends the one this page keeps: none that it could not read
  const page = { name: PAGE, revision: 0, knows: null, ...(await keeper?.hold()) };
  let saved = false;
  try {
    const sent = graphs.now(graph);
    const answer = await api.save(props.workflow, { target, base_version: graph.base, definition: graph.definition,
      ...named, page });
    const result = interpret(answer.status, answer.body);
    saved = Boolean(result.ok);
    if (result.ok) {
      typedNames[target] = {};
      graphs.markSaved(graph, sent, result.version);
      knowNewest(result.version);
      mergedMarks.value = {};
      updatedMarks.value = {};  // saved: the updated steps are as any
      // the environments as the server has them: one turned off by hand stays off
      loaded.value = { ...loaded.value, [target]: result.version, uatOn: result.uatOn, productionOn: result.productionOn,
        // saved by somebody who is there: this environment asks for no new author any more (plan 82)
        authorGone: loaded.value.authorGone.filter((one) => one !== target) };
      said.value = saidOf(result.warnings, sent.content);
      pins.value = {};  // the server dropped them: pins are for trying out (the owner, 11. 12. 2026)
      const on = target === "uat" ? result.uatOn : result.productionOn;
      status.value = [target === "uat" ? t("Saved to UAT as version {number}.", { number: result.version })
        : t("Saved to production as version {number}.", { number: result.version }),
      on ? "" : t("It stays turned off there: turn it on in the workflow's page."), ...said.value.workflow].filter(Boolean).join(" ");
    } else if (result.problems) {
      said.value = saidOf(result.problems, sent.content);
      const [first] = Object.keys(said.value.steps);
      status.value = [first ? t("It cannot be saved there: see the marked steps.") : t("It cannot be saved there."),
        ...said.value.workflow].join(" ");
      if (first) {
        leaveField();  // what is typed on meanwhile, in the window that goes
        openStep.value = first;
      }
    } else if (result.credentials) {
      said.value = saidOf(result.credentials, sent.content);
      without.value = { target, named, items: result.credentials.map((one) => ({ ...one,
        step: graphs.findNode(graph, one.node_id)?.name ?? "?" })) };
    } else if (result.conflict) {
      if (await onConflict(result.conflict) && !again) {
        busy.value = false;
        await save(target, named, true);
      }
    } else if (answer.status === 0) {
      status.value = t("No answer came from the server: the version may be saved, or not. Save again.");
    } else {
      status.value = t("Not saved: {why}", { why: whyRefused(answer.status, answer.body) });
    }
  } finally {
    busy.value = false;
    keeper?.release(saved);
    drawAgain();
  }
}

function openEditor() {
  window.location.assign(props.editorHref);
}

// --- Run (design of runs, B3, B7): the editor's content, in UAT ------------------------------------
const triggers = computed(() => definition.value.nodes.filter((node) => typeMap.value[node.type]?.group === "trigger"));
// The last run on the canvas: what ran, what was taken from the run before (↺), and what changed since
// it (its data no longer hold; plan 19, Task 3).
const runLayer = computed(() => {
  if (!lastRun.value) return null;
  const layer = fromRun(lastRun.value);
  for (const id of changedSince(lastRun.value, definition.value)) {
    if (layer.nodes[id]) layer.nodes[id] = { ...layer.nodes[id], status: "changed" };
  }
  return labelled(layer);
});
// The address of Open the run, which stands beside what the run said last; "" where there is none: a debug run is in no list, but one that waits for an
// answer can be stopped on its page.
const runHref = computed(() => {
  const run = lastRun.value;
  if (!run || status.value !== runSaid.value || (run.debug && run.status !== "waiting")) return "";
  return locationOfTab(props.workflow, { tab: "runs", run: run.id });
});

// A field typed into but not left yet makes its change now (review of plan 09, I2). `stays`: it keeps the keyboard, the page
// is only hidden: after a look at another tab letters and pastes went nowhere (audit of 24. 12. 2026).
function leaveField(stays = false) {
  const field = document.activeElement;
  if (!(field instanceof HTMLElement) || field === document.body) return;
  if (!stays) field.blur();
  else if (field.matches("textarea, input:not([type=checkbox]):not([type=radio]):not([type=file])")) {
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }
}

// What the other tab left: no window, no store, nothing selected that the canvas no longer shows
// (review of plan 16, I5, M14: Delete would remove a step selected before the switch).
function leaveTab() {
  leaveField();  // the browser's Back too
  store.value = null;
  openStep.value = null;
  selection.value = { nodes: [], edges: [] };
}

function goTab(tab, run = null, replace = false) {
  if (props.embed) tab = "runs"; // framed in the workflow's page: never the tab Editor there (plan 28c)
  leaveTab();
  where.value = { tab, run: tab === "runs" && run === null ? newestRun.value : run };
  const address = locationOfTab(props.workflow, where.value, props.embed);
  if (address !== window.location.pathname + window.location.search) {
    // framed, each run looked at was a step of the history of the page around it
    window.history[replace || props.embed ? "replaceState" : "pushState"]({}, "", address);
  }
}

function onPopState() {
  leaveTab();
  const found = tabFromLocation(window.location);
  if (found.tab === "runs" && found.run === null && newestRun.value !== null) goTab("runs", newestRun.value, true);
  else where.value = found;
}

// A word of the address, taken out of it: a reload says or starts nothing again.
function takeFromAddress(name) {
  const query = new URLSearchParams(window.location.search);
  const word = query.get(name);
  if (!word) return null;
  query.delete(name);
  const rest = query.toString();
  window.history.replaceState(window.history.state, "", window.location.pathname + (rest ? `?${rest}` : ""));
  return word;
}

// Run or Cancel on a page leads to a run's address with ?saved=<code> (web/runs.py): its message in the status (plan 16,
// Task 5). The workflow's page, which shows the preview, reads its own (review of plan 16, M17).
const SAVED = { run_started: "Run started.", run_canceled: "Run stopped.", run_stopping: "The run is stopping.", run_ended: "The run had already ended." };
function sayWhatWasSaved() {
  const code = props.preview ? null : takeFromAddress("saved");
  if (SAVED[code]) status.value = t(SAVED[code]);
}

// The tab Runs without a run: the newest one, once the list knows it (no new place in the history).
function onRunsLoaded({ newest, filtered }) {
  if (!filtered || newestRun.value === null) newestRun.value = newest;
  if (where.value.tab === "runs" && where.value.run === null && newest !== null) goTab("runs", newest, true);
}

// `quiet`: the run the editor found when it opened (plan 26): its data shown, the status line left alone. A look that
// failed is taken again; one at a run no longer followed changes nothing. `runSaid`: what it said last (Open the run
// stands beside that, not beside "Saved to UAT").
let followed = null;
const runSaid = ref("");
async function follow(id, quiet = false) {
  window.clearTimeout(runTimer);
  followed = id;
  const { run, isGone } = await runs.look(id);
  if (followed !== id) return;
  if (isGone) { // deleted, or a newer debug run of another tab took its place: Run was Stop until the page was loaded again
    [followed, lastRun.value] = [null, null];
    if (!quiet) status.value = whyRefused(404);
    await findLastRun();
    return;
  }
  if (run) lastRun.value = run;
  if (!quiet) status.value = runSaid.value = run ? runStatus(run) : t("The run could not be read: trying again.");
  const pause = run ? LOOK_AGAIN[run.status] : 5000;
  if (pause) runTimer = window.setTimeout(() => follow(id, quiet), pause);
  else renewPins(run);
}

// After a run that took the pins, they take its copies of their data (review of plan 30, I4).
async function renewPins(run) {
  const ids = Object.keys(pins.value).filter((id) => run.steps.some((step) => step.node_id === id && step.reused));
  if (!ids.length) return;
  const records = Object.fromEntries(await Promise.all(ids.map((id) => runs.step(run.id, id).then(
    (record) => [id, record], () => [id, null]))));
  const before = pins.value;
  const next = renewed(before, records);
  pins.value = Object.fromEntries(Object.entries(next).filter(([id]) => id in pins.value));
  // Kept on the server too: the run they came from goes with the next debug run, its files with it, and after a
  // reload the editor would send pins whose files are gone (review of plans 51-54, I1).
  const refused = (await Promise.all(changedPins(before, pins.value).map((id) => sendPin(id, pins.value[id])))).find(Boolean);
  if (refused) status.value = refused;
}

// The editor opened: the person's newest run of its content, so debugging step by step goes on after a reload.
// Not on the workflow's page (its preview shows no run; review M8); never over a run started meanwhile (M1).
async function findLastRun() {
  if (props.preview) return;
  const found = await runs.editorRun(props.workflow);
  if (!found || followed !== null || busy.value || listening.value) return;
  followed = found.id;
  lastRun.value = found;
  if (LOOK_AGAIN[found.status]) runTimer = window.setTimeout(() => follow(found.id, true), LOOK_AGAIN[found.status]);
}

// Listening for a call of a Webhook step's test address (plan 18, Task 2): the editor's content
// waits there; a call runs it once, and the editor follows that run as it follows Run.
const listening = ref(null); // {node, until, problem: said in the step's window, stopAt, stopBefore}
let listenTimer = null;
// `stopAt`: the call runs to that step only, `stopBefore` without it. `isAgain`: it listens already, and what was said meanwhile stays.
async function listen(nodeId, { stopAt = null, stopBefore = false, isAgain = false } = {}) {
  window.clearTimeout(listenTimer);
  const request = { node_id: nodeId, definition: graph.definition, stop_at: stopAt, stop_before: stopBefore };
  const answer = await webhookTests.listen(props.workflow, withPins(request, pins.value));
  if (answer.status !== 200) {
    // the one of before would run what was here before the change (security review of 1.3.4)
    if (listening.value?.until) await webhookTests.stop(props.workflow);
    status.value = whyRefused(answer.status, answer.body);
    listening.value = { node: nodeId, until: null, problem: status.value };
    return;
  }
  if (!isAgain) status.value = "";
  listening.value = { node: nodeId, until: answer.body.expires_at, problem: "", stopAt, stopBefore };
  listenTimer = window.setTimeout(pollListening, 1000);
}
async function pollListening() {
  if (!listening.value?.until) return;
  const found = await webhookTests.state(props.workflow).catch(() => null);
  if (!found || (found.listening && !found.execution_id)) {  // no answer, or no call yet
    listenTimer = window.setTimeout(pollListening, 1000);
    return;
  }
  listening.value = null;
  if (found.execution_id) await follow(found.execution_id);
}
// What the call runs is what the editor holds, its pinned data too: an edit while listening sends it again (review of
// plan 18, M10; the two minutes start again), up to the same step, and without it when it was so (review of plan 26, I1).
let relistenTimer = null;
function listenAgainSoon() {
  if (!listening.value?.until) return;
  window.clearTimeout(relistenTimer);
  const { node } = listening.value;
  relistenTimer = window.setTimeout(() => {
    const now = listening.value;
    if (now?.until && now.node === node) listen(node, { stopAt: now.stopAt, stopBefore: now.stopBefore, isAgain: true });
  }, 600);
}
// The test address it listens on, and Copy (plan 19, Task 1).
const listeningAddress = computed(() => {
  const node = listening.value ? definition.value.nodes.find((one) => one.id === listening.value.node) : null;
  return node ? addressesOf(props.origin, node)[0]?.url || "" : "";
});
const listeningCopied = ref(false);
async function copyListening() {
  try {
    await navigator.clipboard.writeText(listeningAddress.value);
  } catch {
    window.prompt(t("Copy"), listeningAddress.value); // no clipboard (no HTTPS): the address to copy by hand
  }
  listeningCopied.value = true;
  window.setTimeout(() => (listeningCopied.value = false), 2000);
}
// Opened from Run on the workflow's page: ?listen=<step> listens at once, then leaves the address.
function listenFromAddress() {
  const step = takeFromAddress("listen");
  // a runner too: the canvas is read-only for one, Run is not (review of plan 19, I4)
  if (props.mayRun && definition.value.nodes.some((node) => node.id === step && isCalled(node.type))) listen(step);
}
async function stopListening() {
  window.clearTimeout(listenTimer);
  listening.value = null;
  await webhookTests.stop(props.workflow);
}

// Run to a step (plan 19, Task 3): from the start that leads there (the last run's when it can), taking
// the last run's data for the steps before it that did not change; a Webhook or a Form start with nothing to
// take listens, and the call runs to the step.
// `startId`: the start chosen of several. `stopBefore`: up to the step without it, Run the steps before of a step's window (plan 26).
// `inWindow`: asked for in a step's window, which then asks for the start too (plan 99).
async function runTo(step, { startId = null, stopBefore = false, inWindow = false } = {}) {
  if (busy.value || stopsAtMistyped()) return;
  const starts = startId ? triggers.value.filter((node) => node.id === startId)
    : startsFor(graph.definition, triggers.value, step, lastRun.value?.start_step);
  startChoice.value = starts.length > 1 ? { starts, step, stopBefore, inWindow } : null;  // it asks, as Run does (review of plan 19)
  if (startChoice.value) return;
  const [start] = starts;
  if (!start) {
    status.value = t("The start does not reach this step.");
    return;
  }
  const request = { definition: graph.definition, start_node_id: start.id, stop_at: step, reuse_run: lastRun.value?.id ?? null, stop_before: stopBefore };
  await begin(request, () => listen(start.id, { stopAt: step, stopBefore }));
}

// Run: the whole workflow; `startId` and `inWindow` as in runTo().
async function startRun({ startId = null, inWindow = false } = {}) {
  if (busy.value || !graph || stopsAtMistyped()) return;
  startChoice.value = !startId && triggers.value.length > 1 ? { starts: triggers.value, inWindow } : null;
  if (startChoice.value) return;
  const start = startId ? triggers.value.find((node) => node.id === startId) : triggers.value[0];
  // A Webhook or a Form waits for a call of its test address, never a made-up one (plan 19, Task 1), unless data are pinned to it.
  if (isCalled(start?.type) && !pins.value[start.id]) await listen(start.id);
  else await begin({ definition: graph.definition, start_node_id: startId });
}

// The start chosen of several: the run that was asked for begins with it. Null: none of them, and nothing runs.
function startWith(startId) {
  const choice = startChoice.value;
  startChoice.value = null;
  if (!choice || !startId) return;
  if (choice.step) runTo(choice.step, { startId, stopBefore: choice.stopBefore });
  else startRun({ startId });
}
// What a step's window asked goes with that window.
watch(openStep, () => { if (startChoice.value?.inWindow) startChoice.value = null; });

// As long as the run started here goes on, Run stops it (the owner, 30. 12.; plan 97): at first not yet, or the second press of two would.
const goesOnHere = computed(() => goesOn(lastRun.value));
const isFresh = ref(false);
watch(() => goesOnHere.value && lastRun.value.id, (id) => {
  if (!id) return;
  isFresh.value = true;
  window.setTimeout(() => { isFresh.value = false; }, 800);
});
// The button Run of the bar, and the one of a step's window, which has words of its own for the run that it begins (plan 99). `goesOn`: a press
// stops the run; `isHeld`: no press counts now.
const runButton = computed(() => {
  if (!goesOnHere.value) return { goesOn: false, isHeld: busy.value, words: t("Run") };
  const isStopping = Boolean(lastRun.value.cancel_requested);
  return { goesOn: true, isHeld: busy.value || isFresh.value || isStopping, words: isStopping ? t("Stopping…") : t("Stop") };
});
async function stopRun() {
  busy.value = true;
  const { status: code, body } = await runs.cancel(lastRun.value.id);
  busy.value = false;
  if (code === 200) await follow(body.id);
  else status.value = whyRefused(code, body);
}

// A run started as `request` says, and followed. `waitForCall`: what is done when its start has no call to take.
async function begin(request, waitForCall = null) {
  busy.value = true;  // before anything is waited for, or a second press began a second run (review of plan 99)
  if (listening.value) await stopListening();  // told to the server too: a call ran, and nobody was shown it
  const { status: code, body } = await runs.start(props.workflow, withPins(request, pins.value));
  if (code === 202) await follow(body.id);
  busy.value = false;
  if (code === 202) return;
  if (waitForCall && (body.problems || []).some((problem) => problem.field === "webhook_call")) await waitForCall();
  else status.value = whyRefused(code, body);
}

// The choice of the start is put away again by Escape or a press elsewhere.
function onPointerDown(event) {
  press.end();  // of another finger
  press.over = new Promise((done) => (press.end = done));
  if (startChoice.value && !event.target.closest?.("[data-start-choice], [data-run-button], [data-window-run]")) startChoice.value = null;
}
const saveMenu = ref(null);
// Export (plans 58 and 78): what the canvas shows as a file, all of it (an older version, unsaved changes too) or the
// chosen steps, only its structure or with the steps' settings; never a credential.
async function exportShown(structureOnly, chosen = false) {
  const content = chosen ? pasting.chosenDefinition(graph, selection.value.nodes) : graph.definition;
  const made = await stepsFiles.fileOf(props.workflow, content, { structureOnly, whole: !chosen });
  if (made.problem) status.value = made.problem;
  else stepsFiles.download(made);
}
// What a paste or a file changed on its way in, said (pasting.putIn).
function saidOfPaste(done) {
  const all = done.paths.map(({ name, path }) =>
    t("{name} is at the path {path}: another start has the one it had.", { name, path }));
  if (done.left) all.push(tn("{count} connection or field does not fit here and is left out.", done.left));
  return all.join(" ");
}
// The steps put in chosen, to move them on together.
async function chooseNew(ids) {
  changed();
  selection.value = { nodes: ids, edges: [] };
  await canvas.value?.select(selection.value);
}
const stepsFileInput = ref(null);
async function importSteps(event) {
  const file = event.target.files?.[0];
  event.target.value = "";
  if (!file) return;
  const read = await stepsFiles.readFile(file);
  if (read.problem) {
    status.value = read.problem;
    return;
  }
  const found = pasting.readSteps(read.definition, typeMap.value);
  // under the workflow's steps, never over them (the owner, 11. 12.); an empty workflow: where the canvas aims
  const done = found.problem ? found : pasting.putIn(graph, found, typeMap.value, { at: roomUnder(graph.definition, found,
    { types: typeMap.value, sizeOf: (id) => canvas.value?.sizeOf(id) }) ?? canvas.value?.aim() });
  if (done.problem) {
    status.value = t(...done.problem);
    return;
  }
  await chooseNew(done.ids);
  requestAnimationFrame(() => canvas.value?.fitView()); // the whole, the steps put in with it, once they are measured
  status.value = [t("Steps put in from the file: {count}. Their credentials are chosen again.", { count: done.ids.length }),
    saidOfPaste(done)].join(" ");
}
// A save asks for the version's name and notes first (the owner, 7. 12.): the name of the next version, the notes
// what changed against the version in that environment. The dialog is there at once, the notes when that version was
// read: a late answer turned the dialog of one environment into the other's (audit of 24. 12. 2026).
let asked = 0;
let notesRead = null;  // the notes still being read, for a save that does not wait for them
function saveFrom(target) {
  if (stopsAtMistyped()) return;
  const mine = ++asked;
  // unchanged content stays on the newest version, with the name and notes it was made with (review of 7. 12.)
  if (!graphs.isDirty(graph)) {
    saving.value = { target, same: newestVersion.value, title: "", note: "", asked: mine };
    return;
  }
  const typed = typedNames[target];
  const offered = t("Version {number}", { number: newestVersion.value + 1 });
  saving.value = { target, same: null, title: typed.title ?? offered, offered, note: typed.note ?? "", asked: mine };
  if (typed.note !== undefined) return;
  const deployed = loaded.value[target];
  const content = copyOf(graph.definition);
  // the version there could not be read: no notes rather than "Added" for every step (review of 7. 12.)
  notesRead = (deployed ? api.version(props.workflow, deployed).then((answer) => answer.definition, () => undefined)
    : Promise.resolve(null)).then((theirs) => notesOf(content, theirs));
  notesRead.then((note) => {
    if (saving.value?.asked !== mine) return;
    saving.value = { ...saving.value, note, offeredNote: note };
    notesRead = null;
  });
}

function cancelSave() {
  saving.value = null;
  notesRead = null;
  saveMenu.value?.back();
}

// After the save the focus goes back to Save, once it may take it again (it is off while saving),
// unless something the save opened (a conflict's Changes) took it.
async function saveAndBack(target, named) {
  await save(target, named);
  await nextTick();
  saveMenu.value?.back();
}

async function saveNamed(named) {
  const { target, same, offered, offeredNote } = saving.value;
  const late = notesRead;
  saving.value = null;
  notesRead = null;
  if (!same) {  // what somebody wrote is offered again when the save is refused
    typedNames[target] = { ...(named.title !== offered && { title: named.title }),
      ...(named.note !== (offeredNote ?? "").trim() && { note: named.note }) };
    if (late && !named.note) named = { ...named, note: await late };
  }
  await saveAndBack(target, named);
}

// The save asked whether to go on without the credentials the person may not use (plan 87): they are taken off their steps,
// and the version's notes say so.
async function saveWithout() {
  const { target, named, items } = without.value;
  without.value = null;
  changed(graphs.takeOffCredentials(graph, items));
  const taken = t("Credentials taken off: {names}", { names: [...new Set(items.map((one) => one.step))].join(", ") });
  await saveAndBack(target, { ...named, note: [named.note, taken].filter(Boolean).join("\n").slice(0, MAX_NOTE) });
}

function saveNothing() {
  without.value = null;
  status.value = t("Not saved: the marked steps have credentials you may not use.");
  saveMenu.value?.back();
}

// Tidy up (plan 16, Task 6): the flow laid out again, one change (one Undo), then all of it in view.
async function tidyUp() {
  if (tidy(graph, typeMap.value, canvas.value.sizeOf)) {
    changed();
    await nextTick();
    canvas.value?.fitView();
  } else {
    status.value = t("The flow is tidy already.");
  }
}

// Pinned data (plan 30): {step id: outputs}, kept with the workflow on the server (plan 53): a reload keeps them.
const pins = ref({});
const pinnedIn = ref({}); // {the id of a pinned file: the run that holds it}, as the server knows it
watch(pins, listenAgainSoon);  // the call that is waited for takes them
async function loadPins() {
  if (locked) return; // only the editor's runs take pins
  const found = await api.pins(props.workflow).catch(() => ({ pins: {}, files: {} }));
  pins.value = found.pins;
  pinnedIn.value = found.files;
}
// The address of a file shown in a step's window: in the run its pin was taken from, else in the last run; "" when it is
// in none any more.
const pinnedFiles = computed(() => filesOf(pins.value));
function fileAddress(id) {
  const run = pinnedFiles.value.has(id) ? pinnedIn.value[id] : lastRun.value?.id;
  return run ? `/workflows/${props.workflow}/runs/${run}/files/${encodeURIComponent(id)}` : "";
}
// Pins the output on the server; why it was not kept, "" when it was.
async function sendPin(nodeId, outputs, fromRun = null) {
  const { status: code, body } = await api.pin(props.workflow, nodeId, outputs, fromRun);
  if (code !== 200) return t("The pinned data could not be kept: {why}", { why: whyRefused(code, body) });
  pinnedIn.value = { ...pinnedIn.value, ...body.files };
  return "";
}
// The same, and in the editor.
async function keepPin(nodeId, outputs, fromRun = null) {
  const refused = await sendPin(nodeId, outputs, fromRun);
  if (!refused) pins.value = { ...pins.value, [nodeId]: outputs };
  status.value = refused || t("Pinned until you unpin it or save.");
  return refused;
}
async function pinStep(nodeId) {
  const run = lastRun.value.id;
  const record = await runs.step(run, nodeId).catch(() => null);
  const outputs = pinOf(record);
  if (outputs) await keepPin(nodeId, outputs, run);
  else {
    status.value = record ? t("Only a whole output of a step that succeeded pins.")
      : t("The data of the step could not be read. Try again.");
  }
}
// The step's output of the workflow's newest run that gave it whole, any environment (plan 75; the owner, 9. 12.:
// nobody types it by hand); the status says which run. Of a step that ran in the run shown, the newest other one: that one's output has a button
// of its own.
async function pinLastRun(nodeId) {
  const otherThan = lastRun.value?.steps.some((step) => step.node_id === nodeId) ? lastRun.value.id : null;
  const found = await api.lastRunOf(props.workflow, nodeId, otherThan);
  if (found.status === 200 && !found.body.run) {
    status.value = otherThan ? t("No other run has given this step's whole output.") : t("No run has given this step's whole output yet.");
    return;
  }
  const outputs = found.status === 200 ? await runs.step(found.body.run, nodeId).then(pinOf).catch(() => null) : null;
  if (!outputs) {
    status.value = t("The data of the step could not be read. Try again.");
    return;
  }
  if (!(await keepPin(nodeId, outputs, found.body.run))) {
    status.value = t("Pinned the output of run {number} of {when} until you unpin it or save.",
      { number: found.body.run, when: when(found.body.at) });
  }
}
// Data typed by hand in the step's window (plan 53): the window says a problem; a good one is pinned.
async function pinTyped(nodeId, text, reply) {
  const found = typedPin(text, typeMap.value[graphs.findNode(graph, nodeId).type].outputs);
  reply(found.problem ? t(found.problem) : await keepPin(nodeId, found.outputs));
}
async function unpinStep(nodeId) {
  const answer = await api.unpin(props.workflow, nodeId);
  if (answer.status !== 204) {
    status.value = t("The pinned data could not be removed. Try again.");
    return;
  }
  const { [nodeId]: _gone, ...rest } = pins.value;
  pins.value = rest;
}

// The words of the marks, one object for good: a new one at each render made the canvas draw its steps again from
// the definition, which put a frame being dragged back (the owner, 7. 12.: the second move of a package jumped).
const markLabels = computed(() => ({ yours: t("Your change"), pinned: t("Pinned"), updated: t("Updated: check its settings") }));
const markActions = computed(() => ({ pinned: t("Unpin") }));

const marks = computed(() => {
  const found = { ...mergedMarks.value, ...(tick.value ? customUpdates.stillUpdated(graph, updatedMarks.value) : {}) };
  for (const id of Object.keys(pins.value)) found[id] = "pinned";
  const compared = changesView.value?.found;
  for (const node of compared?.added || []) found[node.id] = "added";
  for (const change of compared?.changed || []) found[change.node.id] = "changed";
  return found;
});

// The versions in UAT and production, as the server has them (`read`: api.definition).
function showVersions(read) {
  loaded.value = { uat: read.uat_version, production: read.production_version, uatOn: read.uat_on,
    productionOn: read.production_on, authorGone: read.author_gone };
}
// As they are now: after a refused save, a merge or a discard the bar would show old ones (review of plan 09, M2).
function refreshVersions() {
  api.definition(props.workflow).then(showVersions, () => {});  // refused: the bar keeps what it had
}

// The saved versions (plan 30): compared with the editor, restored into it as an unsaved change (one Undo), and UAT
// compared with production. Each closes the panel first; a version that does not load says so.
const versionsOpen = ref(false);
async function fromVersions(work) {
  versionsOpen.value = false;
  try {
    await work();
  } catch {
    status.value = t("The version could not be loaded. Try again.");
  }
}
function compareVersion(number) {
  return fromVersions(() => openChanges(number, t("Compared with version {number}.", { number })));
}
function restoreVersion(number) {
  return fromVersions(async () => {
    const old = (await api.version(props.workflow, number)).definition;
    graphs.replace(graph, old, typeMap.value);
    changed();
    status.value = t("Version {number} is in the editor: save it to keep it.", { number });
  });
}
function compareDeployed() {
  return fromVersions(async () => {
    const [uat, production] = await Promise.all([api.version(props.workflow, loaded.value.uat),
      api.version(props.workflow, loaded.value.production)]);
    const found = diff(uat.definition, production.definition);
    changesView.value = { kind: "deployed", title: t("UAT (version {uat}) against production (version {production}).",
      { uat: loaded.value.uat, production: loaded.value.production }), number: loaded.value.production,
    uat: loaded.value.uat, theirs: production.definition, found, sections: [{ kind: "deployed", found }] };
    store.value = null;
  });
}

// The names of the packages of the version compared and of the editor's content (Changes, plan 38).
const packageNames = computed(() => Object.fromEntries([...(changesView.value?.theirs?.packages || []),
  ...(graph.definition.packages || [])].map((one) => [one.id, one.name])));

// Changes against a version: two ways (the editor and the version in production or UAT).
async function openChanges(number, title) {
  const theirs = (await api.version(props.workflow, number)).definition;
  const found = diff(graph.definition, theirs);
  changesView.value = { kind: "compare", title, number, theirs, base: theirs, found, sections: [{ kind: "compare", found }] };
  store.value = null;
  nameCredentials();
}

// The names of the credentials a change chose or took away, those the person may use (TODO: Changes left them
// out); one they may not use stays its id. Read once the panel is open: it shows ids until then.
async function nameCredentials() {
  const view = changesView.value;
  const types = new Set();
  for (const { node, credentials } of view.sections.flatMap((section) => section.found.changed)) {
    const slots = typeMap.value[node.type]?.credentials || [];
    for (const { slot } of credentials) slots.find((one) => one.name === slot)?.types.forEach((type) => types.add(type));
  }
  if (!types.size) return;
  const found = await api.usableCredentials(props.workflow, [...types]).catch(() => null);
  if (found && changesView.value === view) {
    changesView.value = { ...view, credentialNames: Object.fromEntries(found.choices.map((one) => [one.id, one.name])) };
  }
}

// Changes against the version that runs (production; without one, UAT): E6.
async function compare() {
  const number = loaded.value.production || loaded.value.uat;
  if (!number) {
    status.value = t("Nothing to compare with yet.");
    return;
  }
  await fromVersions(() => openChanges(number, loaded.value.production
    ? t("Compared with production (version {number}).", { number }) : t("Compared with UAT (version {number}).", { number })));
}

// Somebody saved a newer version meanwhile: Changes against it, with Merge and Discard (E6).
// After a refused save: my changes since the version the editor started from, and theirs in the
// newer version - so Merge copies mine only, and their removals do not come back (review I4). When the version it
// started from is gone (the upkeep deletes old ones), all that differs from the newer one. Whether nothing does: the
// newer version is this content, saved by a call whose answer was lost.
async function onConflict(conflict) {
  status.value = t("Not saved: a newer version was saved meanwhile.");
  refreshVersions();
  const start = graph.base;
  const [base, newer] = await Promise.all([start, conflict.newer].map((number) =>
    api.version(props.workflow, number).then((answer) => answer.definition, () => null)));
  if (!newer) {
    status.value = t("The version could not be loaded. Try again.");
    return false;
  }
  const mine = graph.definition;
  if (nothingIn(diff(mine, newer))) {
    graphs.standOn(graph, conflict.newer);
    return true;
  }
  const found = diff(mine, base || newer);
  changesView.value = {
    kind: "conflict", title: t("{name} saved version {number} meanwhile ({when}).", { name: conflict.savedBy || "?",
      number: conflict.newer, when: when(conflict.savedAt) }),
    number: conflict.newer, start, theirs: newer, base: base || newer, found,
    sections: base ? [{ kind: "mine", found }, { kind: "theirs", found: diff(newer, base) }] : [{ kind: "compare", found }],
  };
  store.value = null;
  nameCredentials();
  return false;
}

function mergeChanges() {
  const view = changesView.value;
  const mine = graph.definition;
  const found = diff(mine, view.base);  // as it is now: the canvas stays in use beside the panel
  const merged = merge(view.theirs, mine, found, t(" (yours)"));
  const theirsIds = new Set(view.theirs.nodes.map((node) => node.id));
  const newer = view.kind === "conflict";  // what is saved next builds on that version
  graphs.replace(graph, merged, typeMap.value, newer ? view.number : graph.base);
  if (newer) knowNewest(view.number, view.theirs);
  mergedMarks.value = Object.fromEntries(merged.nodes.filter((node) => !theirsIds.has(node.id)).map((node) => [node.id, "yours"]));
  // The panel stays, as a reminder of what the merge did not take over
  changesView.value = { kind: "merged", number: view.number, title: view.title, left: notTaken(found, mine, view.theirs) };
  status.value = t("Merged: your changes stand beside version {number}. Connect them and save.", { number: view.number });
  changed();
  refreshVersions();
}

function discardChanges() {
  const view = changesView.value;
  if (!window.confirm(t("Your changes will be lost. Load version {number}?", { number: view.number }))) return;
  graph = graphs.createGraph(view.theirs, view.number);
  knowNewest(view.number);
  changesView.value = null;
  mergedMarks.value = {};
  status.value = t("Version {number} is loaded.", { number: view.number });
  changed();
  refreshVersions();
}

function onDrop({ type, position }) {
  if (typeMap.value[type]) addStep(typeMap.value[type], position);
}

// A connection drawn that may not be says why (the server's own words: no save takes it).
function onConnect({ from, output, to, input }) {
  const reason = graphs.whyNot(graph, { from, output, to, input }, typeMap.value);
  if (reason) status.value = t(reason, graphs.LIMITS);
  changed(graphs.connect(graph, from, output, to, input, typeMap.value));
}

// Packages of steps (plan 38): Pack the selection, a frame's fold, name, move and Unpack, a step dropped in or out.
function packSteps(ids) {
  const made = packs.pack(graph, ids, typeMap.value, t("Package"));
  if (made.refused) {
    status.value = t(made.refused, graphs.LIMITS);
    return;
  }
  changed();
  if (made.across.length) {
    const names = made.across.map((id) => graphs.findNode(graph, id)?.name).filter(Boolean).join(", ");
    status.value = t("Packed. These steps read a step that is in the package now and get nothing from it: {steps}",
      { steps: names });
  }
  selection.value = { nodes: [made.runId], edges: [] };
  canvas.value?.select(selection.value);
}
// A package deleted whole, its steps and what runs it with it, once asked (the owner, 7. 12.).
function deletePackage(id) {
  const steps = packs.members(graph, id).length;
  const calling = packs.callers(graph, id).length;
  const asked = calling ? tn("Delete the package with its {count} steps and the Run package steps that call it?", steps)
    : tn("Delete the package with its {count} steps?", steps);
  if (!window.confirm(asked)) return;
  packs.deletePackage(graph, id);
  changed();
}

function unpackPackage(id) {
  let done = packs.unpack(graph, id);
  if (!done.done && window.confirm(tn("{count} Run package steps call this package. Unpack and delete them?",
    done.callers))) done = packs.unpack(graph, id, { drop: true });
  if (done.done) changed();
}
function renamePackage({ id, name }) {
  const problem = packs.renamePackage(graph, id, name);
  if (problem) status.value = t(problem);
  else changed();
}
function newPackage() {
  const at = store.value.at || canvas.value.centre();
  store.value = null;
  if (packs.newPackage(graph, at, typeMap.value, t("Package"))) changed();
  else status.value = full();
}
// A step dropped into a frame, or out of one, in the move's own step of undo; one no package holds says why it stays out.
function onNodePackage({ id, packageId }) {
  const refused = packageId && packs.whyNotInside(typeMap.value[graphs.findNode(graph, id)?.type]);
  if (refused) status.value = t(refused);
  changed(packs.joinPackage(graph, id, packageId, typeMap.value));
}

function typing(target) {
  return target instanceof HTMLElement && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
}

// Delete and Backspace remove steps only from the canvas: not while a window or panel is open, and
// not with the focus anywhere else (a button, a field, the bar); review of plan 09, I1.
function onCanvas(target) {
  return target === document.body || (target instanceof Element && Boolean(target.closest(".editor-canvas")));
}
const panelOpen = () => Boolean(openNode.value || store.value || changesView.value);

let removedByToolbar = null; // { key, depth }: an undo of just that brings it back selected (review M1)

// Delete in the toolbar at a connection (design of the editor, E7)
function removeConnection(key) {
  changed(graphs.remove(graph, { edges: [key] }));
  selection.value = { nodes: [], edges: [] };
  removedByToolbar = { key, depth: graph.past.length };
}

function undo() {
  const done = graphs.undo(graph);
  changed(done);
  const removed = removedByToolbar;
  removedByToolbar = null;
  if (done && removed && graph.past.length === removed.depth - 1) {
    selection.value = { nodes: [], edges: [removed.key] };
    canvas.value?.select(selection.value);
  }
}

function onKey(event) {
  // a dialog or the editor's menu has the keys: nothing on the canvas behind it (review of plan 62)
  if (document.querySelector("dialog[open]") || event.target?.closest?.("[data-editor-menu]")) return;
  if (props.preview || where.value.tab !== "edit") return;
  if (event.key === "Escape") {
    if (startChoice.value) {
      event.preventDefault();  // for it alone, not for the step's window behind it
      startChoice.value = null;
    } else if (store.value) store.value = null;
    else if (!openStep.value && !changesView.value && selection.value.nodes.length) {
      selection.value = { nodes: [], edges: [] }; // the bar over the step goes with it (plan 19)
      canvas.value?.select(selection.value);
    }
    return;
  }
  if (typing(event.target) || locked || !graph) return;
  const mod = event.ctrlKey || event.metaKey;
  if ((event.key === "Delete" || event.key === "Backspace") && !panelOpen() && onCanvas(event.target)
      && (selection.value.nodes.length || selection.value.edges.length)) {
    event.preventDefault();
    removeChosen();
    canvas.value?.focus();  // what had it is gone
  } else if (mod && event.key.toLowerCase() === "z") {
    event.preventDefault();
    if (event.shiftKey) changed(graphs.redo(graph));
    else undo();
  } else if (mod && event.key.toLowerCase() === "y") {
    event.preventDefault();
    changed(graphs.redo(graph));
  }
}

// Copy, cut and paste of steps (TODO, 3. 12.): the clipboard's own events, which need no permission; only on the
// canvas (a field copies its text as ever) and with no window or panel open.
function clipboardHere(event) {
  return !props.preview && where.value.tab === "edit" && graph && !typing(event.target) && onCanvas(event.target)
    && !panelOpen();
}

function onCopy(event) {
  if (!clipboardHere(event) || !selection.value.nodes.length) return;
  event.preventDefault();
  event.clipboardData.setData("text/plain",
    JSON.stringify(pasting.copySteps(graph, selection.value.nodes, window.location.origin)));
  if (event.type === "cut" && !locked) removeChosen();
}

function onPaste(event) {
  if (!clipboardHere(event) || locked) return;
  const copied = pasting.copiedIn(event.clipboardData?.getData("text/plain") || "");
  if (!copied) return;  // no steps: nothing of the editor's
  event.preventDefault();
  const found = pasting.readSteps(copied, typeMap.value);
  const done = found.problem ? found : pasting.putIn(graph, found, typeMap.value, { origin: window.location.origin,
    at: canvas.value?.aim() });  // where the mouse is on the canvas, else its middle (7. 12.)
  status.value = done.problem ? t(...done.problem) : saidOfPaste(done);
  if (!done.problem) chooseNew(done.ids);
}

// The draft kept for the person, back (the owner, 7. 12.), unless it is what is saved; from then on what is unsaved is
// kept. Until the draft was read nothing is: it would be written over.
async function keepUnsaved() {
  const found = await api.readDraft(props.workflow).catch(() => null);
  unread.value = !found;
  if (!found) {
    window.setTimeout(keepUnsaved, 5000);
    return;
  }
  const { draft } = found;
  const untouched = !graphs.isDirty(graph);  // changed before it was read: the draft is another one, as another window's
  if (draft && untouched && JSON.stringify(draft.definition) !== JSON.stringify(graphs.savedDefinition(graph))) {
    graphs.openDraft(graph, draft.definition, draft.base_version, typeMap.value);
    // a version saved meanwhile (here too, while the draft could not be read): a save offers the merge (E6)
    draftBack.value = { at: draft.updated_at, newer: draft.base_version !== newestVersion.value ? newestVersion.value : null };
  }
  keeper = createKeeper({ delay: 1200, knows: draft && untouched ? draft.revision : null,
    read: () => (graphs.isDirty(graph) ? { base_version: graph.base, definition: graph.definition } : null),
    keep: (work, page) => sendDraft({ data: work, page }), drop: (page) => sendDraft({ data: null, page }),
    onState: (now) => (keeping.value = now) });
  drawAgain();
}
// The person's unsaved work to the server, or word that there is none any more.
function sendDraft({ data, page }, leaving = false) {
  const from = { name: PAGE, ...page };
  return data ? api.keepDraft(props.workflow, { ...data, page: from }, leaving) : api.discardDraft(props.workflow, from, leaving);
}
const notKept = computed(() => (keeping.value.name === "failed"
  ? t("Your changes are not being kept: {why}", { why: whyRefused(keeping.value.status, keeping.value.body) }) : ""));

// Discard: the editor shows what is saved, the draft goes; Undo brings it back.
function discardDraft() {
  graphs.replace(graph, graphs.savedDefinition(graph), typeMap.value, newestVersion.value);
  draftBack.value = null;
  changed();
  keeper?.flush();
}

// What a change of the content sets going: its check, the listening anew and the draft.
watch(tick, () => {
  checkSoon();
  listenAgainSoon();
  keeper?.changed();
});

focusAfter(openStep, (id) => canvas.value?.focus(id));
for (const open of [store, noting, changesView, versionsOpen]) focusBack(open, () => canvas.value?.focus());

// The app lives as long as its page: what it listens to and waits for goes with it.
onMounted(async () => {
  const letGo = () => window.setTimeout(press.end);  // once its click was heard
  const heard = { keydown: onKey, copy: onCopy, cut: onCopy, paste: onPaste, popstate: onPopState, pointerdown: onPointerDown,
    pointerup: letGo, pointercancel: letGo };
  for (const [kind, on] of Object.entries(heard)) window.addEventListener(kind, on);
  if (!props.preview) {  // the workflow's page has its own fields, and nothing to keep here
    guardLeaving({ keeper: () => keeper, before: leaveField, send: (left) => sendDraft(left, true),
      unkept: () => (graph && !keeper && graphs.isDirty(graph)) || Object.keys(mistyped.value.steps).length > 0 });
  }
  sayWhatWasSaved();
  try {
    const [kinds, read] = await Promise.all([api.nodeTypes(), api.definition(props.workflow)]);
    types.value = kinds.items;
    // One who may run but not edit runs the UAT version (plan 21): the canvas shows that one, so what
    // runs and Run to this step are what they see.
    let content = read.definition;
    if (viewing !== null) {
      content = (await api.version(props.workflow, viewing)).definition;
    } else if (locked && props.mayRun && read.uat_version && read.uat_version !== read.version) {
      content = (await api.version(props.workflow, read.uat_version)).definition;
      status.value = t("This is the UAT version: the one Run runs.");
    }
    graph = graphs.createGraph(content, read.version);
    showVersions(read);
    newestVersion.value = read.version;
    if (!locked && !props.preview) await keepUnsaved();
    state.value = "ready";
    drawAgain();
    findLastRun();
    loadPins().then(listenFromAddress);  // the call takes what is pinned
  } catch {
    state.value = "failed";
  }
});
</script>

<template>
  <div v-if="preview" class="editor-preview" :title="t('Open the editor')" @click="openEditor">
    <Canvas v-if="state === 'ready'" :definition="definition" :types="typeMap" :read-only="true"
            :still="true" />
    <p v-if="state === 'ready' && !definition.nodes.length" class="editor-empty">{{ t("No steps yet.") }}</p>
  </div>
  <div v-else class="editor" :class="{ 'is-read-only': locked, 'is-embedded': embed }">
    <header v-if="!embed" class="editor-bar">
      <a class="btn icon ghost" :href="back" :aria-label="t('Back to the workflow')" :title="t('Back to the workflow')">←</a>
      <div class="editor-title">
        <!-- the words stand where they push nothing: beside Save they moved it away between a press and its release, and
             nothing happened -->
        <div class="editor-name">
          <h1>{{ name }}</h1>
          <span v-if="unsaved" class="editor-unsaved" data-unsaved
                :title="t('Your changes are in no version yet. Flowyard keeps them for you, also when you leave.')">{{ t("Unsaved changes") }}</span>
        </div>
        <p class="editor-where">
          <a v-if="projectHref" class="project-chip" :href="projectHref">{{ project }}</a>
          <span v-else class="project-chip">{{ project }}</span>
          <span class="env-pills">
            <span v-for="pill in pills" :key="pill.kind" class="env-pill"
                  :class="[`env-${pill.kind}`, { 'env-off': !pill.on }]"><span v-if="pill.kind !== 'none'" class="env-dot"
                  aria-hidden="true"></span>{{ pill.text }}<template v-if="!pill.on"> · {{ t("off#an environment") }}</template></span>
          </span>
          <!-- plan 82: the author of a version that runs is turned off or deleted; it runs on, and asks for a new one -->
          <span v-if="loaded.authorGone.length" class="badge badge-warn" data-author-gone
                :title="t('The account that saved a version that runs is turned off or deleted. It goes on running as it was set up; whoever saves the workflow again becomes its author.')"><span
                class="badge-dot" aria-hidden="true"></span>{{ t("Save it again") }}</span>
        </p>
      </div>
      <nav class="editor-tabs" :aria-label="t('Editor or runs')">
        <a :href="locationOfTab(workflow, { tab: 'edit', run: null })" data-tab="edit"
           :aria-current="where.tab === 'edit' ? 'page' : null" @click.prevent="goTab('edit')">{{ t("Editor") }}</a>
        <a :href="locationOfTab(workflow, { tab: 'runs', run: null })" data-tab="runs"
           :aria-current="where.tab === 'runs' ? 'page' : null" @click.prevent="goTab('runs')">{{ t("Runs") }}</a>
      </nav>
      <!-- nothing here does anything without the workflow: a press before it came, or when it did not, failed unsaid -->
      <div v-if="where.tab === 'edit' && state !== 'failed'" class="editor-tools" :inert="state !== 'ready'">
        <span class="editor-run">
          <!-- one main action in the bar (the review of the GUI, 4. 12.): Save; Run is the main one where nothing saves -->
          <button v-if="mayRun" type="button" class="btn small" :class="{ primary: locked }" data-run-button :data-run-stop="runButton.goesOn ? '' : null"
                  :disabled="runButton.isHeld" @click="runButton.goesOn ? stopRun() : startRun()">
            <Icon :path="runButton.goesOn ? STOP : PLAY" filled :size="14" /> {{ runButton.words }}</button>
          <StartChoice v-if="startChoice && !startChoice.inWindow" :starts="startChoice.starts" @choose="startWith" />
        </span>
        <template v-if="viewing">
          <span class="badge" data-viewing>{{ t("Version {number}, read only", { number: viewing }) }}</span>
          <a class="btn small" :href="`/workflows/${workflow}/editor`" data-viewing-back>{{ t("Back to the editor") }}</a>
        </template>
        <span v-else-if="locked" class="badge">{{ t("Read only") }}</span>
        <template v-else>
          <!-- One Save that drops down: to UAT or to production (the owner, 28. 11.; plan 17). -->
          <BarMenu ref="saveMenu" class="primary" :label="t('Save')" :disabled="busy" data-save-menu>
            <button type="button" role="menuitem" class="btn small" data-save="uat"
                    @click="saveFrom('uat')">{{ t("Save to UAT") }}</button>
            <button type="button" role="menuitem" class="btn small primary" data-save="production"
                    @click="saveFrom('production')">{{ t("Save to production") }}</button>
          </BarMenu>
          <button type="button" class="btn small" data-add-step @click="openStore(null)">+ {{ t("Add a step") }}</button>
          <button type="button" class="btn small ghost" data-import-steps
                  :title="t('Put in the steps of a file: the export of a workflow or of steps, also one of n8n.')"
                  @click="stepsFileInput?.click()">{{ t("Import steps") }}</button>
          <input ref="stepsFileInput" type="file" class="sr-only" accept=".json,application/json" tabindex="-1"
                 aria-hidden="true" data-import-steps-file @change="importSteps">
          <button type="button" class="btn small ghost" data-changes @click="compare">{{ t("Changes") }}</button>
        </template>
        <BarMenu class="ghost" :label="t('Export')" data-export-menu>
          <button type="button" role="menuitem" class="btn small" data-export="structure"
                  @click="exportShown(true)">{{ t("Only the structure") }}</button>
          <button type="button" role="menuitem" class="btn small" data-export="settings"
                  @click="exportShown(false)">{{ t("With the steps' settings") }}</button>
          <template v-if="selection.nodes.length">
            <button type="button" role="menuitem" class="btn small" data-export="chosen-structure"
                    @click="exportShown(true, true)">{{ t("The chosen steps, only the structure") }}</button>
            <button type="button" role="menuitem" class="btn small" data-export="chosen-settings"
                    @click="exportShown(false, true)">{{ t("The chosen steps with their settings") }}</button>
          </template>
        </BarMenu>
        <button v-if="unfinished.length" type="button" class="btn small ghost editor-unfinished" data-unfinished
                :title="t('Show the next step that misses something')" @click="showNextUnfinished">
          {{ tn("{count} steps are not finished", unfinished.length) }}</button>
        <!-- what is wrong with the workflow as a whole: a start is missing -->
        <span v-if="definition.nodes.length && checked.workflow.length" class="editor-unfinished" data-whole-problems>{{ checked.workflow.join(" ") }}</span>
        <button v-if="!viewing" type="button" class="btn small ghost" data-versions-open
                @click="versionsOpen = !versionsOpen; changesView = null">{{ t("Versions") }}</button>
      </div>
    </header>
    <div v-if="draftBack" class="editor-update" role="status" data-draft-back>
      <span>{{ t("Your unsaved changes from {when} are back.", { when: when(draftBack.at) }) }}
        <template v-if="draftBack.newer"> {{ t("Version {number} was saved meanwhile: a save offers to merge.", { number: draftBack.newer }) }}</template></span>
      <button type="button" class="btn small ghost" data-draft-discard @click="discardDraft">{{ t("Discard them") }}</button>
      <button type="button" class="btn small ghost" data-draft-keep @click="draftBack = null">{{ t("Keep them") }}</button>
    </div>
    <!-- unsaved work that is not being kept: the page is the only one that has it -->
    <div v-if="unread || notKept || keeping.name === 'elsewhere'" class="editor-update" role="alert" data-not-kept>
      <span v-if="unread">{{ t("Your unsaved changes from before could not be read yet. What you change now is not kept until they are.") }}</span>
      <span v-else-if="notKept">{{ notKept }}</span>
      <template v-else>
        <span>{{ t("Other unsaved changes of yours are kept for this workflow, from another window. The ones here are not.") }}</span>
        <button type="button" class="btn small" data-keep-these @click="keeper.takeOver()">{{ t("Keep these instead") }}</button>
      </template>
    </div>
    <NoteWindow v-if="noting" :steps="definition.nodes.map((one) => ({ id: one.id, name: one.name }))"
                :note="noting.note" :step="noting.step" :at="noting.at" :refused="noting.refused" @save="saveNote" @remove="removeNoting"
                @cancel="noting = null" />
    <SaveDialog v-if="saving" :key="saving.asked" :target="saving.target" :same="saving.same" :title="saving.title"
                :note="saving.note" @save="saveNamed" @cancel="cancelSave" />
    <WithoutCredentials v-if="without" :target="without.target" :items="without.items" @save="saveWithout"
                        @cancel="saveNothing" />
    <div v-for="offer in updateOffers" :key="offer.type" class="editor-update" role="status" data-custom-update>
      <span>{{ t("{name} {from} has a newer version {to}: check its settings after the update.", { name: offer.name,
        from: offer.from, to: offer.to }) }}</span>
      <button type="button" class="btn small primary" data-custom-update-now @click="updateStep(offer)">{{ t("Update") }}</button>
      <button type="button" class="btn small ghost" data-custom-update-later @click="updateLater(offer)">{{ t("Not now") }}</button>
    </div>
    <p class="editor-status" role="status" aria-live="polite">
      <!-- What Run listens for (plan 19, Task 1): the test address, Copy and Stop. -->
      <span v-if="listening?.until" class="editor-listening" data-listening-bar>
        {{ t("Waiting for a call of {address}", { address: listeningAddress }) }}
        <button type="button" class="btn small" data-listening-copy @click="copyListening">{{ listeningCopied ? t("Copied.") : t("Copy") }}</button>
        <button type="button" class="btn small" data-listening-stop @click="stopListening">{{ t("Stop") }}</button>
      </span>
      <!-- nothing but it when there is nothing to say: an empty line is not drawn -->
      <template v-if="status">{{ status }}<a v-if="runHref" class="editor-run-link" :href="runHref"
        @click.prevent="goTab('runs', lastRun.id)">{{ t("Open the run") }}</a></template></p>
    <ApprovalAnswer v-if="where.tab === 'edit' && lastRun?.approval?.may_answer" :run="lastRun.id"
                    :comment-on="lastRun.approval.comment_on" @answered="follow(lastRun.id)" />
    <div class="editor-body">
      <p v-if="state === 'loading'" class="editor-note">{{ t("Loading…") }}</p>
      <p v-else-if="state === 'failed'" class="editor-note" role="alert">{{ t("The editor could not load the workflow. Reload the page.") }}</p>
      <div v-else-if="where.tab === 'runs'" class="runs-tab">
        <RunsList ref="runsList" :workflow="workflow" :chosen="where.run" :types="typeMap" @pick="(id) => goTab('runs', id)"
                  @loaded="onRunsLoaded" />
        <RunCanvas v-if="where.run" :workflow="workflow" :run="where.run" :types="typeMap"
                   :may-run="mayRun" :may-edit="!locked" :origin="origin"
                   :switches="{ uat: loaded.uatOn, production: loaded.productionOn }" @changed="runsList?.refresh()" />
        <!-- no run chosen (none, or none matches): the list says so; here only the way back (the owner, 3. 12.: the two
             sentences were drawn over each other) -->
        <p v-else-if="!embed" class="runs-empty">
          <a :href="locationOfTab(workflow, { tab: 'edit', run: null })" @click.prevent="goTab('edit')">{{ t("Back to the editor") }}</a></p>
      </div>
      <template v-else>
        <Canvas ref="canvas" :definition="definition" :types="typeMap" :read-only="locked"
                :drag-type="DRAG_TYPE" :may-run-to="mayRun" @node-run-to="runTo"
                @pane-click="openStore" @drop="onDrop" @connect="onConnect" @nodes-move="(places) => changed(graphs.moveAll(graph, places))"
                :warnings="warnings" :missing="missing" :marks="marks" :mark-labels="markLabels" :mark-actions="markActions"
                @node-unmark="unpinStep" @nodes-switch="(ids) => changed(graphs.switchSteps(graph, ids))"
                @node-remove="removeStep" @node-open="(id) => { store = null; openStep = id; }"
                @selection="choose" @edge-switch="(key) => changed(graphs.switchEdge(graph, key))"
                @selection-pack="packSteps(selection.nodes)" @selection-remove="removeChosen"
                @edge-remove="removeConnection" :run="runLayer"
                @package-fold="({ id, folded, quiet }) => changed(packs.fold(graph, id, folded, canvas?.sizeOf, canvas?.headOf, { quiet }))" @package-rename="renamePackage"
                @package-unpack="unpackPackage" @package-delete="deletePackage" @node-package="onNodePackage"
                @menu-action="onMenuAction" @note-move="({ id, position }) => changed(notes.moveNote(graph, id, position))" />
        <!-- The canvas's controls on the canvas (the owner, 28. 11.; plan 17): Undo, Redo, Zoom in and out
             stacked at the top right, Tidy up and Fit to view side by side at the bottom left. -->
        <div class="canvas-corner canvas-corner-top" role="group" :aria-label="t('Canvas')">
          <template v-if="!locked">
            <button type="button" class="btn icon" data-undo :aria-label="t('Undo')" :title="t('Undo')" @click="undo">
              <Icon :path="UNDO" /></button>
            <button type="button" class="btn icon" data-redo :aria-label="t('Redo')" :title="t('Redo')"
                    @click="changed(graphs.redo(graph))"><Icon :path="REDO" /></button>
          </template>
          <button type="button" class="btn icon" data-zoom-in :aria-label="t('Zoom in')" :title="t('Zoom in')"
                  @click="canvas?.zoomIn()"><Icon :path="PLUS" /></button>
          <button type="button" class="btn icon" data-zoom-out :aria-label="t('Zoom out')" :title="t('Zoom out')"
                  @click="canvas?.zoomOut()"><Icon :path="MINUS" /></button>
        </div>
        <!-- icons as the corner above, their words in the title and for a screen reader (the review of the GUI, 4. 12.) -->
        <div class="canvas-corner canvas-corner-bottom">
          <button v-if="!locked" type="button" class="btn icon" data-tidy :disabled="busy" :aria-label="t('Tidy up')"
                  :title="t('Tidy up')" @click="tidyUp"><Icon :path="TIDY" /></button>
          <button type="button" class="btn icon" data-fit :aria-label="t('Fit to view')" :title="t('Fit to view')"
                  @click="canvas?.fitView()"><Icon :path="FIT" /></button>
        </div>
        <p v-if="!definition.nodes.length && !locked" class="editor-empty">
          {{ t("Click the empty canvas to add a step, or drag one here from Steps.") }}</p>
        <StepStore v-if="store" :types="customUpdates.newestOnly(types)" :drag-type="DRAG_TYPE"
                   @add="(type) => addStep(type)" @close="store = null" @new-package="newPackage" />
        <VersionsPanel v-if="versionsOpen" :key="`${newestVersion}-${loaded.uat}-${loaded.production}`" :workflow="workflow" :may-edit="!locked" @close="versionsOpen = false"
                       @compare="compareVersion" @restore="restoreVersion" @compare-deployed="compareDeployed" />
        <ChangesPanel v-if="changesView" :view="changesView" :read-only="locked" :types="typeMap"
                      :package-names="packageNames" @close="changesView = null"
                      @show="reveal" @merge="mergeChanges" @discard="discardChanges" />
        <SettingsWindow v-if="openNode && typeMap[openNode.type]" :key="openNode.id" :node="openNode"
                        :type="packs.typeFor(openNode, typeMap, definition.packages, t('Choose a package'))" :read-only="locked"
                        :problems="problems[openNode.id] || []"
                        :run="lastRun" :files="fileAddress"
                        :steps="definition.nodes" :workflow="workflow" :origin="origin"
                        :switches="{ uat: loaded.uatOn, production: loaded.productionOn }"
                        :may-listen="mayRun" :listening="listening && listening.node === openNode.id ? listening : null"
                        :may-preview="!locked" :edges="definition.edges"
                        :run-button="mayRun ? runButton : null" :starts="startChoice?.inWindow ? startChoice.starts : null"
                        @run-to="runTo(openNode.id, { inWindow: true })" @run-before="runTo(openNode.id, { stopBefore: true })"
                        @run-all="startRun({ inWindow: true })" @stop-run="stopRun" @start-with="startWith"
                        @listen="listen(openNode.id)" @stop-listening="stopListening"
                        @change="(values) => changed(graphs.setParams(graph, openStep, values, typeMap))"
                        @setting="({ name, value }) => changed(graphs.setSetting(graph, openStep, name, value, typeMap))"
                        @credential="({ slot, value }) => changed(graphs.setCredential(graph, openStep, slot, value))"
                        @rename="(name) => changed(graphs.rename(graph, openStep, name))" @close="openStep = null"
                        @remove="removeStep(openStep)" :pins="pins"
                        @pin="pinStep(openNode.id)" @pin-last="pinLastRun(openNode.id)" @unpin="unpinStep(openNode.id)"
                        @pin-typed="(text, reply) => pinTyped(openNode.id, text, reply)"
                        :arrived-by="arrivedBy" @go="goNeighbour" />
      </template>
    </div>
  </div>
</template>


