<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The editor's menu at the pointer (plan 62; the owner, 8. 12.): opened by the right button or a long press. A menu
     by the keyboard (arrows, Home, End, Enter, Escape); a click elsewhere or a move of the canvas closes it. -->
<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { nextItem } from "../menu.js";
import { t } from "../texts.js";

const props = defineProps({
  x: { type: Number, required: true },
  y: { type: Number, required: true },
  items: { type: Array, required: true },  // [{action, label}]
});
const emit = defineEmits(["choose", "close"]);
const box = ref(null);
const at = ref(0);
// where it is drawn: at the pointer, moved back inside the window when it would cross its edge (review of plan 62)
const place = ref({ left: props.x, top: props.y });

function buttons() {
  return [...(box.value?.querySelectorAll("[role=menuitem]") || [])];
}
function onKey(event) {
  if (event.key === "Escape") {
    event.preventDefault();
    emit("close");
    return;
  }
  const next = nextItem(at.value, props.items.length, event.key);
  if (next === null) return;
  event.preventDefault();
  at.value = next;
  buttons()[next]?.focus();
}
function outside(event) {
  if (!box.value?.contains(event.target)) emit("close", event);
}
onMounted(async () => {
  await nextTick();
  const size = box.value?.getBoundingClientRect();
  if (size) {
    place.value = { left: Math.max(8, Math.min(props.x, window.innerWidth - size.width - 8)),
      top: Math.max(8, Math.min(props.y, window.innerHeight - size.height - 8)) };
  }
  buttons()[0]?.focus();
  window.addEventListener("pointerdown", outside, true);
});
onBeforeUnmount(() => window.removeEventListener("pointerdown", outside, true));
</script>

<template>
  <div ref="box" class="editor-menu nopan nodrag" role="menu" :aria-label="t('Editor menu')" data-editor-menu
       :style="{ left: `${place.left}px`, top: `${place.top}px` }" @keydown="onKey" @contextmenu.prevent>
    <button v-for="(item, index) in items" :key="item.action" type="button" role="menuitem" class="editor-menu-item"
            :tabindex="index === at ? 0 : -1" :data-menu-action="item.action" @click="emit('choose', item.action)">
      {{ t(item.label) }}</button>
  </div>
</template>

<style scoped>
.editor-menu {
  position: fixed;
  z-index: 40;
  display: flex;
  flex-direction: column;
  min-width: 200px;
  padding: 6px;
  border: 1px solid var(--line);
  border-radius: var(--radius-control);
  background: var(--surface);
  box-shadow: var(--shadow-float);
}
.editor-menu-item {
  padding: 8px 12px;
  border: 0;
  border-radius: calc(var(--radius-control) - 4px);
  background: transparent;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.editor-menu-item:hover, .editor-menu-item:focus-visible { background: var(--raised); outline: none; }
.editor-menu-item:focus-visible { box-shadow: inset 0 0 0 2px var(--focus); }
</style>
