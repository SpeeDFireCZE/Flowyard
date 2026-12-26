<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A package's frame on the canvas (plan 38): drawn behind its steps, its head holds the name (a click renames it),
     the count of its steps, What is a package? (?), Fold or Unfold (− / +) and Unpack. Folded, it is one block where
     the package begins. The frame is moved only by its head (the owner, 7. 12.: a finger missing a step's dot moved
     the package); the rest lets the pointer through to the canvas. -->
<script setup>
import { inject, nextTick, onMounted, ref, watch } from "vue";
import { t, tn } from "../texts.js";
import { PACKAGE_ACTIONS } from "./packageActions.js";
import Icon from "./Icon.vue";
import { BIN } from "./icons.js";

const props = defineProps({ data: { type: Object, required: true } });
const HELP = "A package is a group of steps in a frame of their own. The workflow runs it with the step Run package, as "
  + "a function: the items come in through Package input, go through its steps and come back out through Package "
  + "output to the next step. Several Run package steps may run one package. Fold it to keep a long workflow tidy.";
const actions = inject(PACKAGE_ACTIONS);
const naming = ref(false);
const field = ref(null);
const help = ref(null);  // What is a package? in a dialog over the editor, never drawn small on the canvas
let drag = null;  // {pointer, x, y, zoom} while the head is dragged
const head = ref(null);

// The width the head takes, its parts side by side as drawn (the canvas's own pixels, at any zoom): the frame is never
// narrower (the owner, 7. 12.: folded, the name and its buttons did not fit).
function measure() {
  const element = head.value;
  if (!element) return;
  const parts = [...element.children].filter((one) => one.offsetWidth);
  const style = window.getComputedStyle(element);
  const gap = parseFloat(style.columnGap) || 0;
  const width = parts.reduce((sum, one) => sum + one.offsetWidth, 0) + gap * Math.max(0, parts.length - 1)
    + (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0) + 4;
  actions.measured(props.data.packageId, Math.ceil(width));
}
onMounted(() => nextTick(measure));
watch(() => [props.data.name, props.data.count, props.data.folded, props.data.marked, naming.value], () => nextTick(measure));
document.fonts?.ready.then(measure);

// The head drags the frame (with a mouse or a finger): the canvas moves it as the pointer goes (FlowView).
function headDown(event) {
  if (actions.readOnly.value || event.button > 0 || event.target.closest("button, input")) return;
  event.preventDefault();
  event.stopPropagation();
  event.currentTarget.setPointerCapture(event.pointerId);
  drag = { pointer: event.pointerId, x: event.clientX, y: event.clientY, zoom: actions.zoom() };
}

function headMove(event) {
  if (event.pointerId !== drag?.pointer) return;
  actions.moving(props.data.packageId, (event.clientX - drag.x) / drag.zoom, (event.clientY - drag.y) / drag.zoom);
}

// Let go; not `kept`: given up (the browser took the pointer: a scroll, a call), the package stays where it was (review of
// plan 61, M10).
function endDrag(event, kept) {
  if (event.pointerId !== drag?.pointer) return;
  drag = null;
  actions.moved(kept);
}

// Enter and Escape take the field away, and the browser says `change` as it goes: by then it is none of ours.
const keepName = () => field.value && actions.rename(props.data.packageId, field.value.value);
async function startNaming() {
  naming.value = true;
  await nextTick();
  field.value?.select();
}

function endNaming(keep) {
  if (keep) keepName();
  naming.value = false;
}
</script>

