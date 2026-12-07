<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The map of the workflow in the canvas's corner (the owner, 4. 12.; 7. 12.: the library's map grew under the mouse
     while it was dragged, so the view's box slipped from under the pointer). The steps (and packages' frames) and the
     view's box; a press or a drag puts the view's middle under the pointer (centreFor), the map growing or shrinking
     with the distance, the view's box never out of it; the wheel zooms. -->
<script setup>
import { computed, ref } from "vue";
import { centreFor, fitBox, mapBounds, mapMargin } from "./mapView.js";

const props = defineProps({
  steps: { type: Array, required: true },  // [{x, y, width, height, frame}] on the canvas
  view: { type: Object, required: true },  // {x, y, width, height}: what the canvas shows
  label: { type: String, default: "" },
});
const emit = defineEmits(["center", "zoom"]);
const WIDTH = 180;
const HEIGHT = 120;
const held = ref(false);

const margin = computed(() => mapMargin(props.view));  // room as large as the view: smooth when zoomed out
const box = computed(() => fitBox(mapBounds(props.steps, props.view, margin.value), WIDTH, HEIGHT));
const viewBox = computed(() => `${box.value.x} ${box.value.y} ${box.value.width} ${box.value.height}`);
const mask = computed(() => {
  const { x, y, width, height } = box.value;
  const v = props.view;
  return `M${x},${y}h${width}v${height}h${-width}z M${v.x},${v.y}h${v.width}v${v.height}h${-v.width}z`;
});
const line = computed(() => box.value.width / WIDTH);  // one pixel of the map, on the canvas
// Each step at least 9 × 5 pixels of the map, round its middle (the owner, 7. 12.: far apart, they were hardly seen);
// a package's frame as it is.
const shown = computed(() => props.steps.map((step) => {
  if (step.frame) return step;
  const width = Math.max(step.width, 9 * line.value);
  const height = Math.max(step.height, 5 * line.value);
  return { ...step, x: step.x + (step.width - width) / 2, y: step.y + (step.height - height) / 2, width, height };
}));

function centre(event) {
  const rect = event.currentTarget.getBoundingClientRect();
  const point = { x: Math.min(Math.max(event.clientX - rect.left, 0), WIDTH - 1),
    y: Math.min(Math.max(event.clientY - rect.top, 0), HEIGHT - 1) };  // the pointer kept inside the map
  emit("center", centreFor(point, props.steps, props.view, margin.value, WIDTH, HEIGHT));
}

function down(event) {
  if (event.button > 0) return;
  event.preventDefault();
  event.currentTarget.setPointerCapture(event.pointerId);
  held.value = true;
  centre(event);
}

function move(event) {
  if (held.value && event.currentTarget.hasPointerCapture(event.pointerId)) centre(event);
}

function up() {
  held.value = false;
}
</script>

<template>
  <div class="flow-minimap vue-flow__minimap flow-map nopan nodrag" :class="{ 'flow-map-held': held }" role="img"
       :aria-label="label" data-minimap @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="up"
       @wheel.prevent="(event) => emit('zoom', event.deltaY < 0 ? 1 : -1)">
    <svg :width="WIDTH" :height="HEIGHT" :viewBox="viewBox" aria-hidden="true">
      <!-- the dimmed world first, the steps over it: far from the view they stay bright (the owner, 7. 12.) -->
      <path class="vue-flow__minimap-mask" :d="mask" fill-rule="evenodd" :stroke-width="line" />
      <rect v-for="(step, index) in shown" :key="index" :x="step.x" :y="step.y" :width="step.width" :height="step.height"
            :rx="Math.min(6 * line, step.height / 2)" :class="step.frame ? 'minimap-frame' : 'minimap-step'" :stroke-width="line" />
    </svg>
  </div>
</template>
