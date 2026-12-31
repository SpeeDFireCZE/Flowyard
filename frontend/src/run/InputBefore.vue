<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A step's input before it runs (spec 2026-11-29-flowyard-debug-runs-design.md; plan 26, Task 5): in the editor,
     for a step that has no record in the last run, what the steps before it gave there (inputBefore.js), each
     input apart, its fields insertable into a parameter as from any input; when some step before it has no
     data, Run the steps before (a debug run up to this step without it) for one who may run. -->
<script setup>
import { computed, ref, watch } from "vue";
import { runs } from "../api.js";
import { t } from "../texts.js";
import EarlierData from "./EarlierData.vue";
import ItemsView from "./ItemsView.vue";
import { GAVE, earlierChoices, inputBefore, pinnedRecord, stepsLeadingTo } from "./inputBefore.js";

const props = defineProps({
  run: { type: Object, default: null }, // the editor's last run, as the API reads it
  node: { type: String, required: true },
  edges: { type: Array, default: () => [] }, // the editor's connections now
  inputs: { type: Array, default: () => ["main"] }, // the step's inputs (a Merge's a and b)
  inputLabels: { type: Object, default: () => ({}) },
  files: { type: Function, required: true }, // the address of a run's file by its id
  insertable: { type: Boolean, default: false },
  mayRun: { type: Boolean, default: false },
  names: { type: Object, default: () => ({}) }, // the steps' names now, by id (plan 74: Data of)
  steps: { type: Array, default: () => [] }, // the workflow's steps now: a package's step reads before its call too
  pins: { type: Object, default: () => ({}) }, // the editor's pinned outputs, by step: they override a step's (11. 12.)
  readerOf: { type: Function, required: true }, // how the fields of an earlier step are read (EarlierData)
});
// `items`: what the steps before gave, all inputs together, for the window to offer their fields' names (plan 65)
const emit = defineEmits(["insert", "insert-file", "run-before", "items"]);
const LIVE = ["queued", "running"];
const found = ref(null);
const failed = ref(false);
const into = computed(() => props.edges.filter((edge) => edge.to === props.node));
const given = computed(() => (found.value ? found.value.inputs.some((one) => one.count > 0 || one.items.length) : false));
const live = computed(() => Boolean(props.run && LIVE.includes(props.run.status)));
// Data of an earlier step (plan 74; the owner, 9. 12.: a field of the first step on the third): the steps leading to it
// now that gave data in the last run, in the run's order; their fields go in by their names (EarlierData).
const earlier = computed(() => {
  const leading = new Set(stepsLeadingTo(props.edges, props.node, props.steps));
  return earlierChoices(props.run?.steps || [], (one) => leading.has(one.node_id) && one.status === "success",
    props.names);
});
const chosen = ref("");
watch(() => props.run?.id, () => { chosen.value = ""; });  // another run: its own input again (the choice starts anew)
// What it shows stays while the next is read (review M5): asked again when the run moves on or a connection into the
// step changes; an answer to an older ask is dropped.
let asked = 0;
async function load() {
  const mine = ++asked;
  const records = {};
  try {
    for (const id of new Set(into.value.filter((edge) => !edge.disabled).map((edge) => edge.from))) {
      if (props.pins[id]) {  // pinned: its pin, whatever it gave in the last run
        records[id] = pinnedRecord(props.pins[id]);
        continue;
      }
      const record = props.run?.steps.find((step) => step.node_id === id);
      records[id] = record && GAVE.includes(record.status) ? await runs.step(props.run.id, id) : null;
    }
  } catch {
    if (mine === asked) failed.value = true;
    return;
  }
  if (mine !== asked) return;
  failed.value = false;
  found.value = inputBefore({ edges: into.value }, props.node, props.inputs, records);
  emit("items", found.value.inputs.flatMap((one) => one.items));
}
// each compared by itself: a new list of them each time asked for all the data again at every change of the workflow
watch([() => props.run?.id, () => props.run?.status, () => props.run?.steps?.length, () => JSON.stringify(into.value),
  () => JSON.stringify(props.pins)], load, { immediate: true });
</script>

<template>
  <div class="step-data" data-input-before>
    <EarlierData v-if="run" :key="run.id" :run="run.id" :choices="earlier" :files="files"
                 :insertable="insertable" :reader-of="readerOf" @chosen="(id) => (chosen = id)"
                 @insert="(...given) => emit('insert', ...given)" />
    <!-- its own input unless an earlier step's data are chosen (EarlierData shows them) -->
    <template v-if="!chosen">
      <p v-if="failed" class="settings-note" role="alert">{{ t("The data could not be loaded.") }}</p>
      <template v-else-if="found">
        <template v-if="given">
          <p class="settings-note" data-input-before-note>{{ t("Not run yet: what the steps before it gave in the last run") }}</p>
          <ItemsView v-for="one in found.inputs" :key="one.input" :title="found.inputs.length > 1 ? (inputLabels[one.input] || one.input) : ''"
                     :items="one.items" :count="one.count" :shown="one.items.length" :files="files" :insertable="insertable"
                     @insert="(...given) => emit('insert', ...given)" @insert-file="(key) => emit('insert-file', key)" />
        </template>
        <p v-if="run && found.empty" class="settings-note" data-input-before-empty>
          {{ t("The steps before it gave nothing here in the last run.") }}</p>
        <template v-else-if="found.missing.length || !run">
          <p class="settings-note" data-input-before-missing>{{ t("Some steps before it have no data yet.") }}</p>
          <!-- not while a run goes on: it may still give them (review M5) -->
          <button v-if="mayRun && !live" type="button" class="btn small" data-run-before @click="emit('run-before')">
            {{ t("Run the steps before") }}</button>
        </template>
      </template>
    </template>
  </div>
</template>
