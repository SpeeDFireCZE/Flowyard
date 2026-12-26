<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A sticky note's window (plan 62; the owner, 8. 12.): its text and where it is, stuck to a step's side or free on
     the canvas. From Add a sticky note (the step the menu was opened on chosen), and from Edit (Remove there too). -->
<script setup>
import { nextTick, onMounted, ref } from "vue";
import { t } from "../texts.js";
import { MAX_NOTE_TEXT, NOTE_SIDES } from "../graph.js";
import { noteFrom } from "./noteForm.js";

const props = defineProps({
  steps: { type: Array, required: true },  // [{id, name}]
  note: { type: Object, default: null },  // the note edited; none: a new one
  step: { type: String, default: "" },  // the step the menu was opened on
  at: { type: Array, default: () => [0, 0] },  // a new free note's place
  refused: { type: String, default: "" },  // why the workflow took no more notes
});
const emit = defineEmits(["save", "cancel", "remove"]);
const box = ref(null);
const SIDE_NAMES = { top: "Top", right: "Right", bottom: "Bottom", left: "Left" };
const form = ref({
  text: props.note?.text || "",
  where: (props.note ? props.note.step : props.step) ? "step" : "free",
  step: props.note?.step || props.step || "",
  side: props.note?.side || "right",
});
const problem = ref(null);

onMounted(async () => {
  box.value?.showModal();
  await nextTick();
  box.value?.querySelector("#note-text")?.focus();
});

function save() {
  // a free note being edited stays where it lies; one made free from a stuck one comes where the menu opened
  const place = props.note?.position || props.at;
  const found = noteFrom(form.value, place);
  if (!found.ok) {
    problem.value = found;
    nextTick(() => box.value?.querySelector(`#note-${found.field}`)?.focus());
    return;
  }
  emit("save", found.note);
}
</script>

<template>
  <dialog ref="box" class="dialog dialog-narrow" closedby="closerequest" aria-labelledby="note-window-title"
          data-note-window @cancel.prevent="emit('cancel')">
    <form class="dialog-form" @submit.prevent="save">
      <div class="dialog-head">
        <h2 id="note-window-title" class="dialog-title">{{ note ? t("Edit the note") : t("Add a sticky note") }}</h2>
        <button type="button" class="btn icon ghost dialog-close" :aria-label="t('Close')" @click="emit('cancel')">×</button>
      </div>
      <div class="field">
        <label for="note-text">{{ t("Text") }}</label>
        <textarea id="note-text" v-model="form.text" rows="5" :maxlength="MAX_NOTE_TEXT" data-note-text
                  :aria-invalid="problem?.field === 'text' ? 'true' : null"
                  :aria-describedby="problem?.field === 'text' ? 'note-text-problem' : null" />
        <p v-if="problem?.field === 'text'" id="note-text-problem" class="field-error" role="alert">{{ t(problem.message) }}</p>
      </div>
      <fieldset class="field">
        <legend class="field-label">{{ t("Where") }}</legend>
        <label class="choice"><input v-model="form.where" type="radio" value="step" data-note-where="step">
          {{ t("Stuck to a step") }}</label>
        <label class="choice"><input v-model="form.where" type="radio" value="free" data-note-where="free">
          {{ t("Free on the canvas") }}</label>
      </fieldset>
      <template v-if="form.where === 'step'">
        <div class="field">
          <label for="note-step">{{ t("Step") }}</label>
          <select id="note-step" v-model="form.step" data-note-step
                  :aria-invalid="problem?.field === 'step' ? 'true' : null"
                  :aria-describedby="problem?.field === 'step' ? 'note-step-problem' : null">
            <option value="" disabled>{{ t("Choose a step") }}</option>
            <option v-for="one in steps" :key="one.id" :value="one.id">{{ one.name }}</option>
          </select>
          <p v-if="problem?.field === 'step'" id="note-step-problem" class="field-error" role="alert">{{ t(problem.message) }}</p>
        </div>
        <fieldset class="field">
          <legend class="field-label">{{ t("Side") }}</legend>
          <label v-for="side in NOTE_SIDES" :key="side" class="choice">
            <input v-model="form.side" type="radio" :value="side" :data-note-side="side"> {{ t(SIDE_NAMES[side]) }}</label>
        </fieldset>
      </template>
      <p v-if="refused" class="field-error" role="alert" data-note-refused>{{ refused }}</p>
      <div class="dialog-foot">
        <button v-if="note" type="button" class="btn danger" data-note-remove @click="emit('remove')">{{ t("Remove the note") }}</button>
        <button type="button" class="btn" @click="emit('cancel')">{{ t("Cancel") }}</button>
        <button type="submit" class="btn primary" data-note-save>{{ t("Save") }}</button>
      </div>
    </form>
  </dialog>
</template>
