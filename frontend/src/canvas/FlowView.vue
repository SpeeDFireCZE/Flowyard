<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The flow of the canvas (see Canvas.vue): makes the flow's store (setupVueFlow, with the
     library's defaults: pan by drag, zoom by wheel and pinch; on a touch screen the pinch is the
     page's), draws the definition's steps and
     connections and reports what the reader does, in the flow's coordinates. -->
<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from "vue";
import { VueFlow, setupVueFlow } from "@xyflow/vue";
import FlowMap from "./FlowMap.vue";
import StepNode from "./StepNode.vue";
import PackageFrame from "./PackageFrame.vue";
import NoteCard from "./NoteCard.vue";
import EditorMenu from "./EditorMenu.vue";
import { longPress, menuItems } from "./editorMenu.js";
import { NOTE_HEIGHT, NOTE_ID, NOTE_WIDTH, notePlace, stuckNotePlaces } from "./notesLayout.js";
import { PACKAGE_ACTIONS } from "./packageActions.js";
import { frameOf, members, packageAt, wholeIn } from "../packages.js";
import { STEP_SIZE, caseLabels, edgeKey, outputsOf } from "../graph.js";
import StepEdge from "./StepEdge.vue";
import Icon from "./Icon.vue";
import { BIN, PACK, POWER } from "./icons.js";
import { EDGE_ACTIONS } from "./edgeActions.js";
import { STEP_ACTIONS } from "./stepActions.js";
import { iconOfType } from "./stepIcons.js";
import { readerMoved, shouldRefit } from "./refit.js";
import { t } from "../texts.js";
import { scheduleLabel } from "../cron.js";
import { touchFirst } from "../touch.js";
import { moveFor } from "../motion.js";

const props = defineProps({
  definition: { type: Object, required: true },
  types: { type: Object, required: true },
  readOnly: { type: Boolean, default: false },
  still: { type: Boolean, default: false }, // the preview of the workflow's page: no pan, zoom or keys
  marks: { type: Object, default: () => ({}) },
  markLabels: { type: Object, default: () => ({}) },
  // {mark: what a click on its label does, for a screen reader}: the label is a button (plan 30: Unpin, one click)
  markActions: { type: Object, default: () => ({}) },
  warnings: { type: Object, default: () => ({}) },
  missing: { type: Object, default: () => ({}) }, // what a step misses, by its labels (plan 57)
  outputLabels: { type: Object, default: () => ({}) },
  dragType: { type: String, required: true },
  // A run drawn over the flow (run/overlay.js): {nodes: {id: {status, inputCount, outputCount, text}},
  // edges: {key: count}}; null draws none.
  run: { type: Object, default: null },
  mayRunTo: { type: Boolean, default: false }, // the bar over a clicked step offers Run to this step (plan 19)
});
const emit = defineEmits(["node-remove", "node-switch", "node-unmark", "node-move", "nodes-move", "connect", "pane-click", "node-open", "selection", "drop", "edge-switch",
  "edge-remove", "node-run-to", "package-fold", "package-rename", "package-unpack", "package-move", "node-package",
  "selection-pack", "selection-switch", "selection-remove", "package-delete", "note-move", "menu-action"]);
// A package's frame (plan 38): its head folds, renames and unpacks it.
// Read only (a run, a version, a viewer), a fold is how one looks at it: kept here, never a change (review of plan 38)
const viewFolds = ref({});
function shownDefinition() {
  if (!props.readOnly || !Object.keys(viewFolds.value).length) return props.definition;
  return { ...props.definition, packages: (props.definition.packages || [])
    .map((one) => (one.id in viewFolds.value ? { ...one, folded: viewFolds.value[one.id] } : one)) };
}
// The packages chosen whole (all their steps chosen): their frames marked as a chosen step is (the owner, 7. 12.).
const chosenPackages = computed(() => wholeIn({ definition: props.definition }, chosen.value));
provide(PACKAGE_ACTIONS, { readOnly: computed(() => props.readOnly), chosen: chosenPackages,
  fold: (id, folded) => (props.readOnly ? (viewFolds.value = { ...viewFolds.value, [id]: folded })
    : emit("package-fold", { id, folded })), rename: (id, name) => emit("package-rename", { id, name }),
  unpack: (id) => emit("package-unpack", id), remove: (id) => emit("package-delete", id),
  zoom: () => viewport.value.zoom, moving: frameMoving, moved: frameMoved, measured: headMeasured });
