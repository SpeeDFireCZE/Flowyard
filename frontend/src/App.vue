<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The editor (design of the editor, E2): the bar (back, name, project, environments, tools), the
     canvas and the store of steps. A click on the empty canvas opens the store there; a click on a
     step of the store adds it at that point, a step dragged from it lands where it is let go. Steps
     move by dragging and connect from an output dot to an input dot; Delete removes what is
     selected (never while one types in a field); Ctrl+Z and Ctrl+Shift+Z undo and redo. Leaving
     with unsaved changes asks first. Read only: no store, no changes. Two tabs, kept in the address
     (run/address.js; plan 16): Editor, and Runs - the list of the workflow's runs and the canvas of
     the chosen one, a click on its step opening the step's window with that run's data. -->
<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api, runs, webhookTests } from "./api.js";
import { Canvas } from "./canvas/index.js";
import * as graphs from "./graph.js";
import * as packs from "./packages.js";
import * as customUpdates from "./customUpdates.js";
import { diff, merge } from "./changes.js";
import ChangesPanel from "./changes/ChangesPanel.vue";
import VersionsPanel from "./changes/VersionsPanel.vue";
import SaveDialog from "./changes/SaveDialog.vue";
import NoteWindow from "./notes/NoteWindow.vue";
import * as notes from "./notes.js";
import { notesOf } from "./versionNotes.js";
import { createDraftKeeper, fitsLeaving } from "./draftKeeper.js";
import Icon from "./canvas/Icon.vue";
import ApprovalAnswer from "./run/ApprovalAnswer.vue";
import { waitingOf } from "./run/approval.js";
import { FIT, MINUS, PLAY, PLUS, REDO, TIDY, UNDO } from "./canvas/icons.js";
import { changedPins, pinOf, renewed, typedPin, withPins } from "./run/pinning.js";
import { byStep, interpret } from "./saving.js";
import SettingsWindow from "./settings/SettingsWindow.vue";
import StepStore from "./store/StepStore.vue";
import { leavesMenu, nextItem } from "./menu.js";
import { afterSave } from "./run/authorGone.js";
import { startChoices, startFor } from "./run/reach.js";
import { listenedWith } from "./run/listening.js";
import { addresses } from "./settings/webhook.js";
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
const DRAG_TYPE = "application/x-flowyard-step";
const state = ref("loading");
const types = ref([]);
const loaded = ref({ uat: null, production: null, uatOn: false, productionOn: false, authorGone: [] });
const tick = ref(0);
const storeOpen = ref(false);
const selection = ref({ nodes: [], edges: [] });
const canvas = ref(null);
const openStep = ref(null); // the id of the step whose settings window is open

// A step's window to its neighbour by its side button or Alt and an arrow: the next window's focus on that side's
// button, once (a window opened otherwise starts at its first field; review of 7. 12.).
const arrivedBy = ref("");
function goNeighbour(id, side, open) {
  arrivedBy.value = side;
  open(id);
  nextTick(() => (arrivedBy.value = ""));
}
const found = ref({ steps: {}, workflow: [] }); // problems of the last save, by step
const warned = ref({ steps: {}, workflow: [] }); // warnings of the last save to UAT
// What the content misses as it is built (plan 57): the server's check shortly after each change; the newest wins.
const checked = ref({ steps: {}, workflow: [] });
let checkTimer = null;
let checkNumber = 0;
function checkSoon() {
  if (props.preview || !graph) return;
  window.clearTimeout(checkTimer);
  checkTimer = window.setTimeout(async () => {
    const mine = ++checkNumber;
    const answer = await api.check(props.workflow, graphs.toDefinition(graph)).catch(() => null);
    if (mine === checkNumber && answer?.status === 200) checked.value = byStep(answer.body.problems || []);
  }, 600);
}
const status = ref("");
const busy = ref(false);
const changesView = ref(null); // {title, found, conflict, number, theirs}
const mergedMarks = ref({}); // the copies of the last merge, marked as added
// A newer version of a custom step (plan 60): offered, never switched alone; the steps updated are marked until saved.
const updatedMarks = ref({});
const notNow = ref(0);  // Not now changed what is hidden
const updateOffers = computed(() => {
  notNow.value;  // read: Not now asks for the offers again
  if (!tick.value || !graph || props.readOnly || props.preview) return [];
  return customUpdates.offers(graph, typeMap.value).filter((offer) => !customUpdates.hidden(props.workflow, offer.type));
});

function updateStep(offer) {
  const done = customUpdates.update(graph, offer, typeMap.value);
  updatedMarks.value = { ...updatedMarks.value, ...Object.fromEntries(done.nodeIds.map((id) => [id, offer.type])) };
  changed();
  status.value = t("{name} is on version {version} now: check its settings, then save.", { name: offer.name,
    version: offer.to });
}

function updateLater(offer) {
  customUpdates.hide(props.workflow, offer.type);
  notNow.value += 1;
}
const lastRun = ref(null); // the run Run started last, as the API reads it (design of runs, B7)
const runChoice = ref(false); // several triggers: which one starts the run
const runToChoice = ref(null); // {step, starts}: several starts lead to the step of Run to this step
// The tab, Editor or Runs, and the run chosen in it, kept in the address (plan 16, Task 4).
const where = ref(tabFromLocation(window.location));
const runsList = ref(null);
const newestRun = ref(null); // the list's newest run, chosen when the tab Runs opens without one (review I3)
let runTimer = null;
let baseVersion = 1;
// The person's unsaved changes kept as a draft (the owner, 7. 12.): the keeper, the content as last saved, and the bar
// that says a draft came back.
let keeper = null;
let savedContent = null;
let newestVersion = 1;
const draftBack = ref(null);  // {at, newer: a version saved meanwhile, or null}
const saving = ref(null);  // the save asked for: {target, title, note}
let graph = null;
let storeAt = null;
let storeLink = null; // the connection Steps were opened from (openStore)

