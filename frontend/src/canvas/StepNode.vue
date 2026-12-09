<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- One step on the canvas: its tile in the colour of its group, its name and kind, a dot for each
     input on the left and each output on the right (IF: true and false, labelled); over a run, how it
     ran (a mark of its state and the count of the items it gave). -->
<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { Handle, NodeToolbar, Position, useVueFlow } from "@xyflow/vue";
import Icon from "./Icon.vue";
import { t } from "../texts.js";
import { placeBar } from "./barPlace.js";
import { BIN, OPEN, PENCIL, PLAY, POWER } from "./icons.js";
import { STEP_ACTIONS } from "./stepActions.js";
import { LABEL_MOST, portsHeight, shortLabel } from "../graph.js";

const props = defineProps({ id: { type: String, required: true }, data: { type: Object, required: true },
  selected: { type: Boolean, default: false }, dragging: { type: Boolean, default: false } });
const actions = inject(STEP_ACTIONS, null);

// The bar stays inside the canvas: moved in from an edge, below the step when there is no room above.
const barBox = ref(null);
const shift = ref(0);
const below = ref(false);
async function placeTheBar() {
  shift.value = 0;
  below.value = false;
  await nextTick();
  await new Promise((done) => window.requestAnimationFrame(done)); // after the bar is drawn where it goes
  const canvas = barBox.value?.closest(".vue-flow")?.getBoundingClientRect();
  if (!barBox.value || !canvas) return;
  const placed = placeBar(barBox.value.getBoundingClientRect(), canvas);
  shift.value = placed.shift;
  below.value = placed.below;
}
// Shown on a mouse over the step too (the owner, 4. 12.), kept while the pointer goes over to the bar. One bar at a
// time (the step the pointer is over, else the one step selected; review I1, I2), none while a step is dragged or a
// box or connection is drawn (a button held; review minor 1). A touch screen has no pointer over anything: a tap
// selects the step and shows its bar, as before (review minor 9).
const { getSelectedNodes, onMoveEnd } = useVueFlow();
let leaving = null;
function enter(event) {
  if (event.pointerType !== "mouse" || event.buttons || !actions) return;
  window.clearTimeout(leaving);
  actions.hovered.value = props.id;
}
function leave(event) {
  if (event.pointerType !== "mouse" || !actions) return;
  window.clearTimeout(leaving);
  leaving = window.setTimeout(() => {
    if (actions.hovered.value === props.id) actions.hovered.value = null;
  }, 250);
}
const shown = computed(() => {
  if (props.dragging || !actions) return false;
  if (actions.hovered.value) return actions.hovered.value === props.id;
  return props.selected && getSelectedNodes.value.length === 1;
});
watch(shown, (on) => on && placeTheBar(), { immediate: true });
watch(() => props.dragging, (now, before) => before && !now && shown.value && placeTheBar()); // where it was dropped
// Turned off from its bar (the owner, 4. 12.); never a start step: it would only look off (review C1)
const mayTurnOff = computed(() => actions && !actions.readOnly.value && props.data.group !== "trigger");
// again where the canvas moved or the window changed (a phone turned): it moved with its step
const again = () => shown.value && placeTheBar();
onMoveEnd(again);
onMounted(() => window.addEventListener("resize", again));
onBeforeUnmount(() => {
  window.removeEventListener("resize", again);
  window.clearTimeout(leaving);
});

// Room beside the step's name for the labels of several inputs or outputs (Loop in batches: Items and
// Back, Batch and Done; plan 20), so they never cover its icon and name: about 6 px a letter.
const LETTER = 6;
const room = computed(() => {
  const widest = (names, labels) => (names.length > 1
    ? Math.max(...names.map((name) => shortLabel(labels?.[name] || name).length)) * LETTER + 8 : 0);
  const left = widest(props.data.inputs, props.data.inputLabels);
  const right = widest(props.data.outputs, props.data.outputLabels);
  // as tall as its inputs or outputs need (graph.stepHeight; the owner, 9. 12.: a Switch of ten cases)
  const tall = portsHeight(Math.max(props.data.inputs.length, props.data.outputs.length));
  const style = {};
  if (left || right) Object.assign(style, { paddingLeft: `${10 + left}px`, paddingRight: `${14 + right}px` });
  if (tall) style.minHeight = `${tall}px`;
  return Object.keys(style).length ? style : null;
});

// An output's label beside its dot, cut at LABEL_MOST letters (graph.shortLabel); a cut one whole on hover.
function outputLabel(output) {
  return shortLabel(props.data.outputLabels[output] || output);
}
function outputTitle(output) {
  const label = props.data.outputLabels[output];
  return label && String(label).length > LABEL_MOST ? label : null;
}
</script>

