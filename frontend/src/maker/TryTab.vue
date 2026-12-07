<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The maker's Try (plan 60): an operation with its fields typed, an item (JSON) and a credential of the step's kind,
     run once on the server, now; what each block sent and got (the credential's secret masked) and the items that
     would go out. No run is kept. -->
<script setup>
import { computed, onMounted, ref, watch } from "vue";
import { t } from "../texts.js";
import { makerApi } from "./api.js";

const props = defineProps({
  data: { type: Object, required: true },
  draft: { type: Number, required: true },
  flush: { type: Function, required: true },
  problems: { type: Array, default: () => [] },
});
const operation = ref(props.data.operations[0]?.name || "");
const values = ref({});
const itemText = ref('{\n  "example": true\n}');
const credentials = ref([]);
const credential = ref("");
const running = ref(false);
const result = ref(null);
const problem = ref("");

const chosen = computed(() => props.data.operations.find((one) => one.name === operation.value));
const fields = computed(() => props.data.fields.filter((field) => chosen.value?.fields.includes(field.name)));

async function loadCredentials() {
  const found = await makerApi.credentials(props.draft);
  credentials.value = found.body?.credentials || [];
  if (!credentials.value.some((one) => String(one.id) === credential.value)) credential.value = "";
}

// Saved first: the credentials of the kind the draft names now (the server reads the saved draft).
async function refreshCredentials() {
  await props.flush();
  loadCredentials();
}

onMounted(refreshCredentials);
watch(() => props.data.credential?.kind, refreshCredentials);

function valueOf(field) {
  const typed = values.value[field.name];
  if (typed === undefined) return field.default ?? (field.kind === "switch" ? false : "");
  return typed;
}

function given() {
  const params = {};
  for (const field of fields.value) {
    let value = valueOf(field);
    if (field.kind === "number" && value !== "") value = Number(value);
    if (field.kind === "json" && typeof value === "string" && value.trim()) value = JSON.parse(value);
    params[field.name] = value;
  }
  return params;
}

async function run() {
  problem.value = "";
  result.value = null;
  let item;
  try {
    item = JSON.parse(itemText.value || "{}");
  } catch {
    problem.value = t("The item is no JSON.");
    return;
  }
  let params;
  try {
    params = given();
  } catch {
    problem.value = t("A JSON field is no JSON.");
    return;
  }
  running.value = true;
  await props.flush();
  const found = await makerApi.tryIt(props.draft, { operation: operation.value, params, item,
    credential_id: credential.value ? Number(credential.value) : null });
  running.value = false;
  if (found.status === 200) result.value = found.body;
  else problem.value = found.body?.problems?.map((one) => one.message).join(" ") || t("Try could not run.");
}

function shown(value) {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}
</script>

<template>
  <div class="maker-try" data-maker-try>
    <p v-if="problems.length" class="hint">{{ t("Try runs once the step has no problem left (see Before it can be installed).") }}</p>
    <div class="maker-two">
      <div class="settings-field">
        <label for="try-operation">{{ t("Operation") }}</label>
        <select id="try-operation" v-model="operation">
          <option v-for="one in data.operations" :key="one.name" :value="one.name">{{ one.label || one.name }}</option>
        </select>
      </div>
      <div v-if="data.credential" class="settings-field">
        <label for="try-credential">{{ t("Credential") }}</label>
        <select id="try-credential" v-model="credential" aria-describedby="try-credential-hint">
          <option value="">{{ t("None") }}</option>
          <option v-for="one in credentials" :key="one.id" :value="String(one.id)">{{ one.name }} · {{ one.project }}</option>
        </select>
        <p id="try-credential-hint" class="hint">{{ t("A project credential of this kind you may use; its UAT values.") }}</p>
      </div>
    </div>
    <div v-for="field in fields" :key="field.name" class="settings-field">
      <label v-if="field.kind !== 'switch'" :for="`try-${field.name}`">{{ field.label || field.name }}</label>
      <select v-if="field.kind === 'choice'" :id="`try-${field.name}`" :value="valueOf(field)"
              @change="values[field.name] = $event.target.value">
        <option v-for="choice in field.choices" :key="choice" :value="choice">{{ choice }}</option>
      </select>
      <label v-else-if="field.kind === 'switch'" class="check-line">
        <input type="checkbox" :checked="valueOf(field) === true" @change="values[field.name] = $event.target.checked">
        {{ field.label || field.name }}</label>
      <textarea v-else-if="field.kind === 'json'" :id="`try-${field.name}`" class="code" rows="3" :value="valueOf(field)"
                @input="values[field.name] = $event.target.value" />
      <input v-else :id="`try-${field.name}`" :type="field.kind === 'number' ? 'number' : 'text'" :value="valueOf(field)"
             @input="values[field.name] = $event.target.value">
    </div>
    <div class="settings-field">
      <label for="try-item">{{ t("The item (JSON)") }}</label>
      <textarea id="try-item" v-model="itemText" class="code" rows="4" spellcheck="false" aria-describedby="try-item-hint" />
      <p id="try-item-hint" class="hint">{{ t("What the step gets from the step before it: {expression} in its blocks.", { expression: "json" }) }}</p>
    </div>
    <button type="button" class="btn primary" :disabled="running || problems.length > 0" data-maker-run-once @click="run">
      {{ running ? t("Running…") : t("Run once") }}</button>
    <p v-if="problem" class="settings-problem" role="alert">{{ problem }}</p>
    <div v-if="result" class="maker-result" data-maker-result aria-live="polite">
      <p v-if="result.error" class="settings-problem" role="alert" data-maker-try-error>{{ result.error }}</p>
      <details v-for="(block, index) in result.blocks" :key="index" class="maker-trace" :open="Boolean(block.error)">
        <summary>{{ index + 1 }}. {{ block.use }}<span v-if="block.error" class="settings-state state-danger"> · {{ t("Failed") }}</span></summary>
        <template v-if="block.sent"><h3>{{ t("Sent") }}</h3><pre class="code">{{ shown(block.sent) }}</pre></template>
        <template v-if="block.got !== null"><h3>{{ t("Got") }}</h3><pre class="code">{{ shown(block.got) }}</pre></template>
        <p v-if="block.error" class="settings-problem">{{ block.error }}</p>
      </details>
      <template v-if="!result.error">
        <h3>{{ t("Items that would go out") }}</h3>
        <pre class="code" data-maker-items>{{ shown(result.items) }}</pre>
      </template>
    </div>
  </div>
</template>