const typeMap = computed(() => Object.fromEntries(types.value.map((type) => [type.type, type])));
// The graph changes in place (graph.js); after each change (tick) the canvas gets a fresh copy, so
// what it draws follows.
const definition = computed(() => {
  if (!tick.value || !graph) return { nodes: [], edges: [] };
  const current = graphs.toDefinition(graph);
  return { ...current, nodes: current.nodes.map((node) => ({ ...node })), edges: current.edges.map((edge) => ({ ...edge })) };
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

function changed(done = true) {
  if (done) tick.value += 1;
}

// Sticky notes (plan 62; the owner, 8. 12.): the editor's menu adds, edits and removes them; a free one is dragged.
const noting = ref(null);  // {note, step, at} while a note's window is open
function onMenuAction({ action, step, note, at }) {
  if (locked.value || !graph) return;
  if (action === "add-note") noting.value = { note: null, step: step || "", at };
  else if (action === "edit-note") noting.value = { note: notes.findNote(graph, note), at };
  else if (action === "remove-note") changed(notes.removeNote(graph, note));
}
function saveNote(found) {
  const { note } = noting.value;
  noting.value = null;
  changed(note ? notes.updateNote(graph, note.id, found) : Boolean(notes.addNote(graph, found)));
}
function removeNoting() {
  const { note } = noting.value;
  noting.value = null;
  changed(notes.removeNote(graph, note.id));
}

function closeStore() {
  storeOpen.value = false;
  storeAt = null;
  storeLink = null;
}

// `link`: a connection let go on the canvas there (FlowView): the step chosen comes connected to it.
// Another click on the empty canvas closes Steps again (the owner, 4. 12.); a connection let go opens it anew.
function openStore(position, link = null) {
  if (locked.value) return;
  if (storeOpen.value && !link) {
    closeStore();
    return;
  }
  storeAt = position;
  storeLink = link;
  storeOpen.value = true;
}

// A choice on the canvas; Steps closes for it (the owner, 7. 12.: a paste then went into the search of Steps).
function choose(chosen) {
  selection.value = chosen;
  if (chosen.nodes.length) closeStore();
}

// A package chosen whole goes whole (the owner, 7. 12.), asked first when Run package steps not chosen call it.
function removeChosen() {
  if (locked.value || !selection.value.nodes.length) return;
  const ids = selection.value.nodes;
  const whole = packs.wholeIn(graph, ids);
  const steps = whole.reduce((sum, id) => sum + packs.members(graph, id).length, 0);
  const calling = whole.flatMap((id) => packs.callers(graph, id)).filter((id) => !ids.includes(id));
  if (calling.length && !window.confirm(
    tn("Delete the package with its {count} steps and the Run package steps that call it?", steps))) return;
  const done = packs.removeChosen(graph, ids, selection.value.edges);
  if (done.removed || selection.value.edges.length) changed();
  selection.value = { nodes: [], edges: [] };
}

// About half of a step's size: a step added at a point is centred on it.
const HALF_STEP = { x: 90, y: 28 };

function addStep(type, position) {
  const point = position || storeAt || canvas.value?.centre() || { x: 0, y: 0 };
  const link = storeOpen.value ? storeLink : null; // Steps opened from a connection let go
  const node = graphs.addNode(graph, type, { x: point.x - HALF_STEP.x, y: point.y - HALF_STEP.y }, link, typeMap.value);
  // added from a package's step (when the connection was made: review of plan 60, M8) or in its frame: in it
  const linked = graph.definition.edges.some((edge) => edge.from === node.id || edge.to === node.id);
  const into = packs.packageFor(graph, point, linked ? link : null, type, canvas.value?.sizeOf, canvas.value?.headOf);
  if (into) node.package = into;
  closeStore();
  changed();
  openStep.value = node.id; // a step added opens its settings
}

// A copy at each change: the graph is no reactive object, so the window sees a setting changed only
// as a new node (review of plan 17: the Action on failure and Retry's wait stayed as they opened).
// The steps right before and after the open one (the owner, 7. 12.: back and forward in its window).
const openNeighbours = computed(() => (openStep.value ? graphs.neighbours(definition.value, openStep.value)
  : { before: [], after: [] }));
const openNode = computed(() => {
  const node = tick.value && openStep.value ? graphs.findNode(graph, openStep.value) : null;
  return node ? { ...node } : null;
});
// A step's problems: of its last refused save, of the last save to UAT and of the check as it is built, each once.
function problemsOf(id) {
  const all = [...(found.value.steps[id] || []), ...(warned.value.steps[id] || []), ...(checked.value.steps[id] || [])];
  return all.filter((one, at) => all.findIndex((other) => other.field === one.field && other.message === one.message) === at);
}
const warnings = computed(() => Object.fromEntries((definition.value.nodes || []).map((node) => node.id)
  .filter((id) => problemsOf(id).length).map((id) => [id, [...new Set(problemsOf(id).map((item) => item.message))].join(" ")])));
// The label of a step that misses something (plan 57): its fields' and credentials' own labels.
const missing = computed(() => Object.fromEntries((definition.value.nodes || [])
  .filter((node) => (checked.value.steps[node.id] || []).length)
  .map((node) => [node.id, missingLabels(checked.value.steps[node.id], typeMap.value[node.type]).join(", ")])));
const unfinished = computed(() => unfinishedOrder(definition.value.nodes, checked.value.steps));
let shownUnfinished = null;
function showNextUnfinished() {
  shownUnfinished = nextUnfinished(unfinished.value, shownUnfinished);
  if (shownUnfinished) {
    canvas.value?.show(shownUnfinished);
    canvas.value?.select({ nodes: [shownUnfinished] });
  }
}

// One param, or several at once (`values`: a step's "Fill in for", plan 64) in one step of Undo.
function onChange({ name, value, values }) {
  changed(values ? graphs.setParams(graph, openStep.value, values, typeMap.value)
    : graphs.setParam(graph, openStep.value, name, value, typeMap.value));
}

// A step removed from its bar (the owner, 4. 12.): one change, as Delete; Undo takes it back.
function removeStep(id) {
  if (locked.value || !graph) return;
  changed(graphs.remove(graph, { nodes: [id], edges: [] }));
  if (openStep.value === id) openStep.value = null;
}

function removeOpen() {
  changed(graphs.remove(graph, { nodes: [openStep.value], edges: [] }));
  openStep.value = null;
}

function onRename(name) {
  changed(graphs.rename(graph, openStep.value, name));
}

async function save(target, named = {}) {
  if (busy.value || locked.value) return;
  busy.value = true;
  status.value = "";
  try {
    const answer = await api.save(props.workflow, { target, base_version: baseVersion, definition: graphs.toDefinition(graph),
      ...named });
    const result = interpret(answer.status, answer.body);
    if (result.ok) {
      graphs.markSaved(graph);
      keeper?.saved();  // the server ended the draft with the save
      draftBack.value = null;
      savedContent = graphs.toDefinition(graph);
      newestVersion = result.version;
      updatedMarks.value = {};  // saved: the updated steps are as any
      baseVersion = result.version;
      // saved, the environment stands on (the server turned it on; the owner, 7. 12.)
      loaded.value = { ...loaded.value, [target === "uat" ? "uat" : "production"]: result.version,
        [target === "uat" ? "uatOn" : "productionOn"]: true,
        // saved by somebody who is there: this environment asks for no new author any more (plan 82)
        authorGone: afterSave(loaded.value.authorGone, target) };
      found.value = { steps: {}, workflow: [] };
      warned.value = byStep(result.warnings);
      pins.value = {};  // the server dropped them: pins are for trying out (the owner, 11. 12. 2026)
      status.value = target === "uat" ? t("Saved to UAT as version {number}.", { number: result.version })
        : t("Saved to production as version {number}.", { number: result.version });
    } else if (result.problems) {
      found.value = byStep(result.problems);
      status.value = [t("It cannot be saved there: see the marked steps."), ...found.value.workflow].join(" ");
      const first = Object.keys(found.value.steps)[0];
      if (first) openStep.value = first;
    } else if (result.conflict) {
      onConflict(result.conflict);
    } else {
      status.value = t("Saving failed. Try again.");
    }
  } catch {
    status.value = t("Saving failed. Try again.");
  } finally {
    busy.value = false;
    changed();
  }
}

function openEditor() {
  window.location.assign(props.editorHref);
}

// --- Run (design of runs, B3, B7): the editor's content, in UAT ------------------------------------
const LIVE = ["queued", "running"];
const triggers = computed(() => definition.value.nodes.filter((node) => typeMap.value[node.type]?.group === "trigger"));
// The last run on the canvas: what ran, what was taken from the run before (↺), and what changed since
// it (its data no longer hold; plan 19, Task 3).
const runLayer = computed(() => {
  if (!lastRun.value) return null;
  const layer = fromRun(lastRun.value);
  for (const id of changedSince(lastRun.value, definition.value)) {
    if (layer.nodes[id]) layer.nodes[id] = { ...layer.nodes[id], status: "changed" };
  }
  return labelled(layer, t, tn);
});
const runHref = computed(() => (lastRun.value ? locationOfTab(props.workflow, { tab: "runs", run: lastRun.value.id }) : ""));

// What the other tab left: no window, no store, nothing selected that the canvas no longer shows
// (review of plan 16, I5, M14: Delete would remove a step selected before the switch).
function leaveTab() {
  storeOpen.value = false;
  openStep.value = null;
  selection.value = { nodes: [], edges: [] };
}

function goTab(tab, run = null, replace = false) {
  if (props.embed) tab = "runs"; // framed in the workflow's page: never the tab Editor there (plan 28c)
  leaveTab();
  where.value = { tab, run: tab === "runs" && run === null ? newestRun.value : run };
  const address = locationOfTab(props.workflow, where.value, props.embed);
  if (address !== window.location.pathname + window.location.search) {
    window.history[replace ? "replaceState" : "pushState"]({}, "", address);
  }
}

function onPopState() {
  leaveTab();
  const found = tabFromLocation(window.location);
  if (found.tab === "runs" && found.run === null && newestRun.value !== null) goTab("runs", newestRun.value, true);
  else where.value = found;
}

// Run or Cancel on a page leads to a run's address with ?saved=<code> (web/runs.py): its message in
// the status, and the address without it (plan 16, Task 5).
const SAVED = { run_started: "Run started.", run_canceled: "Run stopped.", run_ended: "The run had already ended." };
function sayWhatWasSaved() {
  if (props.preview) return; // the workflow's page reads its own ?saved= (review of plan 16, M17)
  const query = new URLSearchParams(window.location.search);
  const code = query.get("saved");
  if (!code) return;
  if (SAVED[code]) status.value = t(SAVED[code]);
  query.delete("saved");
  const rest = query.toString();
  window.history.replaceState({}, "", window.location.pathname + (rest ? `?${rest}` : ""));
}

// The tab Runs without a run: the newest one, once the list knows it (no new place in the history).
function onRunsLoaded({ newest, filtered }) {
  if (!filtered || newestRun.value === null) newestRun.value = newest;
  if (where.value.tab === "runs" && where.value.run === null && newest !== null) goTab("runs", newest, true);
}

// The run Run started, in the status (no number: the owner, 28. 11.; Open the run shows it).
function runStatus(run) {
  if (run.status === "queued") return t("The run waits for a worker…");
  if (run.status === "running") return t("The run is running…");
  if (run.status === "success") return t("The run is done.");
  if (run.status === "canceled") return t("The run was stopped.");
  if (run.status === "waiting") return t("The run waits for an answer at {step}.", { step: waitingOf(run)?.step || "" });
  return t("The run failed: {error}", { error: run.error || "" });
}

// `quiet`: the run the editor found when it opened (plan 26): its data shown, the status line left alone.
async function follow(id, quiet = false) {
  window.clearTimeout(runTimer);
  try {
    lastRun.value = await runs.read(id);
    if (!quiet) status.value = runStatus(lastRun.value);
  } catch {
    if (!quiet) status.value = t("The run could not be read. Try again.");
    return;
  }
  if (LIVE.includes(lastRun.value.status)) runTimer = window.setTimeout(() => follow(id, quiet), 1000);
  else if (lastRun.value.status === "waiting") runTimer = window.setTimeout(() => follow(id, quiet), 5000); // plan 35
  else renewPins(lastRun.value);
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
  const saved = await Promise.all(changedPins(before, pins.value).map((id) =>
    api.pin(props.workflow, id, pins.value[id]).then((answer) => answer.status === 200, () => false)));
  if (saved.includes(false)) status.value = t("The pinned data could not be kept. Try again.");
}

// The editor opened: the person's newest run of its content, so debugging step by step goes on after a reload.
// Not on the workflow's page (its preview shows no run; review M8); never over a run started meanwhile (M1).
async function findLastRun() {
  if (props.preview) return;
  const found = await runs.editorRun(props.workflow).catch(() => null);
  if (!found || lastRun.value || busy.value || listening.value) return;
  lastRun.value = found;
  window.clearTimeout(runTimer);
  if (LIVE.includes(found.status)) runTimer = window.setTimeout(() => follow(found.id, true), 1000);
}

// What a refused request says: its problems, else its message, else `fallback`.
function refusal(body, fallback) {
  const problems = body.problems || [];
  return problems.length ? problems.map((problem) => problem.message).join(" ") : body.message || fallback;
}

// Listening for a call of a Webhook step's test address (plan 18, Task 2): the editor's content
// waits there; a call runs it once, and the editor follows that run as it follows Run.
const listening = ref(null); // {node, until, problem}
let listenTimer = null;
async function listen(nodeId, stopAt = null, stopBefore = false) {
  if (!props.mayRun || !graph) return;
  window.clearTimeout(listenTimer);
  try {
    const answer = await webhookTests.listen(props.workflow, { node_id: nodeId, definition: graphs.toDefinition(graph),
      stop_at: stopAt, stop_before: Boolean(stopAt && stopBefore) });
    if (answer.status !== 200) {
      listening.value = { node: nodeId, until: null, problem: refusal(answer.body, t("Listening could not start.")) };
      return;
    }
    listening.value = { node: nodeId, until: answer.body.expires_at, problem: "", stopAt, stopBefore: Boolean(stopAt && stopBefore) };
    listenTimer = window.setTimeout(pollListening, 1000);
  } catch {
    listening.value = { node: nodeId, until: null, problem: t("Listening could not start.") };
  }
}
async function pollListening() {
  if (!listening.value?.until) return;
  try {
    const found = await webhookTests.state(props.workflow);
    if (found.execution_id) {
      listening.value = null;
      await follow(found.execution_id);
      return;
    }
    if (!found.listening) {
      listening.value = null;
      return;
    }
  } catch {
    // the next look tries again
  }
  listenTimer = window.setTimeout(pollListening, 1000);
}
// What the call runs is what the editor holds: an edit while listening sends it again (review of
// plan 18, M10; the two minutes start again).
let relistenTimer = null;
watch(tick, checkSoon);
watch(tick, () => {
  if (!listening.value?.until) return;
  window.clearTimeout(relistenTimer);
  const node = listening.value.node;
  relistenTimer = window.setTimeout(() => {
    if (listening.value?.until && listening.value.node === node) listen(...listenedWith(listening.value));
  }, 600);
});
// The test address it listens on, and Copy (plan 19, Task 1).
const listeningAddress = computed(() => {
  const node = listening.value ? definition.value.nodes.find((one) => one.id === listening.value.node) : null;
  return node ? addresses(props.origin, node.params?.path, {})[0]?.url || "" : "";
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
  const params = new URLSearchParams(window.location.search);
  const step = params.get("listen");
  if (!step) return;
  params.delete("listen");
  const query = params.toString();
  window.history.replaceState(window.history.state, "", `${window.location.pathname}${query ? `?${query}` : ""}`);
  // a runner too: the canvas is read-only for one, Run is not (review of plan 19, I4)
  if (props.mayRun && definition.value.nodes.some((node) => node.id === step
      && ["webhookTrigger", "formTrigger"].includes(node.type))) {  // a Form start as a Webhook (plan 29)
    listen(step);
  }
}
async function stopListening() {
  window.clearTimeout(listenTimer);
  listening.value = null;
  await webhookTests.stop(props.workflow).catch(() => {});
}

// Run to a step (plan 19, Task 3): from the start that leads there (the last run's when it can), taking
// the last run's data for the steps before it that did not change; a Webhook start with nothing to
// take listens, and the call runs to the step.
// `before`: up to the step without it, Run the steps before of a step's window (plan 26).
async function runTo(step, startId = null, before = false) {
  if (busy.value || !props.mayRun || !graph) return;
  const content = graphs.toDefinition(graph);
  // several starts lead there and none is the last run's: it asks, as Run does (review of plan 19)
  const choices = startId ? [] : startChoices(content, triggers.value, step, lastRun.value?.start_step);
  runChoice.value = false;
  if (choices.length) {
    runToChoice.value = { step, starts: choices, before };
    return;
  }
  runToChoice.value = null;
  const start = startId ? triggers.value.find((node) => node.id === startId)
    : startFor(content, triggers.value, step, lastRun.value?.start_step);
  if (!start) {
    status.value = t("The start does not reach this step.");
    return;
  }
  busy.value = true;
  try {
    const answer = await runs.start(props.workflow, withPins({ definition: content, start_node_id: start.id, stop_at: step,
      reuse_run: lastRun.value?.id ?? null, stop_before: before }, pins.value));
    if (answer.status === 202) {
      await follow(answer.body.id);
    } else if (answer.status === 422 && (answer.body.problems || []).some((problem) => problem.field === "webhook_call")) {
      busy.value = false;
      await listen(start.id, step, before);
    } else {
      status.value = refusal(answer.body, t("The run could not start. Try again."));
    }
  } catch {
    status.value = t("The run could not start. Try again.");
  } finally {
    busy.value = false;
  }
}

async function startRun(startNode = null) {
  if (busy.value || !props.mayRun || !graph) return;
  runToChoice.value = null;
  if (!startNode && triggers.value.length > 1) {
    runChoice.value = true;
    return;
  }
  runChoice.value = false;
  // A Webhook start waits for a call of its test address, never a made-up one (plan 19, Task 1).
  const start = startNode ? triggers.value.find((node) => node.id === startNode) : triggers.value[0];
  if (start?.type === "webhookTrigger" || start?.type === "formTrigger") {  // a form waits for its test send
    await listen(start.id);
    return;
  }
  busy.value = true;
  try {
    const answer = await runs.start(props.workflow, withPins({ definition: graphs.toDefinition(graph),
      start_node_id: startNode }, pins.value));
    if (answer.status === 202) {
      await follow(answer.body.id);
    } else {
      status.value = refusal(answer.body, t("The run could not start. Try again."));
    }
  } catch {
    status.value = t("The run could not start. Try again.");
  } finally {
    busy.value = false;
  }
}

// The Save menu (plan 17): it closes on a choice, Escape, a click outside or the focus leaving it.
const saveOpen = ref(false);
const saveMenu = ref(null);
async function toggleSave() {
  saveOpen.value = !saveOpen.value;
  if (saveOpen.value) {
    await nextTick();
    saveMenu.value?.querySelector("[role=menuitem]")?.focus();
  }
}
// The focus back on Save (the menu's toggle).
function focusSave() {
  saveMenu.value?.querySelector("[data-save-menu]")?.focus();
}
function closeSave(focusToggle = false) {
  saveOpen.value = false;
  if (focusToggle) nextTick(focusSave);
}
function onSaveFocusOut(event) {
  if (saveOpen.value && leavesMenu(saveMenu.value, event.relatedTarget)) closeSave();
}
function onPointerDown(event) {
  if (saveOpen.value && !saveMenu.value?.contains(event.target)) closeSave();
  if (exportOpen.value && !exportMenu.value?.contains(event.target)) exportOpen.value = false;
}
// Export (plan 58): the workflow's newest saved version as a file, only its structure or with its steps' settings.
const exportOpen = ref(false);
const exportMenu = ref(null);
function exportAddress(structureOnly) {
  return `/workflows/${props.workflow}/export?structure_only=${structureOnly ? 1 : 0}`;
}
// The chosen steps as a file and a file's steps put in (plan 78; the owner, 11. 12.): never a credential either way.
async function exportChosen(structureOnly) {
  exportOpen.value = false;
  const made = await stepsFiles.chosenFile(props.workflow, graphs.chosenDefinition(graph, selection.value.nodes),
    structureOnly);
  if (made.problem) status.value = made.problem;
  else stepsFiles.download(made);
}
const stepsFileInput = ref(null);
async function importSteps(event) {
  const file = event.target.files?.[0];
  event.target.value = "";
  if (!file || locked.value) return;
  const read = await stepsFiles.readFile(file);
  if (read.problem) {
    status.value = read.problem;
    return;
  }
  // under the workflow's steps, never over them (the owner, 11. 12.); an empty workflow: where the canvas aims
  const at = roomUnder(graph.definition, read.definition, { types: typeMap.value,
    sizeOf: (id) => canvas.value?.sizeOf(id) }) ?? canvas.value?.aim();
  const added = graphs.pasteDefinition(graph, read.definition, typeMap.value, at);
  if (!added.length) {
    status.value = t("The file's steps cannot be put in: 200 steps at most at once.");
    return;
  }
  changed();
  selection.value = { nodes: added, edges: [] }; // the steps put in chosen, to move them on together
  await canvas.value?.select(selection.value);
  requestAnimationFrame(() => canvas.value?.fitView()); // the whole, the steps put in with it, once they are measured
  status.value = t("Steps put in from the file: {count}. Their credentials are chosen again.", { count: added.length });
}
// The keyboard in the open menu (review of plan 17, minor 3): the arrows, Home and End move along it.
function onSaveKey(event) {
  const items = [...(saveMenu.value?.querySelectorAll("[role=menuitem]") || [])];
  const next = nextItem(items.indexOf(document.activeElement), items.length, event.key);
  if (next === null) return;
  event.preventDefault();
  items[next].focus();
}
// A save asks for the version's name and notes first (the owner, 7. 12.): the name of the next version, the notes
// what changed against the version in that environment.
async function saveFrom(target) {
  closeSave(false);
  if (locked.value) return;
  // unchanged content stays on the newest version, with the name and notes it was made with (review of 7. 12.)
  if (!graphs.isDirty(graph)) {
    saving.value = { target, same: newestVersion, title: "", note: "" };
    return;
  }
  const deployed = target === "uat" ? loaded.value.uat : loaded.value.production;
  // the version there could not be read: no notes rather than "Added" for every step (review of 7. 12.)
  const theirs = deployed
    ? await api.version(props.workflow, deployed).then((answer) => answer.definition).catch(() => undefined)
    : null;
  saving.value = { target, same: null, title: t("Version {number}", { number: newestVersion + 1 }),
    note: notesOf(graphs.toDefinition(graph), theirs, t) };
}

function cancelSave() {
  saving.value = null;
  nextTick(focusSave);
}

// After the save the focus goes back to Save, once it may take it again (it is off while saving),
// unless something the save opened (a conflict's Changes) took it.
async function saveNamed(named) {
  const { target } = saving.value;
  saving.value = null;
  await save(target, named);
  await nextTick();
  if (!document.activeElement || document.activeElement === document.body) focusSave();
}

// Tidy up (plan 16, Task 6): the flow laid out again, one change (one Undo), then all of it in view.
async function tidyUp() {
  if (locked.value || !graph) return;
  if (tidy(graph, typeMap.value)) {
    changed();
    await nextTick();
    canvas.value?.fitView();
  } else {
    status.value = t("The flow is tidy already.");
  }
}

function onSetting({ name, value }) {
  changed(graphs.setSetting(graph, openStep.value, name, value));
}
// A step's credential (plan 21): its id in the node's credentials, by slot.
function onCredential({ slot, value }) {
  if (locked.value || !graph) return;
  changed(graphs.setCredential(graph, openStep.value, slot, value));
}

// Pinned data (plan 30): {step id: outputs}, kept with the workflow on the server (plan 53): a reload keeps them.
const pins = ref({});
async function loadPins() {
  if (locked.value) return; // only the editor's runs take pins
  try {
    pins.value = (await api.pins(props.workflow)).pins || {};
  } catch {
    pins.value = {};
  }
}
// Whether it was kept; a lost connection says so as a refused pin does (review of plans 51-54, M8).
async function keepPin(nodeId, outputs, fromRun = null) {
  const answer = await api.pin(props.workflow, nodeId, outputs, fromRun).catch(() => null);
  if (!answer) {
    status.value = t("The pinned data could not be kept. Try again.");
    return false;
  }
  if (answer.status !== 200) {
    status.value = answer.body?.problems?.[0]?.message || t("The pinned data could not be kept. Try again.");
    return false;
  }
  pins.value = { ...pins.value, [nodeId]: outputs };
  status.value = t("Pinned until you unpin it or save.");
  return true;
}
async function pinStep(nodeId) {
  let outputs;
  try {
    outputs = lastRun.value ? pinOf(await runs.step(lastRun.value.id, nodeId)) : null;
  } catch {
    status.value = t("The data of the step could not be read. Try again.");
    return;
  }
  if (!outputs) {
    status.value = t("Only a whole output of a step that succeeded pins.");
    return;
  }
  await keepPin(nodeId, outputs, lastRun.value.id);
}
// The step's output of the workflow's newest run that gave it whole, any environment (plan 75; the owner, 9. 12.:
// nobody types it by hand); the status says which run.
async function pinLastRun(nodeId) {
  const found = await api.lastRunOf(props.workflow, nodeId).catch(() => null);
  if (found?.status === 200 && !found.body.run) {
    status.value = t("No run has given this step's whole output yet.");
    return;
  }
  const outputs = found?.status === 200 ? await runs.step(found.body.run, nodeId).then(pinOf).catch(() => null) : null;
  if (!outputs) {
    status.value = t("The data of the step could not be read. Try again.");
    return;
  }
  if (await keepPin(nodeId, outputs, found.body.run)) {
    status.value = t("Pinned the output of run {number} of {when} until you unpin it or save.",
      { number: found.body.run, when: when(found.body.at) });
  }
}
// Data typed by hand in the step's window (plan 53): the window says a problem; a good one is pinned.
async function pinTyped(nodeId, text, reply) {
  const type = typeMap.value[graphs.findNode(graph, nodeId)?.type];
  const found = typedPin(text, type?.outputs || []);
  if (found.problem) {
    reply(t(found.problem));
    return;
  }
  const kept = await keepPin(nodeId, found.outputs);
  reply(kept ? "" : status.value);
}
async function unpinStep(nodeId) {
  const answer = await api.unpin(props.workflow, nodeId).catch(() => ({ status: 0 }));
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
  const found = { ...mergedMarks.value, ...(tick.value && graph ? customUpdates.stillUpdated(graph, updatedMarks.value) : {}) };
  for (const id of Object.keys(pins.value)) found[id] = "pinned";
  if (changesView.value && changesView.value.found) {
    for (const node of changesView.value.found.added) found[node.id] = "added";
    for (const change of changesView.value.found.changed) found[change.node.id] = "changed";
  }
  return found;
});

// The versions in UAT and production as the server has them now (after a refused save, a merge or
// a discard the bar would show old ones; review of plan 09, M2).
async function refreshVersions() {
  try {
    const read = await api.definition(props.workflow);
    loaded.value = { ...loaded.value, uat: read.uat_version, production: read.production_version, uatOn: read.uat_on,
      productionOn: read.production_on, authorGone: read.author_gone || [] };
  } catch {
    // the bar keeps what it had
  }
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
    changesView.value = { title: t("UAT (version {uat}) against production (version {production}).",
      { uat: loaded.value.uat, production: loaded.value.production }), conflict: false, number: loaded.value.production,
    uat: loaded.value.uat, theirs: production.definition, found, sections: [{ kind: "deployed", found }] };
    storeOpen.value = false;
  });
}

