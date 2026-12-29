<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A value as it is by then (plan 91): what the preview said of it, with its blanks at the ends and the ends of its lines seen, and
     its kind; or why it cannot be. A screen reader hears the text itself, not the signs. -->
<script setup>
import { computed } from "vue";
import { t } from "../texts.js";
import { marked } from "./sources.js";

const props = defineProps({
  result: { type: Object, default: null }, // {result, kind, error} of the preview; null while nobody knows
  waiting: { type: Boolean, default: false }, // for a newer one
});
const KINDS = { text: "text#a type", number: "number#a type", "yes/no": "yes/no#a type", list: "list#a type", object: "object#a type" };
const empty = computed(() => props.result?.result === "" || props.result?.kind === "empty");
const pieces = computed(() => (props.result?.kind === "text" ? marked(props.result.result) : [{ text: props.result?.result ?? "" }]));
</script>

<template>
  <span class="build-value" :class="{ 'is-waiting': waiting, 'is-wrong': result?.error }">
    <span v-if="!result" class="build-nothing" aria-hidden="true">…</span>
    <span v-else-if="result.error" class="build-error">{{ result.error }}</span>
    <span v-else-if="empty" class="build-nothing">{{ t("empty#a value") }}</span>
    <template v-else>
      <code class="build-shown" aria-hidden="true"><span v-for="(piece, index) in pieces" :key="index"
            :class="{ 'build-blank': piece.blank }">{{ piece.text }}</span></code>
      <span class="sr-only">{{ result.result }}</span>
      <span class="build-kind">{{ t(KINDS[result.kind]) }}</span>
    </template>
  </span>
</template>