// The widths of the frames' heads as drawn (PackageFrame): a frame is never narrower (the owner, 7. 12.).
const headWidths = {};
const headOf = (id) => headWidths[id] || 0;
function headMeasured(id, width) {
  if (!width || Math.abs((headWidths[id] || 0) - width) < 1) return;
  headWidths[id] = width;
  if (dragging || framed) redrawAfterDrag = true;
  else drawNextFrame();
}
const FRAME = "package:"; // a frame's id on the canvas: never a step's
function isFrame(id) {
  return id.startsWith(FRAME);
}
const NOTE = NOTE_ID; // a sticky note's id on the canvas (plan 62)
function isNote(id) {
  return id.startsWith(NOTE);
}
// The toolbar of a selected connection (StepEdge) reports here (design of the editor, E7).
// The steps chosen now (a box, Ctrl or Shift and a click): over two or more a bar of their own, and a connection
// chosen with them shows no bar of its own (the owner, 7. 12.: it hid half under the box).
const chosen = ref([]);
let chosenEdges = 0;
provide(EDGE_ACTIONS, { readOnly: computed(() => props.readOnly), switchEdge: (id) => emit("edge-switch", id),
  remove: (id) => emit("edge-remove", id), alone: computed(() => chosen.value.length === 0) });
// A click on a step one edits, or may run to (a runner's read-only canvas; review of plan 19, I4), shows a
// bar over it: Run to this step, and Edit (Open the step when read-only); a double click opens it at once.
// On the other read-only canvases (a run's) a click opens the step's window, as before.
const bar = computed(() => !props.still && (!props.readOnly || props.mayRunTo));
// The step the pointer is over (the owner, 4. 12.): one bar at a time, so two never cover each other (review I2).
const hovered = ref(null);
provide(STEP_ACTIONS, { bar, hovered, readOnly: computed(() => props.readOnly), mayRunTo: computed(() => props.mayRunTo),
  runTo: (id) => emit("node-run-to", id), edit: (id) => emit("node-open", id), unmark: (id) => emit("node-unmark", id),
  switchOff: (id) => emit("node-switch", id), remove: (id) => { hovered.value = null; emit("node-remove", id); } });
function onNodeClick(event) {
  if (!bar.value && !isFrame(event.node.id) && !isNote(event.node.id)) emit("node-open", event.node.id);
}
const { screenToFlowPosition, fitView, zoomIn, zoomOut, getInternalNode, viewport, setCenter, updateNodeInternals } =
  setupVueFlow();
let hiddenBefore = new Set();  // the steps a folded package hid at the last draw
const paneSize = ref({ width: 0, height: 0 });  // the canvas's size on the page (the map's view box)
// A step's size as the canvas measured it (a long name makes it wider): a package's frame holds it whole.
function sizeOf(id) {
  const measured = getInternalNode(id)?.measured;
  return measured?.width && measured?.height ? measured : null;
}
const wrapper = ref(null);
const FIT = { padding: 0.2, maxZoom: 1.2 }; // when it opens and by Fit to view
// No link of the library in the corner (TODO: it stood in the Tab order with an English label). Its MIT licence does
// not ask for it and its authors leave it to the user; Flowyard credits Vue Flow (xyflow) in NOTICE instead.
const NO_ATTRIBUTION = { hideAttribution: true };
// Several steps at once (TODO, 3. 12.): Ctrl or Cmd and a click adds or takes a step; Shift and a drag draws a box.
const MULTI = ["Control", "Meta"];
// Fit when it opens only a flow that has steps: an empty one would be fitted to its first step,
// which would then not stay where the canvas was clicked (review of plan 10, I3).
const fitOnOpen = props.definition.nodes.length > 0;

// On a touch screen two fingers zoom the page, not the canvas; + and - zoom the canvas (the owner,
// 28. 11.; plan 17, Task 3). The canvas lets the browser pinch (touch-action: pinch-zoom, App.vue) and
// a touch with two fingers or more never reaches the library: it would take it and stop the browser.
// The end of a touch goes through, so the library ends what one finger began.
const fingers = touchFirst();
// The owner, 7. 12.: the left button draws a box that chooses steps (to pack or copy them); 8. 12.: the wheel (the
// middle button) moves the canvas, the right button opens the editor's menu (plan 62); a finger still moves it.
const PAN_BUTTONS = fingers ? true : [1];
let pinching = false;
function onTouch(event) {
  if (!fingers) return;
  if (event.touches.length > 1) pinching = true;
  if (pinching) event.stopPropagation();
}
function onTouchEnd(event) {
  if (!event.touches.length) pinching = false;
}

// The library keeps its own copy (v-model): it selects and moves steps there while the reader
// drags; what is done is reported (node-move, connect, ...), and each change of the definition
// draws the copy again, keeping what was selected.
const nodes = ref([]);
const edges = ref([]);

// What the library is given for a step or a connection, without its own fields (measures, ...).
function same(before, next) {
  return Object.keys(next).every((key) => JSON.stringify(before[key]) === JSON.stringify(next[key]));
}

// A step or connection that did not change keeps the library's object, and so its measures: given a
// new one, the library would measure every step again and draw no connection until then, so the
// canvas blinked on every change (and with it the toolbar of a connection, design of the editor, E7).
function keep(known, next) {
  const before = known.get(next.id);
  return before && same(before, next) ? before : next;
}