// The names of the packages of the version compared and of the editor's content (Changes, plan 38).
const packageNames = computed(() => Object.fromEntries([...(changesView.value?.theirs?.packages || []),
  ...(graph.definition.packages || [])].map((one) => [one.id, one.name])));

// Changes against a version: two ways (the editor and the version in production or UAT).
async function openChanges(number, title) {
  const theirs = (await api.version(props.workflow, number)).definition;
  const found = diff(graphs.toDefinition(graph), theirs);
  changesView.value = { title, conflict: false, number, theirs, found, sections: [{ kind: "compare", found }] };
  storeOpen.value = false;
  nameCredentials();
}

// The names of the credentials a change chose or took away, those the person may use (TODO: Changes left them
// out); one they may not use stays its id. Read once the panel is open: it shows ids until then.
async function nameCredentials() {
  const view = changesView.value;
  const types = new Set();
  for (const section of view?.sections || []) {
    for (const change of section.found.changed) {
      for (const one of change.credentials || []) {
        const slot = (typeMap.value[change.node.type]?.credentials || []).find((each) => each.name === one.slot);
        (slot?.types || []).forEach((type) => types.add(type));
      }
    }
  }
  if (!types.size) return;
  try {
    const found = await api.usableCredentials(props.workflow, [...types]);
    if (changesView.value === view) {
      changesView.value = { ...view, credentialNames: Object.fromEntries(found.choices.map((one) => [one.id, one.name])) };
    }
  } catch {
    // the ids stay
  }
}