<template>
  <div class="package-frame" :class="{ 'package-folded': data.folded, 'package-chosen': actions.chosen.value.includes(data.packageId) }" data-package-frame :data-package="data.packageId">
    <div ref="head" class="package-head nodrag nopan" @pointerdown="headDown" @pointermove="headMove"
         @pointerup="endDrag($event, true)" @pointercancel="endDrag($event, false)">
      <input v-if="naming" ref="field" class="package-name-field nodrag" :value="data.name" maxlength="60"
             :aria-label="t('Package name')" @keydown.enter.prevent="endNaming(true)" @keydown.esc.prevent="endNaming(false)"
             @change="keepName" @blur="endNaming(true)">
      <button v-else type="button" class="package-name nodrag" :disabled="actions.readOnly.value" data-package-rename
              :title="t('Rename')" @click="startNaming">{{ data.name }}</button>
      <span class="package-count">{{ tn("{count} step", data.count) }}</span>
      <span v-if="data.marked" class="package-marked" data-package-marked :title="tn('{count} steps are marked', data.marked)">
        <span aria-hidden="true">!</span><span class="sr-only">{{ tn("{count} steps are marked", data.marked) }}</span></span>
      <button type="button" class="btn icon ghost small nodrag" data-package-help aria-haspopup="dialog"
              :aria-label="t('What is a package?')" :title="t('What is a package?')"
              @click="help?.showModal()">?</button>
      <button type="button" class="btn icon ghost small nodrag" data-package-fold :aria-expanded="!data.folded"
              :aria-label="data.folded ? t('Unfold') : t('Fold')" :title="data.folded ? t('Unfold') : t('Fold')"
              @click="actions.fold(data.packageId, !data.folded)">{{ data.folded ? "+" : "−" }}</button>
      <button v-if="!actions.readOnly.value" type="button" class="btn icon ghost small nodrag danger" data-package-delete
              :aria-label="t('Delete the package')" :title="t('Delete the package')" @click="actions.remove(data.packageId)">
        <Icon :path="BIN" :size="16" /></button>
      <button v-if="!actions.readOnly.value" type="button" class="btn ghost small nodrag" data-package-unpack
              @click="actions.unpack(data.packageId)">{{ t("Unpack") }}</button>
    </div>
    <Teleport to="body">
      <dialog ref="help" class="dialog dialog-narrow" closedby="any" :aria-labelledby="`package-help-${data.packageId}`"
              data-package-help-text>
        <div class="dialog-head">
          <h2 class="dialog-title" :id="`package-help-${data.packageId}`">{{ t("What is a package?") }}</h2>
          <button type="button" class="btn icon ghost dialog-close" :aria-label="t('Close')" @click="help?.close()">×</button>
        </div>
        <p class="dialog-text">{{ t(HELP) }}</p>
        <div class="dialog-foot"><button type="button" class="btn primary" @click="help?.close()">{{ t("Close") }}</button></div>
      </dialog>
    </Teleport>
  </div>
</template>

<style scoped>
.package-frame { width: 100%; height: 100%; border: 1.5px dashed var(--line-strong); border-radius: 14px;
  background: color-mix(in srgb, var(--surface) 55%, transparent); box-sizing: border-box; }
.package-folded { border-style: solid; background: var(--surface); }
/* chosen whole, as a chosen step (the owner, 7. 12.) */
.package-frame.package-chosen { border: 2.5px solid var(--focus); background: color-mix(in srgb, var(--focus) 10%, var(--surface));
  box-shadow: 0 0 0 5px color-mix(in srgb, var(--focus) 22%, transparent), 0 0 26px color-mix(in srgb, var(--focus) 45%, transparent); }
.package-head { display: flex; align-items: center; gap: 8px; padding: 6px 10px; cursor: grab; touch-action: none;
  white-space: nowrap; }
.package-head > * { flex-shrink: 0; }
.package-head :is(button, input) { cursor: pointer; }

.package-name { border: 0; background: none; color: var(--text); font-family: inherit; font-weight: 650; font-size: 14px; padding: 2px 4px;
  border-radius: 6px; cursor: text; }
.package-name:disabled { cursor: default; }
.package-name-field { font-family: inherit; font-size: 14px; padding: 2px 6px; width: 14em; }
.package-marked { width: 18px; height: 18px; border-radius: 50%; background: var(--warn); color: var(--bg); font-size: 12px;
  font-weight: 700; display: grid; place-items: center; }
.package-count { color: var(--text-muted); font-size: 12.5px; margin-right: auto; }
</style>