function draw() {
  const definition = shownDefinition();
  const selected = new Set([...nodes.value.filter((node) => node.selected).map((node) => node.id),
    ...edges.value.filter((edge) => edge.selected).map((edge) => edge.id)]);
  const knownNodes = new Map(nodes.value.map((node) => [node.id, node]));
  const knownEdges = new Map(edges.value.map((edge) => [edge.id, edge]));
  // packages' frames first, behind their steps; a folded one's steps and connections hidden (plan 38)
  const packages = definition.packages || [];
  const folded = new Set(packages.filter((one) => one.folded).map((one) => one.id));
  const frames = packages.map((one) => {
    const box = frameOf({ definition }, one.id, sizeOf, headOf);
    // moved by its head only, by the frame itself (frameMoving): a finger that misses a step's dot inside it moves
    // the canvas, never the package; a click on it or a box around it chooses the package with all its steps
    return keep(knownNodes, { id: `${FRAME}${one.id}`, type: "package", position: { x: box.x, y: box.y }, zIndex: -1,
      style: { width: `${box.width}px`, height: `${box.height}px` }, selectable: !props.readOnly, connectable: false,
      draggable: false, selected: selected.has(`${FRAME}${one.id}`),
      data: { packageId: one.id, name: one.name, folded: Boolean(one.folded),
        count: members({ definition }, one.id).length } });
  });
  const hidden = new Set(definition.nodes.filter((node) => folded.has(node.package)).map((node) => node.id));
  // Steps shown again (a package unfolded): their handles measured anew once drawn, else their connections stayed
  // undrawn (the owner, 7. 12.)
  const shownAgain = [...hiddenBefore].filter((id) => !hidden.has(id));
  hiddenBefore = hidden;
  if (shownAgain.length) nextTick(() => window.requestAnimationFrame(() => updateNodeInternals(shownAgain)));
  nodes.value = [...frames, ...definition.nodes.map((node) => {
    const type = props.types[node.type] || { label: node.type, group: "action", inputs: ["main"], outputs: ["main"] };
    return keep(knownNodes, {
      id: node.id, type: "step", position: { x: node.position[0], y: node.position[1] }, selected: selected.has(node.id),
      hidden: hidden.has(node.id),
      data: { name: node.name, label: scheduleLabel(node, type), group: type.group, inputs: type.inputs, outputs: outputsOf(node, type),
        outputLabels: { ...props.outputLabels, ...(type.output_labels || {}), ...caseLabels(node, type) },
        inputLabels: type.input_labels || {},
        icon: iconOfType({ ...type, type: node.type }), mark: props.marks[node.id] || "",
        badge: props.markLabels[props.marks[node.id]] || "", badgeAction: props.markActions[props.marks[node.id]] || "",
        off: node.settings?.disabled === true,  // turned off (the owner, 4. 12.): drawn faded, its bar turns it on
        warn: props.warnings[node.id] || "", missing: props.missing[node.id] || "", run: props.run ? props.run.nodes[node.id] || null : null },
    });
  })];
  nodes.value = [...nodes.value, ...noteNodes(definition, hidden, knownNodes)];
  edges.value = definition.edges.map((edge) => {
    const id = edgeKey(edge);
    const ran = props.run ? props.run.edges[id] ?? { count: 0, label: "" } : null;
    let count = null;
    if (ran !== null) count = typeof ran === "number" ? ran : ran.count;
    const classes = [];
    if (edge.disabled) classes.push("step-edge-off");
    if (count !== null) classes.push(count ? "step-edge-ran" : "step-edge-idle");
    return keep(knownEdges, { id, type: "step", source: edge.from, sourceHandle: edge.output, target: edge.to,
      targetHandle: edge.input, selected: selected.has(id), hidden: hidden.has(edge.from) || hidden.has(edge.to),
      data: { disabled: Boolean(edge.disabled), count, label: ran && typeof ran === "object" ? ran.label : "" },
      class: classes.join(" ") });
  });
}

// The sticky notes (plan 62): a stuck one against its step's side as the step is drawn now (not of a step a folded
// package hides), a free one where it lies; only a free one is dragged, by one who may edit.
function noteNodes(definition, hidden, knownNodes) {
  const steps = new Map(definition.nodes.map((node) => [node.id, node]));
  return (definition.notes || []).flatMap((note) => {
    const id = `${NOTE}${note.id}`;
    const size = sizeOf(id) || { width: NOTE_WIDTH, height: NOTE_HEIGHT };
    let position;
    if (note.step) {
      const step = steps.get(note.step);
      if (!step || hidden.has(step.id)) return [];
      const box = { x: step.position[0], y: step.position[1], ...(sizeOf(step.id) || STEP_SIZE) };
      position = notePlace(note.side, box, size);
    } else {
      position = { x: note.position[0], y: note.position[1] };
    }
    return [keep(knownNodes, { id, type: "note", position, zIndex: 1, selectable: false, connectable: false, focusable: false,
      draggable: !props.readOnly && !note.step, data: { id: note.id, text: note.text, stuck: Boolean(note.step) } })];
  });
}

