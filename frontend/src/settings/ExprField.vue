<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A step's text field with its {{ }} marked in colour (the owner, 4. 12.; plan 43): while the text has an
     expression, a copy of it in parts lies behind the field, whose own text is clear (its caret and selection stay
     the field's); the copy follows the field's scroll. The field itself is the one people and screen readers use.
     `numeric`: a phone shows its keys for numbers until an expression is in it (plan 96). -->
<script setup>
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { hasExpression, parts } from "./expressions.js";
import { scrollWith, writeAs } from "./mirror.js";

defineOptions({ inheritAttrs: false });
const props = defineProps({
  value: { type: [String, Number], default: "" },
  rows: { type: Number, default: 0 }, // a field of lines; 0: one line
  numeric: { type: Boolean, default: false },
});
const emit = defineEmits(["change"]);
const text = ref(String(props.value ?? ""));
const field = ref(null);
const mirror = ref(null);
const marked = computed(() => hasExpression(text.value));
const shown = computed(() => (marked.value ? parts(text.value) : []));

watch(() => props.value, (value) => { text.value = String(value ?? ""); });

function follow() {
  if (mirror.value && field.value) scrollWith(field.value, mirror.value);
}
function measure() {
  if (mirror.value && field.value) writeAs(field.value, mirror.value);
}

function typed(event) {
  text.value = event.target.value;
  nextTick(follow);
}

watch(marked, (on) => on && nextTick(measure));
onMounted(() => marked.value && measure());
</script>

<template>
  <div class="expr-field" :class="{ 'expr-on': marked, 'expr-lines': rows }">
    <div v-if="marked" ref="mirror" class="expr-mirror" aria-hidden="true" data-expr-mirror>
      <span class="expr-mirror-text"><span v-for="(part, index) in shown" :key="index"
        :class="{ 'expr-part': part.expr }">{{ part.text }}</span>&#8203;</span>
    </div>
    <textarea v-if="rows" ref="field" v-bind="$attrs" :rows="rows" :value="text" @input="typed" @scroll="follow"
              @change="(event) => emit('change', event)"></textarea>
    <input v-else ref="field" v-bind="$attrs" type="text" :inputmode="numeric && !marked ? 'decimal' : null" :value="text"
           @input="typed" @scroll="follow" @change="(event) => emit('change', event)">
  </div>
</template>
