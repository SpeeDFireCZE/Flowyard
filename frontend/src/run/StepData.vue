<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The data of one step of a run in the step window (design of runs, B7): what came into it, or its error (which item,
     which attempt), its console and what went out of each of its outputs (ItemsView), read from the run when it is
     shown. -->
<script setup>
import { computed, nextTick, onMounted, ref } from "vue";
import { runs } from "../api.js";
import { t, tn } from "../texts.js";
import EarlierData from "./EarlierData.vue";
import ItemsView from "./ItemsView.vue";
import { earlierChoices } from "./inputBefore.js";

const props = defineProps({
  run: { type: [String, Number], required: true },
  node: { type: String, required: true },
  steps: { type: Array, required: true }, // those of the run, this one among them
  files: { type: Function, required: true }, // the address of a run's file by its id
  part: { type: String, required: true }, // "input" or "output"
  words: { type: Object, default: () => ({}) }, // its outputs' names in words, by name (graph.outputWords)
  insertable: { type: Boolean, default: false }, // the input's fields go into a parameter (plan 18)
  names: { type: Object, default: () => ({}) }, // the steps' names now, by id (a step renamed since the run)
  readerOf: { type: Function, default: () => "origin" }, // for the input: how an earlier step is read (EarlierData)
});
// `items`: the input it shows, for the window to offer the names of its fields (plan 65); `shown`: the data are on the page
const emit = defineEmits(["insert", "insert-file", "items", "shown"]);
const data = ref(null);
const failed = ref(false);
// The input, or (plan 18, Task 10) the output of an earlier step of the run (EarlierData), whose fields are read by its
// name in a parameter.
const earlier = computed(() => {
  const { position } = props.steps.find((one) => one.node_id === props.node);
  return earlierChoices(props.steps, (one) => one.position < position && one.status !== "skipped", props.names);
});
const chosen = ref("");

// An output's title beside the others; alone, the window's part says it.
function outputTitle(output) {
  return Object.keys(data.value.outputs).length > 1 ? props.words[output] ?? output : "";
}

onMounted(async () => {
  try {
    data.value = await runs.step(props.run, props.node);
    if (props.part === "input") emit("items", data.value.input);
  } catch {
    failed.value = true;
  }
  await nextTick();
  emit("shown");
});
</script>

<template>
  <div class="step-data" :data-step-data="node">
    <p v-if="failed" class="settings-note" role="alert">{{ t("The data could not be loaded.") }}</p>
    <template v-else-if="data && part === 'input'">
      <EarlierData :run="run" :choices="earlier" :files="files" :insertable="insertable" :reader-of="readerOf"
                   @chosen="(id) => (chosen = id)" @insert="(...given) => emit('insert', ...given)" />
      <ItemsView v-if="!chosen" :items="data.input" :count="data.input_count" :shown="data.input_shown" :files="files"
                 :insertable="insertable" @insert="(...given) => emit('insert', ...given)" @insert-file="(key) => emit('insert-file', key)" />
    </template>
    <template v-else-if="data">
      <p v-if="data.error" class="settings-problem" role="alert">{{ data.error.message }}<template v-if="data.error.item !== null"> ({{ t("item {number}", { number: data.error.item + 1 }) }}, {{ t("attempt {number}", { number: data.error.attempt }) }})</template>
        <a v-if="data.error.link" :href="`/workflows/${data.error.link.workflow}/runs/${data.error.link.run}`"
           data-called-run> {{ t("Open the run it called") }}</a></p>
      <details v-if="data.log?.length" class="step-console" open data-step-console>
        <summary>{{ t("Console") }}: {{ tn("{count} line", data.log.length) }}</summary>
        <pre>{{ data.log.join("\n") }}</pre>
      </details>
      <ItemsView v-for="(items, output) in data.outputs" :key="output" :title="outputTitle(output)" :items="items"
                 :count="data.output_counts[output] || 0" :shown="data.outputs_shown[output] || 0" :files="files" />
    </template>
  </div>
</template>