// A step or a frame being dragged (declared before the watch below, which reads them as the canvas starts: review of
// plan 61, a ReferenceError on every page with a canvas): no redraw from the definition meanwhile, it would put what
// is dragged back (the owner, 7. 12.); one comes after it instead.
let framed = null;  // {id, frame: {x, y}, steps: {id: [x, y]}, dx, dy}
let dragging = false;
let redrawAfterDrag = false;
function drawUnlessDragged() {
  if (dragging || framed) redrawAfterDrag = true;
  else draw();
}
// On the next frame of the screen, unless a drag began meanwhile.
function drawNextFrame() {
  window.requestAnimationFrame(() => { if (!dragging && !framed) draw(); });
}
// Drawn again as the definition or what it shows changes: not while a step or a frame is dragged (review of plan 61,
// M9: a run's layer or a mark that changed put the step being dragged back), once it is let go. The words of the marks
// by what they say (an object made anew each time would draw the canvas again: a frame being dragged went back to
// where it was).
watch(() => [props.definition, viewFolds.value, props.types, props.marks, JSON.stringify(props.markLabels),
  JSON.stringify(props.markActions), props.warnings, props.outputLabels, props.run], drawUnlessDragged,
{ immediate: true });

// A frame dragged by its head (PackageFrame, the owner, 7. 12.): the canvas moves it and its steps as the pointer
// goes, from where they were when it began; the definition changes once at the end, one step of Undo. The library
// does not drag a frame (after a first move it drew a second one only when it was let go, and a miss panned).
let frameStep = 0;  // the next frame of the screen that draws the move
function frameMoving(packageId, dx, dy) {
  if (!framed || framed.id !== packageId) {
    const box = frameOf({ definition: props.definition }, packageId, sizeOf, headOf);
    framed = { id: packageId, frame: { x: box.x, y: box.y },
      steps: Object.fromEntries(props.definition.nodes.filter((node) => node.package === packageId)
        .map((node) => [node.id, node.position])) };
  }
  framed.dx = dx;
  framed.dy = dy;
  if (!frameStep) frameStep = window.requestAnimationFrame(drawFrameMove);
}

// All of the frame's places at once, once a frame of the screen (the owner, 7. 12.: with a step at a time, some of
// them, its input and output, jumped only when it was let go).
function drawFrameMove() {
  frameStep = 0;
  if (!framed) return;
  const { dx, dy, frame, steps, id } = framed;
  const frameId = `${FRAME}${id}`;
  // the notes stuck to its steps go along (the owner, 8. 12.: they jumped once it was let go)
  const notes = stuckNotePlaces(props.definition.notes || [],
    new Map(Object.entries(steps).map(([step, at]) => [step, { x: at[0] + dx, y: at[1] + dy }])), sizeOf, STEP_SIZE);
  nodes.value = nodes.value.map((node) => {
    if (node.id === frameId) return { ...node, position: { x: frame.x + dx, y: frame.y + dy } };
    if (notes.has(node.id)) return { ...node, position: notes.get(node.id) };
    const at = steps[node.id];
    return at ? { ...node, position: { x: at[0] + dx, y: at[1] + dy } } : node;
  });
}

function frameMoved(packageId, dx, dy) {
  window.cancelAnimationFrame(frameStep);
  frameStep = 0;
  framed = null;
  afterDrag();
  if (Math.round(dx) || Math.round(dy)) emit("package-move", { id: packageId, dx: Math.round(dx), dy: Math.round(dy) });
  else draw();  // nothing moved (a drag given up: review of plan 61, M10): the frame and its steps back in place
}

// Several chosen steps dragged together move as one change of the editor, one Undo (TODO, 3. 12.).
function onDragStart(event) {
  dragging = true;
  // The chosen steps dragged: the hidden steps of a folded package chosen with them go along (by as much as the step
  // held), so the package is where its frame was let go when it is unfolded.
  const held = event?.node || event?.nodes?.[0];
  const hiddenChosen = nodes.value.filter((node) => node.hidden && chosen.value.includes(node.id));
  carried = held && chosen.value.includes(held.id) && hiddenChosen.length
    ? { id: held.id, from: { ...held.position },
      steps: Object.fromEntries(hiddenChosen.map((node) => [node.id, { ...node.position }])) }
    : null;
}
let carried = null;  // {id: the step held, from: where it was, steps: {id: where each hidden one was}}
function carriedNow() {
  if (!carried) return {};
  const held = nodes.value.find((node) => node.id === carried.id);
  if (!held) return {};
  const dx = held.position.x - carried.from.x;
  const dy = held.position.y - carried.from.y;
  return Object.fromEntries(Object.entries(carried.steps).map(([id, at]) => [id, { x: at.x + dx, y: at.y + dy }]));
}

