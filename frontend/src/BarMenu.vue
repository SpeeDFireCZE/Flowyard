<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A button of the bar that drops a menu down (Save, Export; plan 17). It opens on its first item, the arrows, Home and
     End move along it, and it closes on a choice, Escape, a press outside or the focus leaving it; the focus goes back
     to the button unless something the choice opened took it. What it is given besides goes to the button. `arrowOnly`:
     the label is there for a screen reader and in the title, beside a button that says the first thing it does. -->
<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { leavesMenu, nextItem, pressedOnce } from "./menu.js";

defineOptions({ inheritAttrs: false });
defineProps({ label: { type: String, required: true }, disabled: { type: Boolean, default: false }, arrowOnly: { type: Boolean, default: false } });
const open = ref(false);
const box = ref(null);
const button = ref(null);
const items = () => [...(box.value?.querySelectorAll("[role=menuitem]") || [])];

async function flip() {
  open.value = !open.value;
  await nextTick();
  items()[0]?.focus();
}
// The focus back on the button, unless it is somewhere already.
async function back() {
  await nextTick();
  if (!document.activeElement || document.activeElement === document.body) button.value?.focus();
}
function close() {
  if (!open.value) return;
  open.value = false;
  back();
}
// Of an open menu only: the window it stands in has an Escape of its own.
function onEscape(event) {
  if (!open.value) return;
  event.stopPropagation();
  close();
}
function onKey(event) {
  const next = nextItem(items().indexOf(document.activeElement), items().length, event.key);
  if (next === null) return;
  event.preventDefault();
  items()[next].focus();
}
function onFocusOut(event) {
  if (leavesMenu(box.value, event.relatedTarget)) open.value = false;
}
function onPointerDown(event) {
  if (!box.value?.contains(event.target)) open.value = false;
}
onMounted(() => window.addEventListener("pointerdown", onPointerDown));
onBeforeUnmount(() => window.removeEventListener("pointerdown", onPointerDown));
defineExpose({ back });
</script>

<template>
  <span ref="box" class="save-menu" @focusout="onFocusOut" @keydown.esc="onEscape" @keydown.enter="pressedOnce">
    <button ref="button" type="button" class="btn small" v-bind="$attrs" aria-haspopup="menu" :aria-expanded="open"
            :aria-label="arrowOnly ? label : null" :title="arrowOnly ? label : null" :disabled="disabled" @click="flip">
      <template v-if="!arrowOnly">{{ label }} </template><span aria-hidden="true">▾</span></button>
    <span v-if="open" class="save-menu-list" role="menu" :aria-label="label" @keydown="onKey" @click="close"><slot /></span>
  </span>
</template>
