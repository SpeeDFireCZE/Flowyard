<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A JSON value of the step being made, written as text: the value follows what is typed as long as it is JSON; a
     mistake is said, and what was there before stays (BlockForm's body, a field's default, a field in Try). -->
<script setup>
import { ref, watch } from "vue";
import { fromField, toField } from "../settings/fields.js";
import { t } from "../texts.js";

const props = defineProps({
  id: { type: String, required: true },
  value: { type: null, default: undefined },
  rows: { type: Number, default: 3 },
});
const emit = defineEmits(["change", "wrong"]); // change: the value, undefined for none; wrong: whether the text is no JSON
const JSON_PARAM = { kind: "json" };
const text = ref(toField(JSON_PARAM, props.value));
const problem = ref("");
let given = JSON.stringify(props.value); // the value the text is of

watch(() => JSON.stringify(props.value), (now) => {
  if (now === given) return;
  given = now;  // changed elsewhere: a default in the stage of the fields, shown in Try
  text.value = toField(JSON_PARAM, props.value);
  problem.value = "";
  emit("wrong", false);
});

function set(typed) {
  text.value = typed;
  const found = fromField(JSON_PARAM, typed);
  problem.value = found.problem ? t("{why} What was here before is kept.", { why: t(found.problem) }) : "";
  emit("wrong", Boolean(found.problem));
  if (found.problem) return;
  const value = typed.trim() ? found.value : undefined;
  given = JSON.stringify(value);
  emit("change", value);
}
</script>

<template>
  <textarea :id="id" class="code" :rows="rows" spellcheck="false" :value="text" :aria-invalid="problem ? 'true' : null"
            :aria-describedby="problem ? `${id}-problem` : null" @input="set($event.target.value)" />
  <p v-if="problem" :id="`${id}-problem`" class="settings-problem" role="alert">{{ problem }}</p>
</template>