// While steps are dragged (one, or the chosen ones together), the frames of their packages drawn around where they
// are now, and the notes stuck to them against them, once a frame of the screen (the owner, 7. 12.: the frame stood
// still and jumped when they were let go; 8. 12.: so did a stuck note).
let liveStep = 0;
function onDragging() {
  if (!liveStep) liveStep = window.requestAnimationFrame(drawLiveFrames);
}
function drawLiveFrames() {
  liveStep = 0;
  if (!dragging) return;
  const at = new Map(nodes.value.filter((node) => !isFrame(node.id)).map((node) => [node.id, node.position]));
  for (const [id, place] of Object.entries(carriedNow())) at.set(id, place);
  moveStuckNotes(at);
  if (!(props.definition.packages || []).length) return;
  const definition = { ...props.definition, nodes: props.definition.nodes.map((node) => {
    const place = at.get(node.id);
    return place ? { ...node, position: [place.x, place.y] } : node;
  }) };
  let moved = false;
  const next = nodes.value.map((node) => {
    if (!isFrame(node.id)) return node;
    const box = frameOf({ definition }, node.data.packageId, sizeOf, headOf);
    const width = `${box.width}px`;
    const height = `${box.height}px`;
    if (node.position.x === box.x && node.position.y === box.y && node.style?.width === width
        && node.style?.height === height) return node;
    moved = true;
    return { ...node, position: { x: box.x, y: box.y }, style: { ...node.style, width, height } };
  });
  if (moved) nodes.value = next;
}

// The notes stuck to the steps of `at` against where they are now; the canvas drawn again only when one moved.
function moveStuckNotes(at) {
  const placed = stuckNotePlaces(props.definition.notes || [], at, sizeOf, STEP_SIZE);
  let moved = false;
  const next = nodes.value.map((node) => {
    const place = placed.get(node.id);
    if (!place || (node.position.x === place.x && node.position.y === place.y)) return node;
    moved = true;
    return { ...node, position: place };
  });
  if (moved) nodes.value = next;
}

function afterDrag() {
  dragging = false;
  window.cancelAnimationFrame(liveStep);
  liveStep = 0;
  if (redrawAfterDrag) {
    redrawAfterDrag = false;
    drawNextFrame();
  }
}

function onDragStop(event) {
  const along = carriedNow();
  carried = null;
  afterDrag();
  if (event.nodes.some((node) => isFrame(node.id))) return;  // never: a frame moves by its head (frameMoving)
  const note = event.nodes.find((node) => isNote(node.id));
  if (note) {  // a free sticky note let go (plan 62)
    emit("note-move", { id: note.id.slice(NOTE.length), position: [Math.round(note.position.x), Math.round(note.position.y)] });
    return;
  }
  if (event.nodes.length === 1 && !Object.keys(along).length) {
    const [moved] = event.nodes;
    emit("node-move", { id: moved.id, position: moved.position });
    // dropped into a frame, it joins its package; dropped out of its own, it leaves it (plan 38)
    const step = props.definition.nodes.find((node) => node.id === moved.id);
    const size = sizeOf(moved.id) || STEP_SIZE;  // its middle as seen (review of 7. 12.), in the frames as drawn
    const into = packageAt(props.definition, { x: moved.position.x + size.width / 2,
      y: moved.position.y + size.height / 2 }, sizeOf, headOf);
    if (step && into !== (step.package || null)) emit("node-package", { id: moved.id, packageId: into });
  } else {
    emit("nodes-move", Object.fromEntries([...event.nodes.map((node) => [node.id, [node.position.x, node.position.y]]),
      ...Object.entries(along).map(([id, at]) => [id, [Math.round(at.x), Math.round(at.y)]])]));
  }
}

function onConnect(connection) {
  emit("connect", { from: connection.source, output: connection.sourceHandle || "main", to: connection.target,
    input: connection.targetHandle || "main" });
}

// A connection let go on the empty canvas opens Steps there, and the step chosen comes connected to where
// the connection was dragged from (the owner, 30. 11.: it came unconnected). The click the browser sends
// after letting go is the same gesture, not a second click.
let connectedAt = 0;
function onConnectEnd({ event, connectionState: state }) {
  const point = event?.changedTouches?.[0] ?? event;
  const on = typeof document === "undefined" || !point ? null : document.elementFromPoint(point.clientX, point.clientY);
  if (props.readOnly || !state?.fromNode || !state.fromHandle || state.toNode || !on
      || !wrapper.value?.contains(on) || on.closest(".vue-flow__node")) return;
  connectedAt = Date.now();
  emit("pane-click", screenToFlowPosition({ x: point.clientX, y: point.clientY }),
    { node: state.fromNode.id, handle: state.fromHandle.id || "main", side: state.fromHandle.type });
}

// A click on the empty canvas opens Steps, but not the end of a box drawn to choose steps, nor a click that only
// lets a choice go (the owner, 7. 12.: Steps opened and the next paste went into its search).
let boxedAt = 0;
let choiceAtDown = 0;
function onPaneClick(event) {
  if (Date.now() - connectedAt < 600 || Date.now() - boxedAt < 400 || choiceAtDown) return;
  emit("pane-click", screenToFlowPosition({ x: event.clientX, y: event.clientY }));
}

