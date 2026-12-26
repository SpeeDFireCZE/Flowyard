<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A save to UAT or production asks for the version's name and notes first (the owner, 7. 12.: "release notes"):
     the name starts as the next version's number, the notes as what changed against the version in that environment;
     both may be changed or left. Save saves with them, Cancel saves nothing. Content as saved (`same`: the newest
     version's number) stays on that version with the name and notes it was made with: the dialog only says so. -->
<script setup>
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { t } from "../texts.js";
import { MAX_NOTE } from "../versionNotes.js";

const props = defineProps({
  target: { type: String, required: true },  // uat | production
  same: { type: Number, default: null },  // the content is this version already
  title: { type: String, default: "" },
  note: { type: String, default: "" },
});
const emit = defineEmits(["save", "cancel"]);
const box = ref(null);
const typedTitle = ref(props.title);
const typedNote = ref(props.note);
// the notes come a moment after the dialog (the version there is read first): not over what was typed meanwhile
watch(() => props.note, (note, before) => { if (typedNote.value === before) typedNote.value = note; });
const saveTo = computed(() => (props.target === "uat" ? t("Save to UAT") : t("Save to production")));

onMounted(async () => {
  box.value?.showModal();
  await nextTick();
  if (props.same) box.value?.querySelector("[data-save-confirm]")?.focus();
  else box.value?.querySelector("#save-title")?.select();
});

function save() {
  emit("save", props.same ? {} : { title: typedTitle.value.trim(), note: typedNote.value.trim() });
}
</script>

<template>
  <dialog ref="box" class="dialog dialog-narrow" closedby="closerequest" aria-labelledby="save-dialog-title"
          data-save-dialog @cancel.prevent="emit('cancel')">
    <form class="dialog-form" @submit.prevent="save">
      <div class="dialog-head">
        <h2 id="save-dialog-title" class="dialog-title">{{ saveTo }}</h2>
        <button type="button" class="btn icon ghost dialog-close" :aria-label="t('Close')" @click="emit('cancel')">×</button>
      </div>
      <p v-if="same" class="hint" data-save-same>{{ t("Nothing changed since version {number}: it goes there with its own name and notes.", { number: same }) }}</p>
      <template v-else>
      <div class="field">
        <label for="save-title">{{ t("Name of the version") }}</label>
        <input id="save-title" v-model="typedTitle" maxlength="120" autocomplete="off" data-save-title>
      </div>
      <div class="field">
        <label for="save-note">{{ t("Notes") }}</label>
        <textarea id="save-note" v-model="typedNote" rows="6" :maxlength="MAX_NOTE" aria-describedby="save-note-hint"
                  data-save-note />
        <p id="save-note-hint" class="hint">{{ t("What changed, as Flowyard found it against the version in this environment: change it as you like. It is shown in the history of versions.") }}</p>
      </div>
      </template>
      <div class="dialog-foot">
        <button type="button" class="btn" @click="emit('cancel')">{{ t("Cancel") }}</button>
        <button type="submit" class="btn primary" data-save-confirm>{{ saveTo }}</button>
      </div>
    </form>
  </dialog>
</template>