// Changes against the version that runs (production; without one, UAT): E6.
async function compare() {
  const number = loaded.value.production || loaded.value.uat;
  if (!number) {
    status.value = t("Nothing to compare with yet.");
    return;
  }
  try {
    await openChanges(number, loaded.value.production ? t("Compared with production (version {number}).", { number })
      : t("Compared with UAT (version {number}).", { number }));
  } catch {
    status.value = t("The version could not be loaded. Try again.");
  }
}

// Somebody saved a newer version meanwhile: Changes against it, with Merge and Discard (E6).
// After a refused save: my changes since the version the editor started from, and theirs in the
// newer version - so Merge copies mine only, and their removals do not come back (review I4).
async function onConflict(conflict) {
  status.value = t("Not saved: a newer version was saved meanwhile.");
  try {
    const [base, newer] = await Promise.all([api.version(props.workflow, baseVersion),
      api.version(props.workflow, conflict.newer)]);
    const mine = diff(graphs.toDefinition(graph), base.definition);
    changesView.value = {
      title: t("{name} saved version {number} meanwhile ({when}).", { name: conflict.savedBy || "?",
        number: conflict.newer, when: when(conflict.savedAt) }),
      conflict: true, number: conflict.newer, start: baseVersion, theirs: newer.definition, found: mine,
      sections: [{ kind: "mine", found: mine }, { kind: "theirs", found: diff(newer.definition, base.definition) }],
    };
    storeOpen.value = false;
    nameCredentials();
  } catch {
    status.value = t("The version could not be loaded. Try again.");
  }
  refreshVersions();
}