function onSelection(change) {
  // A frame chosen (a click on it, a box around it) chooses its package's steps too, those of a folded one with them
  // (the owner, 7. 12.: a package chosen with steps outside it); the library tells the change again.
  const frames = change.nodes.filter((node) => isFrame(node.id)).map((node) => node.data.packageId);
  const given = new Set(change.nodes.map((node) => node.id));
  const inside = frames.flatMap((id) => members({ definition: props.definition }, id)).filter((id) => !given.has(id));
  // the steps of a folded package are chosen but not drawn: the library's box of the choice would reach where they
  // are; a drag carries them (carried)
  const hiddenIds = new Set(nodes.value.filter((node) => node.hidden).map((node) => node.id));
  const missing = new Set(inside.filter((id) => !hiddenIds.has(id)));
  if (missing.size) {
    nodes.value = nodes.value.map((node) => (missing.has(node.id) ? { ...node, selected: true } : node));
  }
  const nodeIds = [...new Set([...change.nodes.map((node) => node.id).filter((id) => !isFrame(id)), ...inside])];
  chosen.value = nodeIds;
  chosenEdges = change.edges.length;
  emit("selection", { nodes: nodeIds, edges: change.edges.map((edge) => edge.id) });
}

// The map in the corner (FlowMap): the steps and frames shown, what the canvas shows, and the view moved or zoomed
// from it (the owner, 7. 12.: a press there puts the view's middle under the pointer at once).
const mapSteps = computed(() => nodes.value.filter((node) => !node.hidden).map((node) => {
  const frame = isFrame(node.id);
  const size = frame ? { width: parseFloat(node.style?.width) || 0, height: parseFloat(node.style?.height) || 0 }
    : sizeOf(node.id) || STEP_SIZE;
  return { x: node.position.x, y: node.position.y, width: size.width, height: size.height, frame };
}));
const mapView = computed(() => {
  const { x, y, zoom } = viewport.value;
  return { x: -x / zoom, y: -y / zoom, width: (paneSize.value.width || 1) / zoom,
    height: (paneSize.value.height || 1) / zoom };
});
function mapCentre(point) {
  setCenter(point.x, point.y, { zoom: viewport.value.zoom });
}
function mapZoom(direction) {
  if (direction > 0) zoomIn({ duration: 0 });
  else zoomOut({ duration: 0 });
}

// Where the mouse is on the canvas (a paste goes there; the owner, 7. 12.), else the middle of what is seen.
let aimed = null;
// The canvas held by the middle button (it moves by it): a grabbing hand (the owner, 7. 12.; 8. 12.: the wheel only).
const panning = ref(false);
function holdDown(event) {
  choiceAtDown = chosen.value.length + chosenEdges;
  if (event.pointerType === "mouse" && event.button === 1 && !event.target.closest?.(".vue-flow__node")) {
    panning.value = true;
    window.addEventListener("pointerup", () => (panning.value = false), { once: true });
  }
  if (event.pointerType === "touch") pressing.down(event);
}
// The editor's menu (plan 62): what was under the pointer, the items for it, where it opened on the screen and on
// the canvas. The browser's own menu stays in a field (a package's name), to paste (review of plan 61, M14).
const menu = ref(null);
function targetOf(element) {
  const id = element?.closest?.(".vue-flow__node")?.getAttribute("data-id");
  if (id && isNote(id)) return { kind: "note", id: id.slice(NOTE.length) };
  if (id && !isFrame(id)) return { kind: "step", id };
  return { kind: "canvas" };
}
function openMenu(event) {
  if (props.still) return;
  const target = targetOf(event.target);
  const items = menuItems(target, props.readOnly);
  if (!items.length) return;
  // on a note: the place it is drawn at (Edit made free keeps it there; review of plan 62), else the pointer's
  const drawn = target.kind === "note" ? nodes.value.find((node) => node.id === `${NOTE}${target.id}`)?.position : null;
  const at = drawn || screenToFlowPosition({ x: event.clientX, y: event.clientY });
  menu.value = { x: event.clientX, y: event.clientY, target, items, at: [Math.round(at.x), Math.round(at.y)] };
}
function onContextMenu(event) {
  if (event.target.closest?.("input, textarea, [contenteditable]")) return;
  event.preventDefault();
  openMenu(event);
}
// on a touch screen a finger held still opens the menu (no right button there)
const pressing = longPress(openMenu);
function onMenuChoose(action) {
  const { target, at } = menu.value;
  menu.value = null;
  emit("menu-action", { action, step: target.kind === "step" ? target.id : null,
    note: target.kind === "note" ? target.id : null, at });
}

function aim() {
  return aimed ? screenToFlowPosition(aimed) : centre();
}