<template>
  <div class="step" :class="[`step-${data.group}`, { 'step-selected': selected, 'step-off': data.off },
                              data.mark ? `step-mark-${data.mark}` : '', data.run ? `step-run-${data.run.status}` : '',
                              { 'step-unfinished': data.missing && !data.off }]"
       :data-step="id" :data-run-status="data.run ? data.run.status : null" :data-off="data.off ? '' : null" :style="room"
       @pointerenter="enter" @pointerleave="leave">
    <Handle v-if="data.inputs.length === 1" :id="data.inputs[0]" type="target" :position="Position.Left"
            class="step-dot step-in" />
    <!-- Several inputs (Merge's A and B; plan 18): one above the other with their labels, as outputs. -->
    <div v-else-if="data.inputs.length > 1" class="step-ins">
      <div v-for="(input, index) in data.inputs" :key="`in-${input}`" class="step-in-at" :data-input="input"
           :style="{ top: `${((index + 1) * 100) / (data.inputs.length + 1)}%` }">
        <Handle :id="input" type="target" :position="Position.Left" class="step-dot step-in" />
        <span class="step-in-label">{{ data.inputLabels[input] || input }}</span>
      </div>
    </div>
    <span class="step-tile" aria-hidden="true"><Icon :path="data.icon" :size="18" /></span>
    <span class="step-text"><span class="step-name" :title="data.name">{{ data.name }}</span><span v-if="data.name !== data.label" class="step-kind">{{ data.label }}</span>
      <span v-if="data.missing && !data.off" class="step-missing" :data-missing="id">{{ t("Missing: {list}", { list: data.missing }) }}</span></span>
    <span v-if="data.warn" class="step-warn" :title="data.warn" aria-hidden="true">!</span>
    <button v-if="data.badge && data.badgeAction && actions" type="button" class="step-badge step-badge-action nodrag nopan"
            :aria-label="data.badgeAction" :title="data.badgeAction" :data-unmark="id" @pointerdown.stop
            @click.stop="actions.unmark(id)">{{ data.badge }}</button>
    <span v-else-if="data.badge" class="step-badge">{{ data.badge }}</span>
    <span v-if="data.off" class="step-off-mark">{{ t("Off") }}</span>
    <!-- A run over the flow (design of runs, B7): its mark, and in words for a screen reader. -->
    <span v-if="data.run && data.run.status === 'error'" class="step-run-mark" aria-hidden="true">!</span>
    <span v-if="data.run && data.run.status === 'success' && !data.run.reused" class="step-run-mark step-run-done" aria-hidden="true">✓</span>
    <!-- plan 19: data taken from the last run (↺), and a step changed since the run (its data no longer hold) -->
    <span v-if="data.run && data.run.status === 'success' && data.run.reused" class="step-run-mark step-run-reused"
          :title="t('Data from the last run')" aria-hidden="true">↺</span>
    <span v-if="data.run && data.run.status === 'changed'" class="step-run-mark step-run-changed"
          :title="t('Changed since the run')" aria-hidden="true">!</span>
    <span v-if="data.run && data.run.text" class="sr-only">{{ data.run.text }}</span>
    <!-- the batches of a loop it ran (plan 20); the words above say it to a screen reader -->
    <span v-if="data.run && data.run.times > 1" class="step-run-times" aria-hidden="true">×{{ data.run.times }}</span>
    <!-- The bar over a step (plan 19, Task 2; the owner, 4. 12.: on a pointer over it too): Run to this step, Turn
         off or on, and Edit or Open the step. -->
    <NodeToolbar v-if="actions?.bar.value" :is-visible="shown" :position="below ? Position.Bottom : Position.Top">
      <div ref="barBox" class="step-toolbar nopan nodrag" :style="shift ? { transform: `translateX(${shift}px)` } : null"
           @click.stop @pointerdown.stop @dblclick.stop @pointerenter="enter" @pointerleave="leave">
        <!-- icons, their words in the title and for a screen reader (the owner, 4. 12.); a step turned off runs
             nothing: no run that stops at it (review minor 5) -->
        <button v-if="actions.mayRunTo.value && !data.off" type="button" class="edge-tool" data-step-run-to
                :aria-label="t('Run to this step')" :title="t('Run to this step')" @click="actions.runTo(id)">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path :d="PLAY" /></svg>
        </button>
        <button v-if="mayTurnOff" type="button" class="edge-tool" :class="{ 'edge-tool-off': data.off }" data-step-switch
                :aria-label="data.off ? t('Turn on') : t('Turn off')" :title="data.off ? t('Turn on') : t('Turn off')"
                @click="actions.switchOff(id)">
          <Icon :path="POWER" />
        </button>
        <button v-if="!actions.readOnly.value" type="button" class="edge-tool edge-tool-danger" data-step-remove
                :aria-label="t('Remove the step')" :title="t('Remove the step')" @click="actions.remove(id)">
          <Icon :path="BIN" />
        </button>
        <button type="button" class="edge-tool" data-step-edit
                :aria-label="actions.readOnly.value ? t('Open the step') : t('Edit')"
                :title="actions.readOnly.value ? t('Open the step') : t('Edit')" @click="actions.edit(id)">
          <Icon :path="actions.readOnly.value ? OPEN : PENCIL" />
        </button>
      </div>
    </NodeToolbar>
    <div class="step-outs">
      <div v-for="(output, index) in data.outputs" :key="`out-${output}`" class="step-out"
           :style="{ top: `${((index + 1) * 100) / (data.outputs.length + 1)}%` }">
        <span v-if="data.outputs.length > 1" class="step-out-label" :title="outputTitle(output)">{{
          outputLabel(output) }}</span>
        <Handle :id="output" type="source" :position="Position.Right" class="step-dot step-out-dot" />
      </div>
    </div>
  </div>
</template>
