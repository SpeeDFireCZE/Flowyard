// SPDX-License-Identifier: AGPL-3.0-or-later
// Tidy up (design of the runs in the editor; plan 16, Task 6): the flow laid out left to right in
// layers - a step's layer is the longest path to it from a step without inputs (the triggers first) -
// a layer's steps under each other in the order of the mean place of their parents and children
// (sweeps until nothing changes, so a second Tidy up moves nothing), each layer centred on the
// others; steps without any connection in a row under the flow; the whole kept at the old top left
// corner. A turned-off connection counts. One change of the editor (graph.moveAll: one Undo).
// Packages (the owner, 7. 12.: Tidy up put a package in the middle, over the steps): each laid out as a flow of its
// own, under the flow from its left, one under another with room for their frames (a folded one takes the room of its
// folded frame); folding or unfolding one moves those under it (packages.fold).
import { STEP_SIZE, moveAll, outputsOf, stepHeight } from "./graph.js";
import { FOLDED_HEIGHT, HEAD, PAD } from "./packages.js";

export const COLUMN = 280; // a step is about 180 px wide
export const ROW = 110; // ... and 56 px tall, an IF's two outputs a little more
const CLEAR = ROW - STEP_SIZE.height;  // the least room between two steps under each other (a tall one: graph.stepHeight)
const SWEEPS = 8;
const FRAME_ROOM = PAD + HEAD;  // a package's frame around its steps and its head above them
const BETWEEN = 40;  // between the flow and the packages, and between two frames

function byPlace(a, b) {
  return a.position[1] - b.position[1] || a.position[0] - b.position[0] || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
}

function slotOf(layers) {
  const slot = new Map();
  for (const layer of layers) layer.forEach((id, index) => slot.set(id, index - (layer.length - 1) / 2));
  return (id) => slot.get(id) ?? 0;
}

function mean(values) {
  return values.reduce((sum, value) => sum + value, 0) / values.length;
}

// Where a connection leaves its step among the step's outputs, -0.45 (the first) to 0.45 (the last), 0 for a step of
// one output: a branching step's children go under each other in the order of its outputs (the owner, 7. 12.: IF's
// false stood above its true after Tidy up when it had before).
function outputPlace(edge, byId, types) {
  const node = byId.get(edge.from);
  const outputs = node ? outputsOf(node, types?.[node.type]) : [];
  const index = outputs.indexOf(edge.output);
  if (outputs.length < 2 || index < 0) return 0;
  return ((index + 1) / (outputs.length + 1) - 0.5) * 0.9;
}

// A step's height by its id among `nodes` (graph.stepHeight: a step of many outputs is taller).
function heightsOf(nodes, types) {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  return (id) => stepHeight(byId.get(id), types?.[byId.get(id).type]);
}

