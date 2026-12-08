<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Steps: the store at the right (design of the editor, E2). A click on a step adds it where the
     canvas was clicked; a step dragged out of it is dropped where it is let go. Sections (plans 69 and 72):
     Flowyard's own steps under the headings of their four groups, then under "Services" one for each service with
     its triggers marked, then the custom steps; each with its tile, Flowyard's own drawing; all folded when it opens,
     a search opens what matches. Escape or × closes it. -->
<script setup>
import { computed, onMounted, ref, watch } from "vue";
import { t } from "../texts.js";
import { isTrigger, storeSections } from "./sections.js";
import Icon from "../canvas/Icon.vue";
import { iconOfType, sectionIcon } from "../canvas/stepIcons.js";
import { touchFirst } from "../touch.js";

const props = defineProps({
  types: { type: Array, required: true },
  dragType: { type: String, required: true },
});
const emit = defineEmits(["add", "close", "new-package"]);
const query = ref("");
const search = ref(null);
// folded at every opening (plan 69; the owner, 8. 12.): the sections opened by hand, while the store is open
const open = ref(new Set());
// the sections folded by hand during a search (review of plans 69-73): a new search opens them all again
const folded = ref(new Set());
watch(query, () => { folded.value = new Set(); });
const shown = computed(() => storeSections(props.types, query.value, open.value, folded.value));

function toggle(key) {
  const which = query.value.trim() ? folded : open;
  const next = new Set(which.value);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  which.value = next;
}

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
    <template v-for="section in shown" :key="section.key">
      <p v-if="section.caption" class="store-caption">{{ t("Services#a caption of the store") }}</p>
      <section class="store-group" :data-store-section="section.key">
        <h3><button type="button" class="store-toggle" data-store-toggle
                    :aria-expanded="section.open ? 'true' : 'false'" :aria-controls="`store-section-${section.key}`"
                    @click="toggle(section.key)">
          <span class="store-arrow" aria-hidden="true">›</span>
          <span class="section-tile" :class="`svc-${section.key}`" aria-hidden="true"><Icon
                :path="sectionIcon(section.key)" :size="16" /></span>
          <span class="store-toggle-name">{{ section.label }}</span>
          <span class="store-count">{{ section.count }}</span></button></h3>
        <div v-show="section.open" :id="`store-section-${section.key}`" class="store-steps">
          <template v-for="part in section.parts" :key="part.key">
            <!-- Flowyard's own steps under the bigger headings of their groups (plan 72; the owner, 8. 12.): its
                 triggers under Triggers, so only a service's trigger carries the mark -->
            <h4 v-if="section.family === 'flowyard'" class="store-part" :data-store-part="part.key">
              {{ part.label }}</h4>
            <button v-for="type in part.steps" :key="type.type" type="button" class="store-step" draggable="true"
                    :data-step-type="type.type" @click="emit('add', type)" @dragstart="startDrag($event, type)">
              <span class="step-tile" :class="`tile-${type.group}`" aria-hidden="true"><Icon
                    :path="iconOfType(type)" /></span>
              <span class="store-step-text"><span class="store-step-name">{{ type.label }}<template
                    v-if="isTrigger(type) && section.family !== 'flowyard'"><span class="store-step-trigger"
                    aria-hidden="true">⚡</span><span
                    class="sr-only">, {{ t("Trigger#a step in the store") }}</span></template></span>
                <span class="store-step-about">{{ type.description }}</span></span>
            </button>
          </template>
        </div>
      </section>
    </template>
    <p v-if="!shown.length" class="store-hint">{{ t("Nothing found.") }}</p>
  </aside>
</template>
