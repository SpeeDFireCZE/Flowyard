<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The canvas of a run in the tab Runs (design of runs, B7; plan 16, Task 4): the flow that ran (its
     own definition, never the editor's), each step marked as it ended and each connection with the
     items it carried (overlay.js), a line above it (state, environment, version, the run's error). A
     click on a step (or Enter on it) opens the step window with that run's data (mode "run", read
     only). While the run goes on it is read again every second, every 5 s while it waits for an answer, the open
     window's data with it (the window stays as it is), and a runner may stop it; a look that failed is said and
     taken again. A run of another workflow is not shown (review of plan 16: I2, M1, M2, M4). -->
<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { runs } from "../api.js";
import { Canvas } from "../canvas/index.js";
import { typeFor } from "../packages.js";
import { whyRefused } from "../saving.js";
import Icon from "../canvas/Icon.vue";
import { FIT, MINUS, PLUS, STOP } from "../canvas/icons.js";
import SettingsWindow from "../settings/SettingsWindow.vue";
import { useNeighbour } from "../settings/stepNav.js";
import { t } from "../texts.js";
import { LOOK_AGAIN } from "./feed.js";
import { mayCancel, rowOf } from "./history.js";
import { fromRun, labelled } from "./overlay.js";

const props = defineProps({
  workflow: { type: String, required: true },
  run: { type: Number, required: true },
  types: { type: Object, required: true }, // by type
  mayRun: { type: Boolean, default: false },
  mayEdit: { type: Boolean, default: false }, // an editor sees the result of an expression (plan 18)
  origin: { type: String, default: "" }, // the instance's public address (a Webhook step's addresses)
  switches: { type: Object, default: () => ({}) }, // {uat, production}: whether they are on
});
const emit = defineEmits(["changed"]);
const state = ref("loading");
const shown = ref(null);
const open = ref(null); // the id of the step whose window is open
const { arrivedBy, goNeighbour } = useNeighbour(open);
const canvas = ref(null);
const stopping = ref(false);
const problem = ref(""); // a look that failed; what is drawn stays
const refused = ref(""); // why the stop did nothing: no look that goes well takes it away
let timer = null;
let gone = false;

const layer = computed(() => (shown.value ? labelled(fromRun(shown.value)) : null));
const files = (id) => `/workflows/${props.workflow}/runs/${props.run}/files/${encodeURIComponent(id)}`;
const row = computed(() => (shown.value ? rowOf(shown.value, props.types) : null));
const openNode = computed(() => shown.value?.definition.nodes.find((node) => node.id === open.value) || null);

async function load() {
  window.clearTimeout(timer);
  const asked = props.run;
  const { run: found, isGone } = await runs.look(asked);
  if (gone || asked !== props.run) return; // the tab left, or another run chosen meanwhile
  if (isGone) {
    state.value = "gone";
    shown.value = null;
    return;
  }
  if (found && String(found.workflow.id) !== props.workflow) { // ?run= of another workflow's run
    state.value = "foreign";
    return;
  }
  const before = shown.value;
  if (!found && !before) {
    state.value = "failed";
    return;
  }
  problem.value = found ? "" : t("The run could not be read: trying again.");
  if (found) {
    shown.value = found;
    state.value = "ready";
    if (before && before.status !== found.status) emit("changed");
  }
  const pause = found ? LOOK_AGAIN[found.status] : 5000;
  if (pause) timer = window.setTimeout(load, pause);
}

watch(() => props.run, () => {
  shown.value = null;
  open.value = null;
  refused.value = "";
  state.value = "loading";
  load();
}, { immediate: true });
onBeforeUnmount(() => {
  gone = true;
  window.clearTimeout(timer);
});

async function cancel() {
  stopping.value = true;
  refused.value = "";
  const { status, body } = await runs.cancel(props.run);
  stopping.value = false;
  if (status === 200 || status === 409) load(); // 409: it ended meanwhile
  else refused.value = whyRefused(status, body);
}
</script>

<template>
  <section class="run-pane" :aria-label="row ? row.title : t('Run')">
    <p v-if="state === 'loading'" class="editor-note">{{ t("Loading…") }}</p>
    <p v-else-if="state === 'failed'" class="editor-note" role="alert">{{ t("The run could not be loaded. Reload the page.") }}</p>
    <p v-else-if="state === 'gone'" class="editor-note" role="alert">{{ whyRefused(404) }}</p>
    <p v-else-if="state === 'foreign'" class="editor-note" role="alert">{{ t("This run is not of this workflow.") }}</p>
    <template v-else>
      <p class="run-line" :class="`runs-row-${row.kind}`" data-run-line>
        <span class="runs-row-mark" aria-hidden="true">{{ row.mark }}</span>
        <strong>{{ row.title }}</strong> <span class="run-env" :class="`run-env-${row.place}`">{{ row.environment }}</span>
        <span>{{ row.state }}</span>
        <span class="run-line-sub">{{ row.started }} ·
          {{ shown.version ? t("Version {number}", { number: shown.version }) : t("Content of the editor") }}</span>
        <button v-if="mayCancel(shown, mayRun)" type="button" class="btn small" data-run-cancel :disabled="stopping"
                @click="cancel"><Icon :path="STOP" filled :size="14" /> {{ t("Stop the run") }}</button>
        <span v-if="shown.cancel_requested && shown.status === 'running'" class="run-line-sub">{{ t("Stopping…") }}</span>
        <span v-if="shown.error" class="run-line-error" role="alert">{{ shown.error }}</span>
        <span v-for="one in [refused, problem].filter(Boolean)" :key="one" class="run-line-error" role="alert" data-run-problem>{{ one }}</span>
        <!-- a run that Run a workflow of another run started (plan 20) -->
        <a v-if="shown.parent_run && shown.parent_workflow" class="run-line-sub" data-run-parent
           :href="`/workflows/${shown.parent_workflow}/runs/${shown.parent_run}`">{{ t("Called by another run") }}</a>
      </p>
      <div class="run-canvas">
        <Canvas ref="canvas" :definition="shown.definition" :types="types" :read-only="true" :run="layer"
                @node-open="(id) => (open = id)" />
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
                      :node="openNode" :type="typeFor(openNode, types, shown.definition.packages, t('Choose a package'))"
                      mode="run" :read-only="true" :run="shown" :files="files" :steps="shown.definition.nodes"
                      :edges="shown.definition.edges" :workflow="workflow" :origin="origin" :switches="switches"
                      :may-preview="mayEdit" :arrived-by="arrivedBy" @go="goNeighbour" @close="open = null" />
    </template>
  </section>
</template>
