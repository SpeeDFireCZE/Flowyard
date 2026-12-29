<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Whether a condition is met (plan 92), as the preview worked it out: the word, and the sentence with the values that were compared; or why
     nobody can tell. In the window of a condition, and under its row in the step's window. -->
<script setup>
import { computed } from "vue";
import { t } from "../texts.js";
import { isUnary, labelOf } from "./comparison.js";
import HowMany from "./HowMany.vue";
import { oneLine } from "./sources.js";
import Verdict from "./Verdict.vue";

const props = defineProps({
  // {operator, holds, left, right, error} of the preview (sides {result, kind}), and `count`, in words how many items meet it; null
  // while nobody knows
  result: { type: Object, default: null },
  operators: { type: Array, required: true }, // [{value, label}]
  waiting: { type: Boolean, default: false }, // for a newer one
});
const MOST = 60; // letters of a value
// Nothing is no empty text: they are not equal, and “” does not equal “” would be said of them.
const sideOf = ({ result, kind }) => (kind === "empty" ? t("nothing#in a condition") : t("“{value}”", { value: oneLine(result, MOST) }));
const sentence = computed(() => {
  const { operator, left, right } = props.result; // the operator it was compared by: another may be chosen by now
  const words = [sideOf(left), labelOf(operator, props.operators)];
  return (isUnary(operator) ? words : [...words, sideOf(right)]).join(" ");
});
</script>

<template>
  <span class="condition" :class="{ 'is-waiting': waiting }">
    <span v-if="!result" class="build-nothing" aria-hidden="true">…</span>
    <span v-else-if="result.error" class="condition-problem">{{ result.error }}</span>
    <template v-else><Verdict :holds="result.holds" /> <span class="condition-says">{{ sentence }}</span></template> <HowMany :count="result?.count" />
  </span>
</template>