// The bar over two or more chosen steps: Pack them, Turn them off or on, Remove them; above their box, where the
// canvas shows them now.
const selectionBar = computed(() => {
  if (props.readOnly || chosen.value.length < 2) return null;
  const shown = nodes.value.filter((node) => chosen.value.includes(node.id) && !node.hidden);
  if (!shown.length) return null;
  const sizes = shown.map((node) => sizeOf(node.id) || STEP_SIZE);
  const left = Math.min(...shown.map((node) => node.position.x));
  const right = Math.max(...shown.map((node, index) => node.position.x + sizes[index].width));
  // above the frames of packages chosen whole too (their heads), never over them
  const frames = nodes.value.filter((node) => isFrame(node.id) && chosenPackages.value.includes(node.data.packageId));
  const top = Math.min(...shown.map((node) => node.position.y), ...frames.map((node) => node.position.y));
  const { x, y, zoom } = viewport.value;
  const switchable = shown.filter((node) => node.data?.group !== "trigger").map((node) => node.id);  // never a start
  // Pack only steps in no package (a package holds no package)
  const packable = !chosen.value.some((id) => props.definition.nodes.find((node) => node.id === id)?.package);
  return { style: { left: `${((left + right) / 2) * zoom + x}px`, top: `${top * zoom + y}px` }, switchable, packable };
});

function onDrop(event) {
  const type = event.dataTransfer?.getData(props.dragType);
  if (!type || props.readOnly) return;
  event.preventDefault();
  emit("drop", { type, position: screenToFlowPosition({ x: event.clientX, y: event.clientY }) });
}

function onDragOver(event) {
  if (!props.readOnly && event.dataTransfer?.types.includes(props.dragType)) {
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
  }
}

// The middle of what the reader sees, in the flow's coordinates (where "Add a step" puts one).
function centre() {
  const box = wrapper.value.getBoundingClientRect();
  return screenToFlowPosition({ x: box.left + box.width / 2, y: box.top + box.height / 2 });
}

// Once the steps are measured, all of them in view again: the fit when the flow opens ran before
// their sizes were known and opened too close on a narrow screen (review of plan 16, M15).
let fitted = false;
// A step measured again (its name changed, the font came): the frames drawn around the sizes it has now.
let resizing = 0;
// A step measured anew: the frames drawn around it, not while a step or a frame is dragged (dragging, framed above).
function onNodesChange(changes) {
  // frames and sticky notes are placed from measured sizes (review of plan 62: a note grew over its step)
  if (resizing || !((props.definition.packages || []).length || (props.definition.notes || []).length)) return;
  if (dragging || framed) {
    redrawAfterDrag = true;
    return;
  }
  // a changeset of @xyflow/system (iterable), or an array
  if (![...(changes || [])].some((change) => change.type === "dimensions" && !isFrame(change.id))) return;
  resizing = window.requestAnimationFrame(() => { resizing = 0; draw(); });
}

function onMeasured() {
  // the frames around the steps, and the notes against them, as measured
  if ((props.definition.packages || []).length || (props.definition.notes || []).length) drawUnlessDragged();
  if (fitted || !fitOnOpen) return;
  fitted = true;
  fitView(FIT);
}

// A phone turned, or the window changed much: the flow fitted again, unless the reader moved the canvas since the
// last fit (plan 53; refit.js): a move of the reader's that changed the view, or the editor's own zoom or showing a
// step (review of plans 51-54, M6); a tap that moved nothing does not count.
let moved = false;
let size = null;
let moveStart = null;
function onMoveStart(change) {
  moveStart = change;
  menu.value = null;  // the canvas moves: the menu would point at nothing
}
function onMoveEnd(change) {
  if (readerMoved(moveStart, change)) moved = true;
  moveStart = null;
}
function zoomedIn() {
  moved = true;
  return zoomIn();
}
function zoomedOut() {
  moved = true;
  return zoomOut();
}
function fitAgain() {
  moved = false;
  fitView(FIT);
}
let watcher = null;
onMounted(() => {
  if (wrapper.value) {
    const box = wrapper.value.getBoundingClientRect();
    paneSize.value = { width: box.width, height: box.height };
  }
  if (typeof ResizeObserver === "undefined" || !wrapper.value) return;
  watcher = new ResizeObserver(([entry]) => {
    const now = { width: entry.contentRect.width, height: entry.contentRect.height };
    paneSize.value = now;
    if (fitOnOpen && shouldRefit(size, now, moved)) fitAgain();
    size = now;
  });
  watcher.observe(wrapper.value);
});
onBeforeUnmount(() => { watcher?.disconnect(); window.cancelAnimationFrame(resizing); });

// A step takes the keyboard's focus (Tab). Enter or Space opens a step of a run, as a click (review of plan
// 16, M12); on a canvas with the bar, they select the step and its bar shows, as a click (review of plan
// 19). The arrows never move a step: the canvas would move it without the editor knowing.
function onKey(event) {
  if (event.key === "Escape") hovered.value = null; // a bar shown by the pointer goes as a selected one's does
  const node = event.target instanceof Element ? event.target.closest(".vue-flow__node") : null;
  if (!node?.dataset.id) return;
  if (event.key.startsWith("Arrow")) {
    event.stopPropagation();
    return;
  }
  if (bar.value || (event.key !== "Enter" && event.key !== " ")) return;
  event.preventDefault();
  emit("node-open", node.dataset.id);
}

// Bring one step into view (a click on an item of Changes).
function show(id) {
  moved = true; // the step shown stays in view when the screen turns
  fitView({ nodes: [{ id }], padding: 0.8, maxZoom: 1.2, duration: moveFor(200) });
}

