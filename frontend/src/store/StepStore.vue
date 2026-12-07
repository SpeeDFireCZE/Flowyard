<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Steps: the store at the right (design of the editor, E2). A click on a step adds it where the
     canvas was clicked; a step dragged out of it is dropped where it is let go. Search by name,
     groups in their colours; Escape or × closes it. -->
<script setup>
import { computed, onMounted, ref } from "vue";
import { t } from "../texts.js";
import { PACKAGE_ENDS } from "../graph.js";
import Icon from "../canvas/Icon.vue";
import { iconOfType } from "../canvas/stepIcons.js";
import { touchFirst } from "../touch.js";

const props = defineProps({
  types: { type: Array, required: true },
  dragType: { type: String, required: true },
});
const emit = defineEmits(["add", "close", "new-package"]);
const query = ref("");
const search = ref(null);
const GROUPS = [["trigger", "Triggers"], ["action", "Actions"], ["logic", "Logic"], ["data", "Data"]];

const shown = computed(() => {
  const wanted = query.value.trim().toLowerCase();
  return GROUPS.map(([group, title]) => ({
    group, title: t(title),
    steps: props.types.filter((type) => type.group === group && !PACKAGE_ENDS.includes(type.type) && (!wanted
      || type.label.toLowerCase().includes(wanted) || type.description.toLowerCase().includes(wanted))),
  })).filter((part) => part.steps.length);
});

function startDrag(event, type) {
  event.dataTransfer.setData(props.dragType, type.type);
  event.dataTransfer.effectAllowed = "copy";
}

// The search takes the focus with a mouse; on a touch screen the store itself (no keyboard, no zoom).
const store = ref(null);
onMounted(() => (touchFirst() ? store.value?.focus() : search.value?.focus()));
</script>

<template>
  <aside ref="store" class="store" tabindex="-1" :aria-label="t('Steps')" @keydown.esc="emit('close')">
    <div class="store-head">
      <h2>{{ t("Steps") }}</h2>
      <button type="button" class="btn icon ghost" :aria-label="t('Close')" @click="emit('close')">×</button>
    </div>
    <label class="sr-only" for="store-search">{{ t("Search steps") }}</label>
    <input id="store-search" ref="search" v-model="query" type="search" class="store-search"
           :placeholder="t('Search steps')" autocomplete="off">
    <p class="store-hint">{{ t("Drag to the canvas, or click to add") }}</p>
    <!-- a package of steps (plan 38): a frame with its two ends, called by Run package -->
    <button type="button" class="btn small store-package" data-new-package @click="emit('new-package')">
      + {{ t("New package") }}</button>
    <section v-for="part in shown" :key="part.group" class="store-group">
      <h3>{{ part.title }}</h3>
      <button v-for="type in part.steps" :key="type.type" type="button" class="store-step" draggable="true"
              :data-step-type="type.type" @click="emit('add', type)" @dragstart="startDrag($event, type)">
        <span class="step-tile" :class="`tile-${type.group}`" aria-hidden="true"><Icon :path="iconOfType(type)" /></span>
        <span class="store-step-text"><span class="store-step-name">{{ type.label }}</span>
          <span class="store-step-about">{{ type.description }}</span></span>
      </button>
    </section>
    <p v-if="!shown.length" class="store-hint">{{ t("Nothing found.") }}</p>
  </aside>
</template>
