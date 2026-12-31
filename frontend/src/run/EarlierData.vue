<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The output of an earlier step of a run, chosen in a step's Input instead of its input (plan 18, Task 10; and
     before the step runs, plan 74): its fields go into a parameter as origin["Name"]..., or steps["Name"][0]... where
     nobody can tell which item of it this one was made of (schema.js). -->
<script setup>
import { ref } from "vue";
import { runs } from "../api.js";
import { t } from "../texts.js";
import ItemsView from "./ItemsView.vue";
import { readByName } from "./inputBefore.js";

const props = defineProps({
  run: { type: [String, Number], required: true },
  choices: { type: Array, default: () => [] }, // [{id, name}]: the steps it offers, in the run's order, named as now
  files: { type: Function, required: true }, // the address of a run's file by its id
  insertable: { type: Boolean, default: false },
  readerOf: { type: Function, required: true }, // how the fields of a step of that name are read (settings/preview.js)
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
  const found = await runs.step(props.run, nodeId).catch(() => null);
  const name = props.choices.find((one) => one.id === nodeId)?.name || found?.node_name;
  const reader = found && props.insertable ? await props.readerOf(name) : undefined;
  if (chosen.value !== nodeId) return;  // another chosen meanwhile
  failed.value = !found;
  if (!found) return;
  other.value = { name, reader, ...readByName(found) };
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
             :insertable="insertable" :source="other.name" :reader="other.reader" @insert="(...given) => emit('insert', ...given)" />
</template>
