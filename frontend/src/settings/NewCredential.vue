<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A new credential from the editor (spec 2026-11-29-flowyard-editor-new-credential-design.md; plan 25, Task 2):
     a window over the editor (a native modal dialog, put on the body) with the whole form of the Credentials
     page, drawn from what the server describes for the step's slot (newCredential.js), saved through the API.
     Escape and × close it only (the step window stays); a click beside it does not; closed, nothing typed is
     kept. Made, it says the new credential's id (made) and the step chooses it. -->
<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { t } from "../texts.js";
import { api } from "../api.js";
import { touchFirst } from "../touch.js";
import { STALE, bodyOf, emptyTyped, fieldsOf, fitChoices, keepListed, latestOnly, problemsByField } from "./newCredential.js";

const props = defineProps({
  workflow: { type: [Number, String], required: true },
  types: { type: Array, required: true }, // the kinds the step's slot takes
});
const emit = defineEmits(["made", "close"]);
const ENVIRONMENTS = [["production", "Production"], ["uat", "UAT (optional)"]];
const box = ref(null);
const description = ref(null);
const failed = ref("");
const typed = reactive({});
const problems = ref({});
const saving = ref(false);
const lists = ref(null); // the secrets of the chosen vault: {production: [ref], uat: [ref]}
const secretStatus = ref("");
// Every change of the vault or the scope asks, Flowyard too (it asks nothing): an older answer is dropped (I2).
const askSecrets = latestOnly((store, project, workflow) => (store ? api.vaultSecrets(store, project, workflow) : null));

const kind = computed(() => description.value?.kinds.find((one) => one.kind === typed.kind) || null);
const fields = computed(() => (description.value ? fieldsOf(description.value, typed.kind) : []));
const shown = computed(() => ["name", "type", "store", "workflow", "production_hosts", "uat_hosts",
  ...ENVIRONMENTS.flatMap(([environment]) => fields.value.map((field) => `${environment}.${field.name}`))]);

function messages(key) {
  return problems.value[key] || [];
}
function described(id, key, hint) {
  return [messages(key).length ? `${id}-error` : "", hint ? `${id}-hint` : ""].filter(Boolean).join(" ") || null;
}

// The secrets of the chosen vault for the scope: meanwhile no list (never another vault's or scope's, and no
// secret sent: bodyOf takes only listed ones); then a secret chosen stays while the new list has it, as on the page
// (review of plan 25, I1 and I2).
async function loadSecrets() {
  lists.value = null;
  secretStatus.value = typed.store ? t("Loading…") : "";
  try {
    const found = await askSecrets(typed.store, description.value.project.id, typed.whole ? "" : description.value.workflow.id);
    if (found === STALE) return;
    secretStatus.value = found?.error || "";
    const listed = found && !found.error ? found : null;
    keepListed(typed, listed);
    lists.value = listed;
  } catch {
    keepListed(typed, null);
    secretStatus.value = t("The secrets of the vault could not be listed.");
  }
}

function onKind() {
  fitChoices(description.value, typed);
}

async function create() {
  if (saving.value) return;
  saving.value = true;
  let made = false;
  try {
    const answer = await api.createCredential(bodyOf(description.value, typed, lists.value));
    if (answer.status === 201) {
      made = true; // Create stays off while the step reads its lists again (review of plan 25, M4)
      emit("made", answer.body.id);
      return;
    }
    problems.value = answer.body.problems ? problemsByField(answer.body.problems, shown.value)
      : { "": [answer.body.message || t("The credential could not be made.")] };
    await nextTick();
    box.value?.querySelector("[aria-invalid='true'], .settings-problem")?.focus?.();
  } catch {
    problems.value = { "": [t("The credential could not be made.")] };
  } finally {
    if (!made) saving.value = false;
  }
}

function close() {
  emit("close");
}
// Keys in this window are its own: neither the step window nor the editor behind it (Escape, its undo) sees them
// (review of plan 25, M5).
function onKey(event) {
  event.stopPropagation();
  if (event.key !== "Escape") return;
  event.preventDefault();
  close();
}
function onCancel(event) {
  event.preventDefault();
  close();
}

onMounted(async () => {
  box.value?.showModal();
  box.value?.focus();
  try {
    description.value = await api.credentialForm(props.workflow, props.types);
    Object.assign(typed, emptyTyped(description.value));
  } catch {
    failed.value = t("The form could not be loaded.");
    return;
  }
  await nextTick();
  if (!touchFirst()) box.value?.querySelector("#nc-name")?.focus();
});
onBeforeUnmount(() => {
  if (box.value?.open) box.value.close();
});
</script>

