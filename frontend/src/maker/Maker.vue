<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The maker of a custom step (plan 60; plan 61: a guide in five stages, the owner, 7. 12.: "nobody knows yet what
     is where"): a draft's file made stage by stage, each stage saying first what it is for with an example, every
     input with a hint, Back and Continue, what a stage still lacks counted on it and listed in it, and the step's
     window beside them as its user will see it. Saved 800 ms after the last change (with its revision: a save made
     meanwhile elsewhere stops it with a bar); Export and Install (its summary first: where it may connect). -->
<script setup>
import { fitsLeaving } from "../draftKeeper.js";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { t, tn } from "../texts.js";
import { makerApi } from "./api.js";
import { createSaver } from "./saver.js";
import { shaped } from "./draft.js";
import { STAGES, problemsBy, stageOf } from "./stages.js";
import GeneralTab from "./GeneralTab.vue";
import FieldsTab from "./FieldsTab.vue";
import ConnectStage from "./ConnectStage.vue";
import OperationsTab from "./OperationsTab.vue";
import StepPreview from "./StepPreview.vue";
import TryTab from "./TryTab.vue";

const props = defineProps({
  draft: { type: Number, required: true },
  back: { type: String, default: "/custom-steps" },
  mayInstall: { type: Boolean, default: false },
  kinds: { type: Array, default: () => [] },  // the sign-in kinds with their fields (the page, translated)
  guide: { type: String, default: "/custom-steps/guide" },
});

// Where the guide says more about each stage
const GUIDE_PART = { what: "guide-file", fields: "guide-file", connect: "guide-sign-in", does: "guide-blocks",
  try: "guide-ai" };
const SAVE_AFTER = 800;  // ms after the last change

const data = ref(null);
const problems = ref([]);
const fromVersion = ref(null);
const tab = ref("what");
const leftOut = ref([]);
const counts = computed(() => problemsBy(problems.value));
const at = computed(() => STAGES.findIndex((one) => one.key === tab.value));
const current = computed(() => STAGES[at.value]);
const stageProblems = computed(() => problems.value.filter((one) => stageOf(one.part) === tab.value));
const previewOpen = ref(false);

// Back and Continue: the stage before or after, its heading in view and focused (a screen reader reads where it is).
function go(by) {
  const next = STAGES[at.value + by];
  if (!next) return;
  tab.value = next.key;
  window.requestAnimationFrame(() => {
    const heading = document.getElementById("maker-stage-title");
    heading?.scrollIntoView({ block: "nearest" });
    heading?.focus({ preventScroll: true });
  });
}
const state = ref("saved");  // saved | changed | saving | conflict | failed
const installing = ref(false);
const installProblem = ref("");
const box = ref(null);
let loaded = false;
let saver = null;

function saverFor(revision) {
  return createSaver({
    send: (body, at) => makerApi.save(props.draft, body, at), revision, delay: SAVE_AFTER, data: () => data.value,
    onState: (name) => (state.value = name), onSaved: (body) => (problems.value = body.problems),
  });
}

async function load() {
  const found = await makerApi.read(props.draft);
  if (found.status !== 200) {
    state.value = "failed";
    return;
  }
  loaded = false;
  const left = [];
  data.value = shaped(found.body.data, left);  // a pasted file may leave out what is optional
  leftOut.value = [...new Set(left)];  // what was no object and is left out, said (review of plan 61)
  problems.value = found.body.problems;
  fromVersion.value = found.body.from_version;
  saver = saverFor(found.body.revision);
  state.value = "saved";
  setTimeout(() => (loaded = true));
}

// Saved before Try, Preview, Install or Export, so that they take what is shown: whether it is.
async function flush() {
  return saver ? saver.flush() : false;
}

watch(data, () => {
  if (loaded) saver?.changed();
}, { deep: true });

const stateText = computed(() => ({
  saved: t("Saved"), changed: t("Not saved yet"), saving: t("Saving…"),
  conflict: t("Changed meanwhile elsewhere"), failed: t("Could not be saved"),
})[state.value]);

const summary = computed(() => (data.value ? {
  // every protocol's hosts (review of plan 61, I3), as the section's summary names them
  hosts: Object.entries(data.value.allowed || {}).flatMap(([protocol, hosts]) => (Array.isArray(hosts) ? hosts : [])
    .map((host) => (protocol === "http" ? host : `${protocol.toUpperCase()}: ${host}`))),
  operations: (data.value.operations || []).map((one) => one.label || one.name),
  credential: data.value.credential?.kind || "",
} : null));

async function openInstall() {
  installProblem.value = "";
  if (!(await flush())) return;
  box.value?.showModal();
}

async function install() {
  installing.value = true;
  const found = await makerApi.install(props.draft);
  installing.value = false;
  if (found.status === 200) {
    window.location.assign(`${props.back}?saved=custom_step_installed`);
    return;
  }
  installProblem.value = found.body?.problems?.map((one) => one.message).join(" ") || t("Could not be installed.");
}

function onTabKey(event) {
  const by = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
  if (!by) return;
  event.preventDefault();
  tab.value = STAGES[(at.value + by + STAGES.length) % STAGES.length].key;
  document.getElementById(`maker-tab-${tab.value}`)?.focus();
}

// The page left or hidden (a phone switching apps; review of plan 60, I3) with a change not yet saved: it goes anyway
// (keepalive, without asking) when it is small enough for that; a larger draft asks before the page is left.
function pendingBody() {
  const pending = saver?.pending();
  return pending ? JSON.stringify(pending) : null;
}

// As the page closes: keepalive, which a browser sends even then (at most 64 KiB).
function sendNow() {
  const body = pendingBody();
  if (!body || !fitsLeaving(body)) return;  // in bytes (part D's review of 7. 12.: it counted letters)
  const pending = saver.pending();
  makerApi.save(props.draft, pending.data, pending.revision, true).catch(() => null);
}

function beforeLeaving(event) {
  const body = pendingBody();
  if (!body) return;
  if (!fitsLeaving(body)) {
    event.preventDefault();  // too large to go out as the page closes: the browser asks
    event.returnValue = "";
  } else sendNow();
}

function onHidden() {  // the page stays (a phone switched to another app): a usual save
  if (document.visibilityState === "hidden") saver?.flush();
}

async function exportFile() {
  if (await flush()) window.location.assign(makerApi.exportHref(props.draft));
}

onMounted(() => {
  load();
  window.addEventListener("beforeunload", beforeLeaving);
  window.addEventListener("pagehide", sendNow);
  document.addEventListener("visibilitychange", onHidden);
});
onBeforeUnmount(() => {
  window.removeEventListener("beforeunload", beforeLeaving);
  window.removeEventListener("pagehide", sendNow);
  document.removeEventListener("visibilitychange", onHidden);
});
</script>

<template>
  <div class="maker" data-maker>
    <p v-if="state === 'failed' && !data" class="settings-problem" role="alert">{{ t("This draft could not be read.") }}</p>
    <template v-if="data">
      <div class="page-head maker-head">
        <div>
          <h1>{{ data.name || t("Unnamed step") }}</h1>
          <p class="subtitle">
            <span>{{ t("Draft {version}", { version: data.version }) }}</span>
            <span v-if="fromVersion"> · {{ t("from {version}", { version: fromVersion }) }}</span>
            · <span class="maker-state" :class="`maker-state-${state}`" role="status" data-maker-state>{{ stateText }}</span>
          </p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn" data-maker-export @click="exportFile">{{ t("Export") }}</button>
          <button v-if="mayInstall" type="button" class="btn primary" :disabled="problems.length > 0" data-maker-install
                  @click="openInstall">{{ t("Install") }}</button>
        </div>
      </div>
      <div v-if="state === 'conflict'" class="notice notice-warning maker-conflict" role="alert">
        {{ t("Somebody saved this draft meanwhile. Reload it to go on; what you changed since is lost.") }}
        <button type="button" class="btn small" @click="load">{{ t("Reload") }}</button>
      </div>
      <p v-if="leftOut.length" class="notice notice-warning" role="status" data-maker-left-out>
        {{ t("Some parts of the file were no objects and are left out: {parts}.", { parts: leftOut.join(", ") }) }}</p>
      <p v-if="problems.length" class="maker-left" data-maker-problems role="status">
        {{ tn("{count} thing is still missing before it can be installed; each stage says its own.", problems.length) }}</p>
      <div class="maker-stages" role="tablist" :aria-label="t('Parts of the step')" @keydown="onTabKey">
        <button v-for="(one, index) in STAGES" :id="`maker-tab-${one.key}`" :key="one.key" type="button" role="tab"
                :aria-selected="tab === one.key" :aria-controls="`maker-panel-${one.key}`" :tabindex="tab === one.key ? 0 : -1"
                :data-maker-tab="one.key" @click="tab = one.key">
          <span class="maker-stage-number" aria-hidden="true">{{ index + 1 }}</span>
          <span class="maker-stage-label">{{ t(one.label) }}</span>
          <span v-if="counts[one.key]" class="maker-stage-count" data-maker-stage-count>
            <span aria-hidden="true">{{ counts[one.key] }}</span><span class="sr-only">{{ tn("{count} problem", counts[one.key]) }}</span></span>
        </button>
      </div>
      <div class="maker-body" :class="{ 'preview-open': previewOpen }">
        <section :id="`maker-panel-${tab}`" class="card maker-panel" role="tabpanel" :aria-labelledby="`maker-tab-${tab}`">
          <div class="maker-intro" data-maker-intro>
            <h2 id="maker-stage-title" tabindex="-1">{{ at + 1 }}. {{ t(current.label) }}</h2>
            <p>{{ t(current.intro, current.values || {}) }}</p>
            <a class="maker-intro-more" :href="`${guide}#${GUIDE_PART[tab]}`" target="_blank" rel="noopener">{{ t("More in the guide") }}</a>
          </div>
          <ul v-if="stageProblems.length" class="maker-stage-problems" data-maker-stage-problems>
            <li v-for="(problem, index) in stageProblems" :key="index">{{ problem.message }}</li>
          </ul>
          <GeneralTab v-if="tab === 'what'" :data="data" :problems="problems" />
          <FieldsTab v-else-if="tab === 'fields'" :data="data" :draft="draft" :flush="flush" />
          <ConnectStage v-else-if="tab === 'connect'" :data="data" :kinds="kinds" />
          <OperationsTab v-else-if="tab === 'does'" :data="data" />
          <TryTab v-else :data="data" :draft="draft" :flush="flush" :problems="problems" />
          <div class="maker-nav">
            <button v-if="at > 0" type="button" class="btn" data-maker-back @click="go(-1)">← {{ t(STAGES[at - 1].label) }}</button>
            <button v-if="at < STAGES.length - 1" type="button" class="btn primary" data-maker-continue @click="go(1)">
              {{ t("Continue: {stage}", { stage: t(STAGES[at + 1].label) }) }} →</button>
            <button v-else-if="mayInstall" type="button" class="btn primary" :disabled="problems.length > 0"
                    data-maker-install-end @click="openInstall">{{ t("Install") }}</button>
          </div>
        </section>
        <div class="maker-side">
          <button type="button" class="btn ghost maker-preview-toggle" :aria-expanded="previewOpen"
                  data-maker-preview-toggle @click="previewOpen = !previewOpen">
            {{ previewOpen ? t("Hide how it looks") : t("Show how it looks") }}</button>
          <StepPreview :data="data" :kinds="kinds" />
        </div>
      </div>
      <p><a class="btn" :href="back">{{ t("Back to Custom steps") }}</a></p>
      <dialog ref="box" class="dialog dialog-narrow" closedby="any" aria-labelledby="maker-install-title" data-maker-summary>
        <div class="dialog-head">
          <h2 id="maker-install-title" class="dialog-title">{{ t("Install {name} {version}?", { name: data.name, version: data.version }) }}</h2>
          <button type="button" class="btn icon ghost dialog-close" :aria-label="t('Close')" @click="box?.close()">×</button>
        </div>
        <dl class="facts">
          <div><dt>{{ t("May reach") }}</dt><dd data-summary-hosts>{{ summary.hosts.join(", ") || t("Nothing on the network") }}</dd></div>
          <div><dt>{{ t("Sign-in") }}</dt><dd>{{ summary.credential || t("None") }}</dd></div>
          <div><dt>{{ t("Operations") }}</dt><dd>{{ summary.operations.join(", ") }}</dd></div>
        </dl>
        <p class="dialog-text">{{ t("Every workflow sees an installed step. A version once installed never changes: Edit makes the next one.") }}</p>
        <p v-if="installProblem" class="settings-problem" role="alert">{{ installProblem }}</p>
        <div class="dialog-foot">
          <button type="button" class="btn" @click="box?.close()">{{ t("Cancel") }}</button>
          <button type="button" class="btn primary" :disabled="installing" data-maker-install-now @click="install">{{ t("Install") }}</button>
        </div>
      </dialog>
    </template>
  </div>
</template>