// Select steps and connections again (an undo that brings a deleted connection back, review M1).
async function select({ nodes: nodeIds = [], edges: edgeIds = [] }) {
  await nextTick(); // after the change of the definition is drawn
  const mark = (items, ids) => items.map((item) => (item.selected === ids.includes(item.id) ? item
    : { ...item, selected: ids.includes(item.id) }));
  nodes.value = mark(nodes.value, nodeIds);
  edges.value = mark(edges.value, edgeIds);
}

defineExpose({ aim, fitView: fitAgain, zoomIn: zoomedIn, zoomOut: zoomedOut, centre, show, select, sizeOf, headOf });
</script>

<template>
  <div ref="wrapper" class="flow" :class="{ 'flow-fingers': fingers, 'flow-still': still, 'flow-panning': panning }" @contextmenu="onContextMenu"
       @pointermove="(event) => (aimed = event.pointerType === 'mouse' ? { x: event.clientX, y: event.clientY } : null)"
       @pointerleave="aimed = null" @pointerdown.capture="holdDown" @pointermove.capture="pressing.move($event)" @pointerup.capture="pressing.up()" @pointercancel.capture="pressing.up()" :style="{ '--flow-zoom': viewport.zoom }" @dragover="onDragOver" @drop="onDrop" @keydown.capture="onKey"
       @touchstart.capture.passive="onTouch" @touchmove.capture.passive="onTouch" @touchend.capture.passive="onTouchEnd"
       @touchcancel.capture.passive="onTouchEnd">
    <VueFlow v-model:nodes="nodes" v-model:edges="edges" :nodes-draggable="!readOnly" :nodes-connectable="!readOnly"
             :elements-selectable="!readOnly || bar" :delete-key-code="null" :zoom-on-double-click="false"
             :fit-view="fitOnOpen" :fit-view-options="FIT" :min-zoom="0.25" :max-zoom="2"
             :pan-on-drag="still ? false : PAN_BUTTONS" :selection-on-drag="!still && !fingers" :zoom-on-scroll="!still" :zoom-on-pinch="!still && !fingers" :prevent-scrolling="!still"
             :nodes-focusable="!still" :edges-focusable="false" :pan-activation-key-code="null"
             :pro-options="NO_ATTRIBUTION"
             :selection-key-code="still ? null : 'Shift'" :multi-selection-key-code="still ? null : MULTI"
             :zoom-activation-key-code="null"
             @move-start="onMoveStart" @move-end="onMoveEnd" @node-drag-start="onDragStart" @node-drag="onDragging" @node-drag-stop="onDragStop" @connect="onConnect" @connect-end="onConnectEnd" @pane-click="onPaneClick"
             :select-nodes-on-drag="false" @node-click="onNodeClick"
             @node-double-click="(event) => !still && !isFrame(event.node.id) && !isNote(event.node.id) && emit('node-open', event.node.id)"
             @selection-change="onSelection"
             @nodes-initialized="onMeasured" @nodes-change="onNodesChange" @selection-end="boxedAt = Date.now()">
      <template #node-step="step">
        <StepNode :id="step.id" :data="step.data" :selected="step.selected" />
      </template>
      <template #node-package="frame">
        <PackageFrame :data="frame.data" />
      </template>
      <template #node-note="note">
        <NoteCard :data="note.data" />
      </template>
      <template #edge-step="connection">
        <StepEdge v-bind="connection" />
      </template>
    </VueFlow>
    <!-- The whole workflow small in the corner (the owner, 4. 12.); a drag or a scroll in it moves the view -->
    <FlowMap v-if="!still" :steps="mapSteps" :view="mapView" :label="t('Map of the workflow')" @center="mapCentre"
             @zoom="mapZoom" />
    <EditorMenu v-if="menu" :x="menu.x" :y="menu.y" :items="menu.items" @choose="onMenuChoose" @close="menu = null" />
    <!-- over two or more chosen steps (the owner, 7. 12.): Pack, Turn off or on, Remove -->
    <div v-if="selectionBar" class="edge-toolbar selection-bar nopan nodrag" :style="selectionBar.style" role="toolbar"
         :aria-label="t('The chosen steps')" data-selection-bar @pointerdown.stop @click.stop>
      <button v-if="selectionBar.packable" type="button" class="edge-tool" data-selection-pack :aria-label="t('Pack into a package')"
              :title="t('Pack into a package')" @click="emit('selection-pack')"><Icon :path="PACK" /></button>
      <button v-if="selectionBar.switchable.length" type="button" class="edge-tool" data-selection-switch
              :aria-label="t('Turn off or on')" :title="t('Turn off or on')"
              @click="emit('selection-switch', selectionBar.switchable)"><Icon :path="POWER" /></button>
      <button type="button" class="edge-tool edge-tool-danger" data-selection-remove :aria-label="t('Remove the chosen steps')"
              :title="t('Remove the chosen steps')" @click="emit('selection-remove')"><Icon :path="BIN" /></button>
    </div>
  </div>
</template>
