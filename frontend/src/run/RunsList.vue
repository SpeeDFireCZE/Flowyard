<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The list of the tab Runs (plan 16, Task 4): the runs of the workflow, newest first - when it began, a mark
     and a word of how it ended, how it started, where and how long (history.js rowOf); filters of
     state and environment; Load more. While a run of it goes on, the list is read again every 2 s, every 5 s while one
     waits for an answer (feed.js: a late answer to an older question is dropped, a failure keeps the runs it had and
     offers Try again; review of plan 16, I4, M5, M6). A click chooses a run (the parent puts it in the
     address); `loaded` tells the parent the newest run and whether a filter is on. -->
<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { runs } from "../api.js";
import { t } from "../texts.js";
import { createFeed } from "./feed.js";
import { rowOf } from "./history.js";

const props = defineProps({
  workflow: { type: String, required: true },
  chosen: { type: Number, default: null },
  types: { type: Object, default: () => ({}) }, // by type: how a run started, in a step's own words
});
const emit = defineEmits(["pick", "loaded"]);
const STATES = [["", "Every state"], ["success", "Done"], ["error", "Failed"], ["running", "Running"],
  ["queued", "Waits"], ["waiting", "Waits for an answer"], ["canceled", "Stopped"]];
const PLACES = [["", "Both"], ["uat", "UAT"], ["production", "Production"]];
const status = ref("");
const environment = ref("");
const feed = createFeed({
  page: (filters, page) => runs.list(props.workflow, { ...filters, page }),
  one: (id) => runs.read(id),
}, reactive({ items: [], page: 1, pages: 1, failed: false, loaded: false }));
const state = feed.state;
let timer = null;
const rows = computed(() => state.items.map((run) => rowOf(run, props.types)));
let gone = false;

async function after(loading) {
  window.clearTimeout(timer);
  await loading;
  if (gone) return;  // the tab was left meanwhile: a look on its way went on for good
  if (state.loaded) emit("loaded", { newest: state.items[0]?.id ?? null, filtered: Boolean(status.value || environment.value) });
  const pause = state.failed ? 2000 : feed.pause();
  if (pause) timer = window.setTimeout(() => after(feed.load(true)), pause);
}

watch([status, environment], () => after(feed.setFilters({ status: status.value, environment: environment.value })));
onMounted(() => after(feed.load(true)));
onBeforeUnmount(() => {
  gone = true;
  window.clearTimeout(timer);
});
defineExpose({ refresh: () => after(feed.load(true)) });
</script>

<template>
  <aside class="runs-list" :aria-label="t('Runs')">
    <div class="runs-list-filters">
      <label class="sr-only" for="runs-list-status">{{ t("State") }}</label>
      <select id="runs-list-status" v-model="status">
        <option v-for="[value, label] in STATES" :key="value" :value="value">{{ t(label) }}</option>
      </select>
      <label class="sr-only" for="runs-list-environment">{{ t("Environment") }}</label>
      <select id="runs-list-environment" v-model="environment">
        <option v-for="[value, label] in PLACES" :key="value" :value="value">{{ t(label) }}</option>
      </select>
    </div>
    <p v-if="state.failed" class="editor-note" role="alert">{{ t("The runs could not be loaded. Try again.") }}
      <button type="button" class="btn small" data-runs-again @click="after(feed.load(true))">{{ t("Try again") }}</button></p>
    <p v-if="!state.loaded && !state.failed" class="editor-note">{{ t("Loading…") }}</p>
    <ul v-else-if="state.loaded" class="runs-list-rows">
      <li v-for="row in rows" :key="row.id">
        <button type="button" class="runs-list-row" :class="`runs-row-${row.kind}`" :aria-current="row.id === chosen ? 'true' : null"
                :data-run-pick="row.id" @click="emit('pick', row.id)">
          <span class="runs-row-top"><span class="runs-row-mark" aria-hidden="true">{{ row.mark }}</span>
            <span class="runs-row-number">{{ row.title }}</span><span class="run-env" :class="`run-env-${row.place}`">{{ row.environment }}</span>
            <span class="runs-row-state">{{ row.state }}</span></span>
          <span class="runs-row-sub">{{ row.started }}<template v-if="row.took"> · {{ row.took }}</template></span>
        </button>
      </li>
      <li v-if="!rows.length" class="editor-note">{{ status || environment ? t("No runs match.") : t("No runs yet.") }}</li>
    </ul>
    <button v-if="state.loaded && state.page < state.pages" type="button" class="btn small" @click="after(feed.more())">{{ t("Load more") }}</button>
  </aside>
</template>
