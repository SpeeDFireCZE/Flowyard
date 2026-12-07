<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The canvas of a run in the tab Runs (design of runs, B7; plan 16, Task 4): the flow that ran (its
     own definition, never the editor's), each step marked as it ended and each connection with the
     items it carried (overlay.js), a line above it (state, environment, version, the run's error). A
     click on a step (or Enter on it) opens the step window with that run's data (mode "run", read
     only). While the run waits or runs it is read again every second, the open window's data with it
     (the window stays as it is), and a runner may Cancel it. A run of another workflow is not shown
     (review of plan 16: I2, M1, M2, M4). -->
<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import { runs } from "../api.js";
import { Canvas } from "../canvas/index.js";
import { neighbours } from "../graph.js";
import Icon from "../canvas/Icon.vue";
import { FIT, MINUS, PLUS } from "../canvas/icons.js";
import SettingsWindow from "../settings/SettingsWindow.vue";
import { t, tn } from "../texts.js";
import { mayCancel, rowOf } from "./history.js";
import { fromRun, labelled } from "./overlay.js";

const props = defineProps({
  workflow: { type: String, required: true },
  run: { type: Number, required: true },
  types: { type: Object, required: true }, // by type
  mayRun: { type: Boolean, default: false },
  mayEdit: { type: Boolean, default: false }, // an editor sees the result of an expression (plan 18)
});
const emit = defineEmits(["changed"]);
const LIVE = ["queued", "running"];
const state = ref("loading");
const shown = ref(null);
const open = ref(null); // the id of the step whose window is open

// A step's window to its neighbour by its side button or Alt and an arrow: the next window's focus on that side's
// button, once (a window opened otherwise starts at its first field; review of 7. 12.).
const arrivedBy = ref("");
function goNeighbour(id, side, open) {
  arrivedBy.value = side;
  open(id);
  nextTick(() => (arrivedBy.value = ""));
}
const canvas = ref(null);
const stopping = ref(false);
let timer = null;

const layer = computed(() => (shown.value ? labelled(fromRun(shown.value), t, tn) : null));
const files = computed(() => `/workflows/${props.workflow}/runs/${props.run}/files`);
const row = computed(() => (shown.value ? rowOf(shown.value, t) : null));
const openNode = computed(() => shown.value?.definition.nodes.find((node) => node.id === open.value) || null);
// The steps right before and after the open one in the run's flow (the owner, 7. 12.)
const openNeighbours = computed(() => (open.value && shown.value ? neighbours(shown.value.definition, open.value)
  : { before: [], after: [] }));

async function load() {
  window.clearTimeout(timer);
  const asked = props.run;
  try {
    const found = await runs.read(asked);
    if (asked !== props.run) return; // another run was chosen meanwhile
    if (String(found.workflow?.id) !== String(props.workflow)) { // ?run= of another workflow's run
      state.value = "foreign";
      return;
    }
    const was = shown.value?.status;
    shown.value = found;
    state.value = "ready";
    if (was && was !== found.status) emit("changed");
  } catch {
    if (asked === props.run) state.value = "failed"; // a late failure of an older run changes nothing
    return;
  }
  if (LIVE.includes(shown.value.status)) timer = window.setTimeout(load, 1000);
}

watch(() => props.run, () => {
  shown.value = null;
  open.value = null;
  state.value = "loading";
  load();
}, { immediate: true });
onBeforeUnmount(() => window.clearTimeout(timer));

async function cancel() {
  stopping.value = true;
  try {
    await runs.cancel(props.run);
  } finally {
    stopping.value = false;
  }
  load();
}
</script>

<template>
  <section class="run-pane" :aria-label="row ? row.title : t('Run')">
    <p v-if="state === 'loading'" class="editor-note">{{ t("Loading…") }}</p>
    <p v-else-if="state === 'failed'" class="editor-note" role="alert">{{ t("The run could not be loaded. Reload the page.") }}</p>
    <p v-else-if="state === 'foreign'" class="editor-note" role="alert">{{ t("This run is not of this workflow.") }}</p>
    <template v-else>
      <p class="run-line" :class="`runs-row-${row.kind}`" data-run-line>
        <span class="runs-row-mark" aria-hidden="true">{{ row.mark }}</span>
        <strong>{{ row.title }}</strong> <span class="run-env" :class="`run-env-${row.place}`">{{ row.environment }}</span>
        <span>{{ row.state }}</span>
        <span class="run-line-sub">{{ row.started }} ·
          {{ shown.version ? t("Version {number}", { number: shown.version }) : t("Content of the editor") }}</span>
        <button v-if="mayCancel(shown, mayRun)" type="button" class="btn small" data-run-cancel :disabled="stopping"
                @click="cancel">{{ t("Cancel the run") }}</button>
        <span v-if="shown.cancel_requested && shown.status === 'running'" class="run-line-sub">{{ t("Stopping…") }}</span>
        <span v-if="shown.error" class="run-line-error" role="alert">{{ shown.error }}</span>
        <!-- a run that Run a workflow of another run started (plan 20) -->
        <a v-if="shown.parent_run && shown.parent_workflow" class="run-line-sub" data-run-parent
           :href="`/workflows/${shown.parent_workflow}/runs/${shown.parent_run}`">{{ t("Called by another run") }}</a>
      </p>
      <div class="run-canvas">
        <Canvas ref="canvas" class="editor-canvas" :definition="shown.definition" :types="types" :read-only="true"
                drag-type="application/x-flowyard-none" :run="layer" @node-open="(id) => (open = id)" />
        <div class="canvas-corner canvas-corner-top" role="group" :aria-label="t('Canvas')">
          <button type="button" class="btn icon" data-zoom-in :aria-label="t('Zoom in')" :title="t('Zoom in')" @click="canvas?.zoomIn()"><Icon :path="PLUS" /></button>
          <button type="button" class="btn icon" data-zoom-out :aria-label="t('Zoom out')" :title="t('Zoom out')" @click="canvas?.zoomOut()"><Icon :path="MINUS" /></button>
        </div>
        <div class="canvas-corner canvas-corner-bottom">
          <button type="button" class="btn icon" data-fit :aria-label="t('Fit to view')" :title="t('Fit to view')"
                  @click="canvas?.fitView()"><Icon :path="FIT" /></button>
        </div>
      </div>
      <SettingsWindow v-if="openNode && types[openNode.type]" :key="openNode.id"
                      :node="openNode" :type="types[openNode.type]"
                      mode="run" :read-only="true" :run="shown" :files="files" :steps="shown.definition.nodes"
                      :workflow="workflow" :may-preview="mayEdit" @close="open = null"
                      :before="openNeighbours.before" :after="openNeighbours.after" :arrived-by="arrivedBy" @go="(id, side) => goNeighbour(id, side, (one) => (open = one))" />
    </template>
  </section>
</template>
