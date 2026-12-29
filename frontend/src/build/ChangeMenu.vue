<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The changes to choose from (plan 91): in groups, the one that fits the value as it is by then first; each with a small example. Typing
     narrows them, the arrows go through them, Enter in the search takes the first, Escape closes the menu alone. -->
<script setup>
import { computed, onMounted, ref } from "vue";
import { t } from "../texts.js";
import { touchFirst } from "../touch.js";
import { OPERATIONS, groupsFor } from "./operations.js";
import { marked } from "./sources.js";

const props = defineProps({ kind: { type: String, default: null } }); // of the value it would change, as the preview names it
const emit = defineEmits(["pick", "close"]);
const root = ref(null);
const query = ref("");
const plainly = (text) => text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
const groups = computed(() => {
  const wanted = plainly(query.value.trim());
  const holds = (one) => [t(one.label), ...one.example].some((text) => plainly(text).includes(wanted));
  return groupsFor(props.kind).map(([id, label]) => ({ id, label, changes: OPERATIONS.filter((one) => one.group === id && holds(one)) }))
    .filter((group) => group.changes.length);
});

function onKey(event) {
  const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (step) {
    event.preventDefault();
    const all = [root.value.querySelector("input"), ...root.value.querySelectorAll("[data-pick]")];
    all[(all.indexOf(document.activeElement) + step + all.length) % all.length].focus();
  } else if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    emit("close");
  } else if (event.key === "Enter" && event.target.matches("input")) {
    event.preventDefault();
    const [first] = groups.value;
    if (query.value.trim() && first) emit("pick", first.changes[0].id);
  }
}
onMounted(() => {
  if (!touchFirst()) root.value.querySelector("input").focus();
  root.value.scrollIntoView?.({ block: "nearest" });
});
</script>

<template>
  <div ref="root" class="build-menu" role="group" :aria-label="t('Available changes')" data-change-menu @keydown="onKey">
    <div class="build-menu-head">
      <input v-model="query" type="search" autocomplete="off" :aria-label="t('Search changes')" :placeholder="t('Search changes')">
      <button type="button" class="btn icon ghost" :aria-label="t('Close')" @click="emit('close')">×</button>
    </div>
    <p v-if="!groups.length" class="hint">{{ t("Nothing found.") }}</p>
    <div class="build-groups">
      <section v-for="group in groups" :key="group.id" :aria-labelledby="`build-group-${group.id}`">
        <h3 :id="`build-group-${group.id}`">{{ t(group.label) }}</h3>
        <button v-for="one in group.changes" :key="one.id" type="button" class="build-pick" :data-pick="one.id"
                @click="emit('pick', one.id)">
          <span>{{ t(one.label) }}</span>
          <code v-if="one.example[0] !== one.example[1]" class="build-example"><span v-for="(piece, index) in marked(one.example[0] || '∅')"
                :key="index" :class="{ 'build-blank': piece.blank }">{{ piece.text }}</span> → {{ one.example[1] }}</code></button>
      </section>
    </div>
  </div>
</template>
