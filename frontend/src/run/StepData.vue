<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The data of one step of a run in the step window (design of runs, B7): its error (which item,
     which attempt) and what came into it and went out of each of its outputs (ItemsView), read from
     the run when it is shown. -->
<script setup>
import { computed, onMounted, ref } from "vue";
import { runs } from "../api.js";
import { t, tn } from "../texts.js";
import EarlierData from "./EarlierData.vue";
import ItemsView from "./ItemsView.vue";
import { earlierChoices } from "./inputBefore.js";

const props = defineProps({
  run: { type: [String, Number], required: true },
  node: { type: String, required: true },
  steps: { type: Array, default: () => [] },
  files: { type: String, required: true },
  compact: { type: Boolean, default: false }, // in the step window: its parts say Input and Output
  part: { type: String, default: "" }, // "input" or "output": only that part
  insertable: { type: Boolean, default: false }, // the input's fields go into a parameter (plan 18)
  names: { type: Object, default: () => ({}) }, // the steps' names now, by id (a step renamed since the run)
});
// `items`: the input it shows, for the window to offer the names of its fields (plan 65)
const emit = defineEmits(["insert", "items"]);
const data = ref(null);
const failed = ref(false);
const step = computed(() => props.steps.find((found) => found.node_id === props.node) || null);
// The input, or (plan 18, Task 10) the output of an earlier step of the run (EarlierData): its fields are read as
// steps["Name"][0]... in a parameter.
const earlier = computed(() => {
  if (!step.value) return [];
  return earlierChoices(props.steps, (one) => one.position < step.value.position && one.status !== "skipped",
    props.names);
});
const chosen = ref("");

// An output's title: its name beside the others, none in the step window, whose part says it.
function outputTitle(output) {
  const several = Object.keys(data.value.outputs).length > 1;
  if (props.compact) return several ? output : "";
  return several ? `${t("Output")} ${output}` : t("Output");
}

onMounted(async () => {
  if (!step.value) return;
  try {
    data.value = await runs.step(props.run, props.node);
    if (props.part === "input") emit("items", data.value.input || []);
  } catch {
    failed.value = true;
  }
});
</script>

<template>
  <div class="step-data" :data-step-data="node">
    <p v-if="!step" class="settings-note">{{ t("This step did not run.") }}</p>
    <p v-else-if="failed" class="settings-note" role="alert">{{ t("The data could not be loaded.") }}</p>
    <template v-else-if="data">
      <p v-if="data.error && part !== 'input'" class="settings-problem" role="alert">{{ data.error.message }}<template v-if="data.error.item !== null && data.error.item !== undefined"> ({{ t("item {number}", { number: data.error.item + 1 }) }}, {{ t("attempt {number}", { number: data.error.attempt }) }})</template>
        <a v-if="data.error.link" :href="`/workflows/${data.error.link.workflow}/runs/${data.error.link.run}`"
           data-called-run> {{ t("Open the run it called") }}</a></p>
      <EarlierData v-if="part === 'input'" :run="run" :choices="earlier" :files="files" :insertable="insertable"
                   @chosen="(id) => (chosen = id)" @insert="(text) => emit('insert', text)" />
      <ItemsView v-if="part !== 'output' && !chosen" :title="compact ? '' : t('Input')" :items="data.input" :count="data.input_count"
                 :shown="data.input_shown" :files="files" :insertable="insertable" @insert="(text) => emit('insert', text)" />
      <details v-if="part !== 'input' && data.log && data.log.length" class="step-console" open data-step-console>
        <summary>{{ t("Console") }}: {{ tn("{count} line", data.log.length) }}</summary>
        <pre>{{ data.log.join("\n") }}</pre>
      </details>
      <template v-if="part !== 'input'">
        <ItemsView v-for="(items, output) in data.outputs" :key="output"
                   :title="outputTitle(output)"
                   :items="items" :count="data.output_counts[output] || 0" :shown="data.outputs_shown[output] || 0"
                   :files="files" />
      </template>
    </template>
  </div>
</template>