function mergeChanges() {
  const view = changesView.value;
  const mine = graphs.toDefinition(graph);
  const merged = merge(view.theirs, mine, view.found, t(" (yours)"));
  const theirsIds = new Set(view.theirs.nodes.map((node) => node.id));
  graphs.replace(graph, merged, typeMap.value);
  if (view.conflict) baseVersion = view.number; // what is saved next builds on that version
  mergedMarks.value = Object.fromEntries(merged.nodes.filter((node) => !theirsIds.has(node.id)).map((node) => [node.id, "yours"]));
  // The panel stays, as a reminder of what the merge did not take over: my removals (E6), and the
  // connections I turned off or on between steps that were not copied (E7).
  const copied = new Set([...view.found.added, ...view.found.changed.map((change) => change.node)].map((node) => node.id));
  const notCopied = (edge) => !(copied.has(edge.from) && copied.has(edge.to));
  changesView.value = { merged: true, number: view.number, removed: view.found.removed, title: view.title, sections: [],
    edgesOff: view.found.edgesOff.filter(notCopied).length, edgesOn: view.found.edgesOn.filter(notCopied).length };
  status.value = t("Merged: your changes stand beside version {number}. Connect them and save.", { number: view.number });
  changed();
  refreshVersions();
}

function discardChanges() {
  const view = changesView.value;
  if (!window.confirm(t("Your changes will be lost. Load version {number}?", { number: view.number }))) return;
  graph = graphs.createGraph(view.theirs);
  baseVersion = view.number;
  changesView.value = null;
  mergedMarks.value = {};
  status.value = t("Version {number} is loaded.", { number: view.number });
  changed();
  refreshVersions();
}

