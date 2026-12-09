<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The output of an earlier step of a run, chosen in a step's Input instead of its input (plan 18, Task 10; and
     before the step runs, plan 74): its fields go into a parameter as steps["Name"][0]... (schema.js). -->
<script setup>
import { ref } from "vue";
import { runs } from "../api.js";
import { t } from "../texts.js";
import ItemsView from "./ItemsView.vue";

const props = defineProps({
  run: { type: [String, Number], required: true },
  choices: { type: Array, default: () => [] }, // [{id, name}]: the steps it offers, in the run's order, named as now
  files: { type: String, required: true },
  insertable: { type: Boolean, default: false },
});
// `chosen`: the step chosen, "" for the step's own input (which its pane then shows again)
const emit = defineEmits(["insert", "chosen"]);
const chosen = ref("");
const other = ref(null);
const failed = ref(false);

async function choose(nodeId) {
  chosen.value = nodeId;
  other.value = null;
  failed.value = false;
  emit("chosen", nodeId);
  if (!nodeId) return;
  try {
    const found = await runs.step(props.run, nodeId);
    if (chosen.value !== nodeId) return;  // another chosen meanwhile
    other.value = { name: props.choices.find((one) => one.id === nodeId)?.name || found.node_name,
      items: Object.values(found.outputs).flat(),
      count: Object.values(found.output_counts).reduce((sum, one) => sum + one, 0),
      shown: Object.values(found.outputs_shown).reduce((sum, one) => sum + one, 0) };
  } catch {
    failed.value = true;
  }
}
</script>

<template>
  <label v-if="choices.length" class="step-data-source">{{ t("Data of") }}
    <select :value="chosen" data-step-source @change="choose($event.target.value)">
      <option value="">{{ t("The input of this step") }}</option>
      <option v-for="one in choices" :key="one.id" :value="one.id">{{ one.name }}</option>
    </select></label>
  <p v-if="failed" class="settings-note" role="alert">{{ t("The data could not be loaded.") }}</p>
  <ItemsView v-if="other" :items="other.items" :count="other.count" :shown="other.shown" :files="files"
             :insertable="insertable" :source="other.name" @insert="(text) => emit('insert', text)" />
</template>