<template>
  <Teleport to="body">
    <dialog ref="box" class="dialog dialog-wide new-credential" tabindex="-1" closedby="closerequest"
            aria-labelledby="new-credential-title" aria-describedby="new-credential-text" data-new-credential
            @keydown="onKey" @cancel="onCancel">
      <div class="dialog-head">
        <h2 class="dialog-title" id="new-credential-title">{{ t("New credential") }}</h2>
        <button type="button" class="btn icon ghost dialog-close" :aria-label="t('Close')" data-new-credential-close
                @click="close">×</button>
      </div>
      <p class="dialog-text" id="new-credential-text">
        {{ t("Its values are kept encrypted. Nobody sees them again, you neither: they can only be written anew.") }}</p>
      <template v-if="failed">
        <p class="settings-problem" role="alert">{{ failed }}</p>
        <div class="dialog-foot"><button type="button" class="btn" @click="close">{{ t("Close") }}</button></div>
      </template>
      <p v-else-if="!description" class="hint" role="status">{{ t("Loading…") }}</p>
      <template v-else-if="!description.may_create">
        <p class="settings-problem" role="alert" data-new-credential-refused>{{ description.reason }}</p>
        <div class="dialog-foot"><button type="button" class="btn" @click="close">{{ t("Close") }}</button></div>
      </template>
      <form v-else class="dialog-form" novalidate data-new-credential-form @submit.prevent="create">
        <p v-for="message in messages('')" :key="message" class="settings-problem" role="alert" tabindex="-1">{{ message }}</p>
        <div class="field">
          <label for="nc-project">{{ t("Project") }}</label>
          <input id="nc-project" :value="description.project.name" readonly>
        </div>
        <div class="new-credential-scope">
          <label class="check-line"><input v-model="typed.whole" type="checkbox" data-whole-project @change="loadSecrets"
                 :aria-invalid="messages('workflow').length ? 'true' : null"
                 :aria-describedby="messages('workflow').length ? 'nc-workflow-error' : null">
            <span>{{ t("For the whole project") }}</span></label>
          <p v-if="!typed.whole" class="hint" data-only-workflow>
            {{ t("Only for the workflow {name}", { name: description.workflow.name }) }}</p>
          <div v-if="messages('workflow').length" id="nc-workflow-error" class="settings-problem" role="alert" tabindex="-1">
            <p v-for="message in messages('workflow')" :key="message">{{ message }}</p></div>
        </div>
        <div class="field">
          <label for="nc-name">{{ t("Name#of a project or workflow") }}</label>
          <input id="nc-name" v-model="typed.name" maxlength="100" autocomplete="off" data-new-credential-name
                 :aria-invalid="messages('name').length ? 'true' : null" :aria-describedby="described('nc-name', 'name')">
          <div v-if="messages('name').length" id="nc-name-error" class="field-error">
            <div><p v-for="message in messages('name')" :key="message">{{ message }}</p></div></div>
        </div>
        <div class="field">
          <label for="nc-type">{{ t("Kind") }}</label>
          <select id="nc-type" v-model="typed.kind" data-new-credential-type @change="onKind"
                  :aria-invalid="messages('type').length ? 'true' : null" :aria-describedby="described('nc-type', 'type')">
            <option v-for="one in description.kinds" :key="one.kind" :value="one.kind">{{ one.label }}</option>
          </select>
          <div v-if="messages('type').length" id="nc-type-error" class="field-error">
            <div><p v-for="message in messages('type')" :key="message">{{ message }}</p></div></div>
        </div>
        <p v-if="description.store_chosen === false" class="field-fact" data-new-credential-store-fixed>
          {{ t("Values kept in: {name}", { name: description.store_default_name }) }}
          <span class="hint">{{ t("An admin chose the place.") }}</span></p>
        <div v-else class="field">
          <label for="nc-store">{{ t("Values kept in") }}</label>
          <select id="nc-store" v-model="typed.store" data-new-credential-store @change="loadSecrets"
                  :aria-invalid="messages('store').length ? 'true' : null"
                  :aria-describedby="described('nc-store', 'store', true)">
            <option value="">Flowyard</option>
            <option v-for="store in description.stores" :key="store.id" :value="String(store.id)">{{ store.name }}</option>
          </select>
          <div v-if="messages('store').length" id="nc-store-error" class="field-error">
            <div><p v-for="message in messages('store')" :key="message">{{ message }}</p></div></div>
          <p id="nc-store-hint" class="hint">{{ t("Flowyard, or a vault an admin connected in Settings.") }}</p>
        </div>
        <p v-if="secretStatus" class="hint" role="status" data-secret-status>{{ secretStatus }}</p>
        <fieldset v-for="[environment, legend] in ENVIRONMENTS" :key="environment" class="credential-environment"
                  :data-environment="environment">
          <legend>{{ t(legend) }}</legend>
          <div v-for="field in fields" :key="`${typed.kind}-${field.name}`" class="field"
               :data-value-field="field.name">
            <label :for="`nc-${environment}-${field.name}`">{{ field.label }}</label>
            <select v-if="field.input === 'choice'" :id="`nc-${environment}-${field.name}`"
                    v-model="typed[environment][field.name]"
                    :aria-invalid="messages(`${environment}.${field.name}`).length ? 'true' : null"
                    :aria-describedby="described(`nc-${environment}-${field.name}`, `${environment}.${field.name}`, field.hint)">
              <option v-for="[value, label] in field.choices" :key="value" :value="value">{{ label }}</option>
            </select>
            <textarea v-else-if="field.input === 'lines'" :id="`nc-${environment}-${field.name}`" rows="4"
                      spellcheck="false" v-model="typed[environment][field.name]"
                      :aria-invalid="messages(`${environment}.${field.name}`).length ? 'true' : null"
                      :aria-describedby="described(`nc-${environment}-${field.name}`, `${environment}.${field.name}`, field.hint)"></textarea>
            <input v-else :id="`nc-${environment}-${field.name}`" :type="field.input === 'password' ? 'password' : 'text'"
                   v-model="typed[environment][field.name]" autocomplete="off" maxlength="10000"
                   :aria-invalid="messages(`${environment}.${field.name}`).length ? 'true' : null"
                   :aria-describedby="described(`nc-${environment}-${field.name}`, `${environment}.${field.name}`, field.hint)">
            <div v-if="messages(`${environment}.${field.name}`).length" :id="`nc-${environment}-${field.name}-error`"
                 class="field-error"><div>
              <p v-for="message in messages(`${environment}.${field.name}`)" :key="message">{{ message }}</p></div></div>
            <p v-if="field.hint" :id="`nc-${environment}-${field.name}-hint`" class="hint">{{ field.hint }}</p>
            <!-- a secret field may take a secret of the vault instead (names only) -->
            <div v-if="field.referable && typed.store && lists" class="field new-credential-pick" data-secret-pick>
              <label :for="`nc-${environment}-${field.name}-ref`">{{ t("From the vault") }}</label>
              <select :id="`nc-${environment}-${field.name}-ref`" v-model="typed.refs[environment][field.name]"
                      :data-secret-choice="environment">
                <option value="">{{ t("No: the value typed above") }}</option>
                <option v-for="ref in lists[environment] || []" :key="ref" :value="ref">{{ ref }}</option>
              </select>
            </div>
          </div>
          <div v-if="kind?.hosts" class="field">
            <label :for="`nc-${environment}-hosts`">{{ t("Hosts it may go to") }}</label>
            <textarea :id="`nc-${environment}-hosts`" v-model="typed[`${environment}_hosts`]" rows="3"
                      :data-hosts="environment"
                      :aria-invalid="messages(`${environment}_hosts`).length ? 'true' : null"
                      :aria-describedby="described(`nc-${environment}-hosts`, `${environment}_hosts`, true)"></textarea>
            <div v-if="messages(`${environment}_hosts`).length" :id="`nc-${environment}-hosts-error`" class="field-error">
              <div><p v-for="message in messages(`${environment}_hosts`)" :key="message">{{ message }}</p></div></div>
            <p :id="`nc-${environment}-hosts-hint`" class="hint">
              {{ environment === 'production' ? t("Its values go only to these hosts: required, except for a secret, which needs them only to go out with HTTP Request. One a line, such as api.example.com or *.example.com (which leaves out example.com itself).") : t("Required when UAT has values of its own.") }}</p>
          </div>
          <label v-if="environment === 'uat'" class="check-line"><input v-model="typed.uat_uses_production" type="checkbox">
            <span>{{ t("In UAT use the production values when it has none of its own") }}</span></label>
        </fieldset>
        <div class="dialog-foot">
          <button type="button" class="btn" data-new-credential-cancel @click="close">{{ t("Cancel") }}</button>
          <button type="submit" class="btn primary" :disabled="saving" data-new-credential-create>{{ t("Create credential") }}</button>
        </div>
      </form>
    </dialog>
  </Teleport>
</template>

<style>
/* The window of a new credential (plan 25): the page's dialog, with room between a field and its choice of the vault. */
.new-credential { overflow-wrap: anywhere; } /* a long name of a workflow wraps on a phone (review of plan 25, M1) */
.new-credential-scope { margin: 0 0 16px; }
.new-credential-scope .hint { margin: 2px 0 0; }
.new-credential .field.new-credential-pick { margin: 12px 0 0; }
</style>