function onDrop({ type, position }) {
  if (typeMap.value[type]) addStep(typeMap.value[type], position);
}

function onConnect({ from, output, to, input }) {
  changed(graphs.connect(graph, from, output, to, input, typeMap.value));
}

// Packages of steps (plan 38): Pack the selection, a frame's fold, name, move and Unpack, a step dropped in or out.
const PACK_REFUSED = { one_way_in: "Packing takes steps with one way in and one way out.",
  one_way_out: "Packing takes steps with one way in and one way out.", has_trigger: "A start cannot go into a package.",
  has_package: "These steps are in a package already.", empty: "Choose the steps to pack first.",
  has_loop_or_approval: "A Loop, an Approval or a Run package cannot go into a package." };
function packSelection() {
  if (locked.value) return;
  const made = packs.pack(graph, selection.value.nodes, typeMap.value, t("Package"));
  if (!made.ok) {
    status.value = t(PACK_REFUSED[made.reason]);
    return;
  }
  changed();
  // a package sees only its input and its own steps: say which expressions name a step across its frame
  if (made.across.length) {
    const names = made.across.map((id) => graphs.findNode(graph, id)?.name).filter(Boolean).join(", ");
    status.value = t("Packed. These steps name a step on the other side of the package frame: {steps}",
      { steps: names });
  }
  selection.value = { nodes: [made.runId], edges: [] };
  canvas.value?.select(selection.value);
}
// A package deleted whole, its steps and what runs it with it, once asked (the owner, 7. 12.).
function deletePackage(id) {
  if (locked.value) return;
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
  storeOpen.value = false;
  packs.newPackage(graph, storeAt || canvas.value?.centre() || { x: 0, y: 0 }, typeMap.value, t("Package"));
  changed();
}
// The step window of Run package chooses among this workflow's packages (kind package)
const packageChoices = computed(() => (definition.value.packages || []).map((one) => ({ value: one.id, label: one.name })));
function typeOf(node) {
  const type = typeMap.value[node.type];
  if (node.type !== "runPackage") return type;
  return { ...type, params: type.params.map((param) => (param.kind === "package"
    ? { ...param, kind: "choice", choices: [{ value: "", label: t("Choose a package") }, ...packageChoices.value] }
    : param)) };
}

function onMove({ id, position }) {
  changed(graphs.moveNode(graph, id, position));
}

function typing(target) {
  return target instanceof HTMLElement && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
}

// Delete and Backspace remove steps only from the canvas: not while a window or panel is open, and
// not with the focus anywhere else (a button, a field, the bar); review of plan 09, I1.
function onCanvas(target) {
  return target === document.body || (target instanceof Element && Boolean(target.closest(".editor-canvas")));
}

// The toolbar at a connection (design of the editor, E7): turn it off or on, or delete it.
function switchConnection(key) {
  if (!locked.value) changed(graphs.switchEdge(graph, key));
}

let removedByToolbar = null; // { key, depth }: an undo of just that brings it back selected (review M1)