// {id: [x, y]} of `nodes` laid out from 0, 0 (their connections among themselves count).
function layout(nodes, allEdges, types = null) {
  const ids = new Set(nodes.map((node) => node.id));
  const loops = new Set(nodes.filter((node) => node.type === "loop").map((node) => node.id));
  // the ways back into loops are left out (plan 20): the loop stands before its batch
  const edges = allEdges.filter((edge) => ids.has(edge.from) && ids.has(edge.to) && edge.from !== edge.to
    && !(edge.input === "back" && loops.has(edge.to)));
  const parents = new Map(nodes.map((node) => [node.id, []]));
  const children = new Map(nodes.map((node) => [node.id, []]));
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const arriving = new Map(nodes.map((node) => [node.id, []]));  // {from, at}: the parent and the output's place
  for (const edge of edges) {
    parents.get(edge.to).push(edge.from);
    children.get(edge.from).push(edge.to);
    arriving.get(edge.to).push({ from: edge.from, at: outputPlace(edge, byId, types) });
  }
  const linked = nodes.filter((node) => parents.get(node.id).length || children.get(node.id).length);
  const loose = nodes.filter((node) => !parents.get(node.id).length && !children.get(node.id).length);
  // The longest path from a source (a flow has no circles; a guard keeps a broken one finite).
  const layerOf = new Map();
  const depth = (id, seen = new Set()) => {
    if (layerOf.has(id)) return layerOf.get(id);
    if (seen.has(id)) return 0;
    seen.add(id);
    const found = parents.get(id).length ? 1 + Math.max(...parents.get(id).map((parent) => depth(parent, seen))) : 0;
    layerOf.set(id, found);
    return found;
  };
  linked.forEach((node) => depth(node.id));
  const layers = [];
  for (const node of linked) (layers[layerOf.get(node.id)] ||= []).push(node.id); // in their place's order
  for (let index = 0; index < layers.length; index += 1) layers[index] ||= [];
  // Sweeps down (by the parents) and up (by the children), each a stable sort, until a fixed point.
  for (let sweep = 0; sweep < SWEEPS; sweep += 1) {
    const before = JSON.stringify(layers);
    for (let index = 1; index < layers.length; index += 1) {
      const slot = slotOf(layers);
      const key = (id) => mean(arriving.get(id).map((one) => slot(one.from) + one.at));
      layers[index] = [...layers[index]].sort((a, b) => key(a) - key(b));
    }
    for (let index = layers.length - 2; index >= 0; index -= 1) {
      const slot = slotOf(layers);
      const key = (id) => (children.get(id).length ? mean(children.get(id).map(slot)) : slot(id));
      layers[index] = [...layers[index]].sort((a, b) => key(a) - key(b));
    }
    if (JSON.stringify(layers) === before) break;
  }
  // A layer's steps by their middles, ROW apart or more for a tall one (the owner, 9. 12.: a Switch of ten cases),
  // the layer centred on 0 as before.
  const heightOf = heightsOf(nodes, types);
  const placed = {};
  layers.forEach((layer, index) => {
    const middles = [0];
    for (let row = 1; row < layer.length; row += 1) {
      const apart = Math.max(ROW, (heightOf(layer[row - 1]) + heightOf(layer[row])) / 2 + CLEAR);
      middles.push(middles[row - 1] + apart);
    }
    const centre = (middles[0] + middles[middles.length - 1]) / 2;
    layer.forEach((id, row) => { placed[id] = [index * COLUMN, middles[row] - centre - heightOf(id) / 2]; });
  });
  const lowest = linked.length ? bottomOf(placed, heightOf) + CLEAR : 0;
  loose.forEach((node, index) => { placed[node.id] = [index * COLUMN, lowest]; });
  const newLeft = Math.min(...Object.values(placed).map((position) => position[0]));
  const newTop = Math.min(...Object.values(placed).map((position) => position[1]));
  return Object.fromEntries(Object.entries(placed).map(([id, [x, y]]) => [id, [x - newLeft, y - newTop]]));
}

// The y of the lowest bottom of the steps `placed`, each as tall as `heightOf` says.
function bottomOf(placed, heightOf) {
  return Math.max(...Object.entries(placed).map(([id, position]) => position[1] + heightOf(id)));
}

function shifted(placed, left, top) {
  return Object.fromEntries(Object.entries(placed).map(([id, [x, y]]) => [id, [Math.round(x + left), Math.round(y + top)]]));
}

// {id: [x, y]} of every step after Tidy up (the definition is not changed).
export function tidyPositions(definition, types = null) {
  const nodes = [...definition.nodes].sort(byPlace);
  if (!nodes.length) return {};
  const outside = nodes.filter((node) => !node.package);
  const anchor = outside.length ? outside : nodes;  // the flow's old top left corner
  const left = Math.min(...anchor.map((node) => node.position[0]));
  const top = Math.min(...anchor.map((node) => node.position[1]));
  const result = {};
  const heightOf = heightsOf(nodes, types);
  let stepsTop = top;  // packages only: where they were
  if (outside.length) {
    Object.assign(result, shifted(layout(outside, definition.edges, types), left, top));
    stepsTop = bottomOf(result, heightOf) + CLEAR + BETWEEN + FRAME_ROOM;
  }
  const order = (definition.packages || []).map((one) => one.id);
  for (const node of nodes) if (node.package && !order.includes(node.package)) order.push(node.package);
  const folded = new Set((definition.packages || []).filter((one) => one.folded).map((one) => one.id));
  for (const packageId of order) {
    const inside = nodes.filter((node) => node.package === packageId);
    if (!inside.length) continue;
    const placed = shifted(layout(inside, definition.edges, types), left, stepsTop);
    Object.assign(result, placed);
    const frameTop = stepsTop - FRAME_ROOM;
    const frameBottom = folded.has(packageId) ? frameTop + FOLDED_HEIGHT : bottomOf(placed, heightOf) + PAD;
    stepsTop = frameBottom + BETWEEN + FRAME_ROOM;
  }
  return result;
}

// `types`: the step types (their outputs' order); without them a branching step's children keep their order.
export function tidy(graph, types = null) {
  return moveAll(graph, tidyPositions(graph.definition, types));
}
