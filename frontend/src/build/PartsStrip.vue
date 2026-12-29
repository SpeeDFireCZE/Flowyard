<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- What a joined value is made of (plan 92), as it is read: a text, a value, a text, a value… The texts are typed here; a value shows what it
     gives now on one line, or the name of its field while nobody knows, and the pressed one is open below, where it is moved and taken away.
     A text may have more lines: Enter in it begins one. -->
<script setup>
import { computed } from "vue";
import { t } from "../texts.js";
import { fieldOf, isReady } from "./lines.js";
import { MOST_VALUES } from "./operations.js";
import { oneLine } from "./sources.js";

const props = defineProps({
  texts: { type: Array, required: true },
  values: { type: Array, required: true }, // lines.js
  results: { type: Array, required: true }, // of each {result, waiting} (results.js); [] with no data
  open: { type: Number, required: true },
  tried: { type: Boolean, default: false },
});
const emit = defineEmits(["open", "text", "join", "move", "remove"]);
const MOST = 60; // letters of a value; the rest is on its line
const shown = computed(() => props.values.map((line, at) => {
  const { result, waiting } = props.results[at] ?? {};
  const isKnown = Boolean(result) && !result.error;
  const isMissing = !isReady(line);
  return { text: isKnown ? oneLine(result.result, MOST) || t("empty#a value") : fieldOf(line) || "…",
    looks: { "is-known": isKnown, "is-waiting": waiting, "is-missing": isMissing, "is-wrong": Boolean(result?.error) || (props.tried && isMissing) } };
}));
const linesOf = (text) => text.split("\n");
const widthOf = (text) => Math.max(3, ...linesOf(text).map((one) => Math.ceil(one.length * 0.85)));
function textLabel(at) {
  if (at === 0) return t("Text at the start");
  return at === props.values.length ? t("Text at the end") : t("Text between value {first} and value {second}", { first: at, second: at + 1 });
}
</script>

<template>
  <div class="build-parts" role="group" :aria-label="t('What the value is made of')" data-build-parts>
    <template v-for="(text, at) in texts" :key="at">
      <textarea class="build-part-text" autocomplete="off" spellcheck="false" :value="text" :rows="linesOf(text).length" :cols="widthOf(text)"
                :placeholder="t('text#between two values')" :aria-label="textLabel(at)" :data-part-text="at"
                @input="emit('text', at, $event.target.value)"></textarea>
      <button v-if="shown[at]" type="button" class="build-part" :class="shown[at].looks" :data-part="at" :aria-pressed="at === open ? 'true' : 'false'"
              :aria-label="t('Value {number}: {value}', { number: at + 1, value: shown[at].text })" @click="emit('open', at)">{{ shown[at].text }}</button>
    </template>
    <button v-if="values.length < MOST_VALUES" type="button" class="btn small ghost" data-join @click="emit('join')">+ {{ t("Another value") }}</button>
  </div>
  <div class="build-part-head">
    <h3>{{ t("Value {number} of {count}", { number: open + 1, count: values.length }) }}</h3>
    <button type="button" class="btn icon ghost" data-part-move="-1" :disabled="open === 0"
            :aria-label="t('Move the value to the left')" @click="emit('move', -1)">←</button>
    <button type="button" class="btn icon ghost" data-part-move="1" :disabled="open === values.length - 1"
            :aria-label="t('Move the value to the right')" @click="emit('move', 1)">→</button>
    <button type="button" class="btn icon ghost" data-part-remove :aria-label="t('Remove the value')" @click="emit('remove')">×</button>
  </div>
</template>