function removeConnection(key) {
  if (locked.value) return;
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
  // a note's window or the editor's menu has the keys: nothing on the canvas behind it (review of plan 62)
  if (noting.value || event.target?.closest?.("[data-editor-menu]")) return;
  if (props.preview || where.value.tab !== "edit") return;
  if (event.key === "Escape" && storeOpen.value) {
    storeOpen.value = false;
    return;
  }
  if (event.key === "Escape" && !openStep.value && !changesView.value && selection.value.nodes.length) {
    selection.value = { nodes: [], edges: [] }; // the bar over the step goes with it (plan 19)
    canvas.value?.select(selection.value);
    return;
  }
  if (typing(event.target) || locked.value || !graph) return;
  const mod = event.ctrlKey || event.metaKey;
  const panelOpen = Boolean(openStep.value || storeOpen.value || changesView.value);
  if ((event.key === "Delete" || event.key === "Backspace") && !panelOpen && onCanvas(event.target)
      && (selection.value.nodes.length || selection.value.edges.length)) {
    event.preventDefault();
    if (packs.wholeIn(graph, selection.value.nodes).length) removeChosen();  // a package chosen whole goes whole
    else {
      changed(graphs.remove(graph, selection.value));
      selection.value = { nodes: [], edges: [] };
    }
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
    && !openStep.value && !storeOpen.value && !changesView.value;
}

function onCopy(event) {
  if (!clipboardHere(event) || !selection.value.nodes.length) return;
  const text = graphs.copySteps(graph, selection.value.nodes, window.location.origin);
  if (!text) return;
  event.preventDefault();
  event.clipboardData.setData("text/plain", text);
  if (event.type === "cut" && !locked.value) {
    changed(graphs.remove(graph, { nodes: selection.value.nodes }));
    selection.value = { nodes: [], edges: [] };
  }
}

function onPaste(event) {
  if (!clipboardHere(event) || locked.value) return;
  const added = graphs.pasteSteps(graph, event.clipboardData?.getData("text/plain") || "", typeMap.value,
    window.location.origin, canvas.value?.aim());  // where the mouse is on the canvas, else its middle (7. 12.)
  if (!added.length) return;
  event.preventDefault();
  changed();
  selection.value = { nodes: added, edges: [] }; // the pasted steps chosen, to move them on together
  canvas.value?.select(selection.value);
}

function onLeave(event) {
  // A field typed into but not left yet makes its change now (review of plan 09, I2).
  if (document.activeElement instanceof HTMLElement && document.activeElement !== document.body) {
    document.activeElement.blur();
    changed();
  }
  if (props.preview || !graph) return;
  if (!graphs.isDirty(graph)) {
    // back as saved (Undo) a moment ago: the draft the server still holds goes now (review of 7. 12.)
    if (keeper?.holds()) api.discardDraft(props.workflow, true).catch(() => null);
    return;
  }
  // the changes are kept as a draft (the owner, 7. 12.): what waits goes now; only one too large for that asks
  const content = graphs.toDefinition(graph);
  const body = { base_version: baseVersion, definition: content };
  if (!keeper || !fitsLeaving(body)) {
    event.preventDefault();
    event.returnValue = ""; // the browser asks with its own words
    return;
  }
  api.keepDraft(props.workflow, body, true).catch(() => null);
}

// The draft the editor had kept, back (the owner, 7. 12.), unless it is what is saved.
async function restoreDraft(read) {
  const kept = await api.readDraft(props.workflow).then((answer) => answer.draft).catch(() => null);
  keeper = createDraftKeeper({ delay: 1200, hadDraft: Boolean(kept),
    keep: (content, base) => api.keepDraft(props.workflow, { base_version: base, definition: content }),
    discard: () => api.discardDraft(props.workflow) });
  if (!kept) return;
  if (JSON.stringify(kept.definition) === JSON.stringify(read.definition)) {  // what is saved: nothing to bring back
    keeper.changed({ dirty: false, content: read.definition, base: read.version });
    return;
  }
  graphs.replace(graph, kept.definition, typeMap.value);
  baseVersion = kept.base_version;  // a version saved meanwhile: a save offers the merge (E6)
  draftBack.value = { at: kept.updated_at, newer: kept.base_version !== read.version ? read.version : null };
}

// Discard: the draft goes, the editor shows what is saved.
async function discardDraft() {
  await keeper?.saved();  // a draft on its way first, so the DELETE comes after it (review of 7. 12.)
  await api.discardDraft(props.workflow).catch(() => null);
  graphs.replace(graph, savedContent, typeMap.value);
  graphs.markSaved(graph);
  baseVersion = newestVersion;
  draftBack.value = null;
  changed();
}

watch(tick, () => {
  if (!keeper || !graph || locked.value || props.preview) return;
  keeper.changed({ dirty: graphs.isDirty(graph), content: graphs.toDefinition(graph), base: baseVersion });
});

// A saved version opened read-only (plan 30: /workflows/<id>/editor?version=<n>): the canvas and each step's window
// show it, nothing changes it; Back to the editor opens the newest again.
const viewing = ref(Number(new URLSearchParams(window.location.search).get("version")) || null);
const locked = computed(() => props.readOnly || viewing.value !== null);

onMounted(async () => {
  window.addEventListener("keydown", onKey);
  for (const kind of ["copy", "cut"]) window.addEventListener(kind, onCopy);
  window.addEventListener("paste", onPaste);
  window.addEventListener("beforeunload", onLeave);
  window.addEventListener("popstate", onPopState);
  window.addEventListener("pointerdown", onPointerDown);
  sayWhatWasSaved();
  try {
    const [kinds, read] = await Promise.all([api.nodeTypes(), api.definition(props.workflow)]);
    types.value = kinds.items;
    // One who may run but not edit runs the UAT version (plan 21): the canvas shows that one, so what
    // runs and Run to this step are what they see.
    let content = read.definition;
    if (viewing.value !== null) {
      content = (await api.version(props.workflow, viewing.value)).definition;
    } else if (locked.value && props.mayRun && read.uat_version && read.uat_version !== read.version) {
      content = (await api.version(props.workflow, read.uat_version)).definition;
      status.value = t("This is the UAT version: the one Run runs.");
    }
    graph = graphs.createGraph(content);
    loaded.value = { uat: read.uat_version, production: read.production_version, uatOn: read.uat_on,
      productionOn: read.production_on, version: read.version, authorGone: read.author_gone || [] };
    baseVersion = read.version;
    newestVersion = read.version;
    savedContent = read.definition;
    if (!locked.value && !props.preview) await restoreDraft(read);
    state.value = "ready";
    changed();
    listenFromAddress();
    findLastRun();
    loadPins();
  } catch {
    state.value = "failed";
  }
});

onBeforeUnmount(() => {
  window.clearTimeout(runTimer);
  window.removeEventListener("keydown", onKey);
  for (const kind of ["copy", "cut"]) window.removeEventListener(kind, onCopy);
  window.removeEventListener("paste", onPaste);
  window.removeEventListener("beforeunload", onLeave);
  window.removeEventListener("popstate", onPopState);
  window.removeEventListener("pointerdown", onPointerDown);
  window.clearTimeout(listenTimer);
  window.clearTimeout(relistenTimer);
});
</script>

<template>
  <div v-if="preview" class="editor-preview" :title="t('Open the editor')" @click="openEditor">
    <Canvas v-if="state === 'ready'" class="editor-canvas" :definition="definition" :types="typeMap" :read-only="true"
            :still="true" :drag-type="DRAG_TYPE" />
    <p v-if="state === 'ready' && !definition.nodes.length" class="editor-empty">{{ t("No steps yet.") }}</p>
  </div>
  <div v-else class="editor" :class="{ 'is-read-only': locked, 'is-embedded': embed }">
    <header v-if="!embed" class="editor-bar">
      <a class="btn icon ghost editor-back" :href="back" :aria-label="t('Back to the workflow')" :title="t('Back to the workflow')">←</a>
      <div class="editor-title">
        <h1>{{ name }}</h1>
        <p class="editor-where">
          <a v-if="projectHref" class="project-chip" :href="projectHref">{{ project }}</a>
          <span v-else class="project-chip">{{ project }}</span>
          <span class="env-pills">
            <span v-for="pill in pills" :key="pill.kind" class="env-pill"
                  :class="[`env-${pill.kind}`, { 'env-off': !pill.on }]"><span v-if="pill.kind !== 'none'" class="env-dot"
                  aria-hidden="true"></span>{{ pill.text }}<template v-if="!pill.on"> · {{ t("off#an environment") }}</template></span>
          </span>
          <!-- plan 82: the author of a version that runs is turned off or deleted; it runs on, and asks for a new one -->
          <span v-if="loaded.authorGone?.length" class="badge badge-warn" data-author-gone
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
      <div v-if="where.tab === 'edit'" class="editor-tools">
        <span class="editor-run">
          <!-- one main action in the bar (the review of the GUI, 4. 12.): Save; Run is the main one where nothing saves -->
          <button v-if="mayRun" type="button" class="btn small" :class="{ primary: locked }" data-run-button :disabled="busy"
                  @click="startRun()"><Icon :path="PLAY" filled :size="14" /> {{ t("Run") }}</button>
          <span v-if="runChoice" class="editor-run-choice" role="group" :aria-label="t('Start with')">
            <button v-for="node in triggers" :key="node.id" type="button" class="btn small" :data-run-start="node.id"
                    @click="startRun(node.id)">{{ node.name }}</button>
          </span>
          <span v-if="runToChoice" class="editor-run-choice" role="group" :aria-label="t('Start with')" data-run-to-choice>
            <button v-for="node in runToChoice.starts" :key="node.id" type="button" class="btn small"
                    :data-run-to-start="node.id" @click="runTo(runToChoice.step, node.id, runToChoice.before)">{{ node.name }}</button>
          </span>
        </span>
        <template v-if="viewing">
          <span class="badge" data-viewing>{{ t("Version {number}, read only", { number: viewing }) }}</span>
          <a class="btn small" :href="`/workflows/${workflow}/editor`" data-viewing-back>{{ t("Back to the editor") }}</a>
        </template>
        <span v-else-if="locked" class="badge">{{ t("Read only") }}</span>
        <template v-else>
          <!-- One Save that drops down: to UAT or to production (the owner, 28. 11.; plan 17). -->
          <span ref="saveMenu" class="save-menu" @focusout="onSaveFocusOut" @keydown.esc="saveOpen && closeSave(true)">
            <button type="button" class="btn small primary" data-save-menu aria-haspopup="menu" :aria-expanded="saveOpen"
                    :disabled="busy" @click="toggleSave">{{ t("Save") }} <span aria-hidden="true">▾</span></button>
            <span v-if="saveOpen" class="save-menu-list" role="menu" :aria-label="t('Save')" @keydown="onSaveKey">
              <button type="button" role="menuitem" class="btn small" data-save="uat" :disabled="busy"
                      @click="saveFrom('uat')">{{ t("Save to UAT") }}</button>
              <button type="button" role="menuitem" class="btn small primary" data-save="production" :disabled="busy"
                      @click="saveFrom('production')">{{ t("Save to production") }}</button>
            </span>
          </span>
          <button type="button" class="btn small" data-add-step @click="openStore(null)">+ {{ t("Add a step") }}</button>
          <button type="button" class="btn small ghost" data-import-steps
                  :title="t('Put in the steps of a file: the export of a workflow or of steps, also one of n8n.')"
                  @click="stepsFileInput?.click()">{{ t("Import steps") }}</button>
          <input ref="stepsFileInput" type="file" class="sr-only" accept=".json,application/json" tabindex="-1"
                 aria-hidden="true" data-import-steps-file @change="importSteps">
          <button v-if="selection.nodes.length" type="button" class="btn small" data-pack
                  :title="t('Pack the chosen steps into a package: a frame of their own that the step Run package runs.')" @click="packSelection">
            {{ t("Pack into a package") }}</button>
          <button type="button" class="btn small ghost" data-changes @click="compare">{{ t("Changes") }}</button>
        </template>
        <span v-if="!preview" ref="exportMenu" class="save-menu" @keydown.esc="exportOpen = false">
          <button type="button" class="btn small ghost" data-export-menu aria-haspopup="menu" :aria-expanded="exportOpen"
                  @click="exportOpen = !exportOpen">{{ t("Export") }} <span aria-hidden="true">▾</span></button>
          <span v-if="exportOpen" class="save-menu-list" role="menu" :aria-label="t('Export')">
            <a role="menuitem" class="btn small" data-export="structure" :href="exportAddress(true)" download
               @click="exportOpen = false">{{ t("Only the structure") }}</a>
            <a role="menuitem" class="btn small" data-export="settings" :href="exportAddress(false)" download
               @click="exportOpen = false">{{ t("With the settings of the steps") }}</a>
            <template v-if="selection.nodes.length">
              <button type="button" role="menuitem" class="btn small" data-export="chosen-structure"
                      @click="exportChosen(true)">{{ t("The chosen steps, only the structure") }}</button>
              <button type="button" role="menuitem" class="btn small" data-export="chosen-settings"
                      @click="exportChosen(false)">{{ t("The chosen steps with their settings") }}</button>
            </template>
          </span>
        </span>
        <button v-if="unfinished.length" type="button" class="btn small ghost editor-unfinished" data-unfinished
                :title="t('Show the next step that misses something')" @click="showNextUnfinished">
          {{ tn("{count} steps are not finished", unfinished.length) }}</button>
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
    <NoteWindow v-if="noting" :steps="definition.nodes.map((one) => ({ id: one.id, name: one.name }))"
                :note="noting.note" :step="noting.step" :at="noting.at" @save="saveNote" @remove="removeNoting"
                @cancel="noting = null" />
    <SaveDialog v-if="saving" :target="saving.target" :same="saving.same" :title="saving.title" :note="saving.note"
                :busy="busy"
                @save="saveNamed" @cancel="cancelSave" />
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
      <template v-else-if="listening?.problem">{{ listening.problem }}</template>
      <template v-else>{{ status }}<template v-if="lastRun && status && !lastRun.debug">
      <a class="editor-run-link" :href="runHref" @click.prevent="goTab('runs', lastRun.id)">{{ t("Open the run") }}</a></template></template></p>
    <ApprovalAnswer v-if="where.tab === 'edit' && lastRun && waitingOf(lastRun)?.mayAnswer" :run="lastRun.id"
                    @answered="follow(lastRun.id)" />
    <div class="editor-body">
      <p v-if="state === 'loading'" class="editor-note">{{ t("Loading…") }}</p>
      <p v-else-if="state === 'failed'" class="editor-note" role="alert">{{ t("The editor could not load the workflow. Reload the page.") }}</p>
      <div v-else-if="where.tab === 'runs'" class="runs-tab">
        <RunsList ref="runsList" :workflow="workflow" :chosen="where.run" @pick="(id) => goTab('runs', id)"
                  @loaded="onRunsLoaded" />
        <RunCanvas v-if="where.run" :workflow="workflow" :run="where.run" :types="typeMap"
                   :may-run="mayRun" :may-edit="!locked" @changed="runsList?.refresh()" />
        <!-- no run chosen (none, or none matches): the list says so; here only the way back (the owner, 3. 12.: the two
             sentences were drawn over each other) -->
        <p v-else-if="!embed" class="runs-empty">
          <a :href="locationOfTab(workflow, { tab: 'edit', run: null })" @click.prevent="goTab('edit')">{{ t("Back to the editor") }}</a></p>
      </div>
      <template v-else>
        <Canvas ref="canvas" class="editor-canvas" :definition="definition" :types="typeMap" :read-only="locked"
                :drag-type="DRAG_TYPE" :may-run-to="mayRun" @node-run-to="runTo"
                @pane-click="openStore" @drop="onDrop" @connect="onConnect" @node-move="onMove" @nodes-move="(positions) => changed(graphs.moveAll(graph, positions))"
                :warnings="warnings" :missing="missing" :marks="marks" :mark-labels="markLabels" :mark-actions="markActions"
                @node-unmark="unpinStep" @node-switch="(id) => !locked && changed(graphs.switchStep(graph, id))"
                @node-remove="removeStep" @node-open="(id) => { storeOpen = false; openStep = id; }"
                @selection="choose" @edge-switch="switchConnection"
                @selection-pack="packSelection" @selection-switch="(ids) => !locked && changed(graphs.switchSteps(graph, ids))"
                @selection-remove="removeChosen"
                @edge-remove="removeConnection" :run="runLayer"
                @package-fold="({ id, folded }) => changed(packs.fold(graph, id, folded, canvas?.sizeOf, canvas?.headOf))" @package-rename="renamePackage"
                @package-unpack="unpackPackage" @package-delete="deletePackage" @package-move="({ id, dx, dy }) => changed(packs.moveFrame(graph, id, dx, dy))"
                @node-package="({ id, packageId }) => changed(packs.joinPackage(graph, id, packageId, { quiet: true }))"
                @menu-action="onMenuAction" @note-move="({ id, position }) => !locked && changed(notes.moveNote(graph, id, position))" />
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
        <StepStore v-if="storeOpen" :types="customUpdates.newestOnly(types)" :drag-type="DRAG_TYPE"
                   @add="(type) => addStep(type)" @close="storeOpen = false" @new-package="newPackage" />
        <VersionsPanel v-if="versionsOpen" :workflow="workflow" :may-edit="!locked" @close="versionsOpen = false"
                       @compare="compareVersion" @restore="restoreVersion" @compare-deployed="compareDeployed" />
        <ChangesPanel v-if="changesView" :view="changesView" :read-only="locked" :types="typeMap"
                      :package-names="packageNames" @close="changesView = null"
                      @show="(id) => canvas?.show(id)" @merge="mergeChanges" @discard="discardChanges" />
        <SettingsWindow v-if="openNode && typeMap[openNode.type]" :key="openNode.id" :node="openNode"
                        :type="typeOf(openNode)" :read-only="locked"
                        :problems="problemsOf(openNode.id)"
                        :run="lastRun" :files="lastRun ? `/workflows/${workflow}/runs/${lastRun.id}/files` : ''"
                        :steps="definition.nodes" :workflow="workflow" :origin="origin"
                        :switches="{ uat: loaded.uatOn, production: loaded.productionOn }"
                        :may-listen="mayRun" :listening="listening && listening.node === openNode.id ? listening : null"
                        :may-preview="!locked" :edges="definition.edges"
                        @run-before="runTo(openNode.id, null, true)"
                        @listen="listen(openNode.id)" @stop-listening="stopListening"
                        @change="onChange" @setting="onSetting" @credential="onCredential" @rename="onRename" @close="openStep = null"
                        @remove="removeOpen" :pins="pins"
                        @pin="pinStep(openNode.id)" @pin-last="pinLastRun(openNode.id)" @unpin="unpinStep(openNode.id)"
                        @pin-typed="(text, reply) => pinTyped(openNode.id, text, reply)"
                        :before="openNeighbours.before" :after="openNeighbours.after" :arrived-by="arrivedBy" @go="(id, side) => goNeighbour(id, side, (one) => (openStep = one))" />
      </template>
    </div>
  </div>
</template>


