<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The cron of a Schedule (plan 63; the owner, 8. 12.: "cron, ale graficky vyklikat"): the text on top, the rule in
     words right under it (from the server), five rows of buttons kept in step with the text, the next five runs.
     A click toggles one value (on a row of every value, it chooses that one); a mouse drag toggles a run of them; a
     finger taps one at a time (a drag would fight the window's scroll). What is typed stays as typed; the buttons
     follow it while it reads and wait, disabled, while it does not. -->
<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { t, language } from "../texts.js";
import { api } from "../api.js";
import { ROWS, range, readCron, restricted, writeCron } from "../cron.js";

defineOptions({ inheritAttrs: false });  // its hint and what the server says of it are told with the field, not the box
const props = defineProps({
  id: { type: String, required: true },
  value: { type: String, default: "" },
  locked: { type: Boolean, default: false },
});
const emit = defineEmits(["update"]);

const DAYS = [["Mon#a short day", "Monday", 1], ["Tue#a short day", "Tuesday", 2], ["Wed#a short day", "Wednesday", 3],
  ["Thu#a short day", "Thursday", 4], ["Fri#a short day", "Friday", 5], ["Sat#a short day", "Saturday", 6],
  ["Sun#a short day", "Sunday", 0]];  // Monday first, as the app's days are; the value in cron's numbering
const MONTHS = [["Jan#a short month", "January#a month"], ["Feb#a short month", "February#a month"],
  ["Mar#a short month", "March#a month"], ["Apr#a short month", "April#a month"], ["May#a short month", "May#a month"],
  ["Jun#a short month", "June#a month"], ["Jul#a short month", "July#a month"], ["Aug#a short month", "August#a month"],
  ["Sep#a short month", "September#a month"], ["Oct#a short month", "October#a month"],
  ["Nov#a short month", "November#a month"], ["Dec#a short month", "December#a month"]];
const QUICK = [["every", "Every minute#of a cron", range(0, 59)], ["5", "Every 5#minutes", range(0, 59, 5)],
  ["15", "Every 15#minutes", range(0, 59, 15)], ["30", "Every 30#minutes", range(0, 59, 30)],
  ["hour", "On the hour", [0]]];
const numberButtons = (low, high) => range(low, high).map((value) => ({ value, label: String(value) }));
// the rows as drawn: minutes, hours, days of the week, then months and days of the month folded while every
const DRAWN = [
  { index: 0, legend: "Minutes", buttons: numberButtons(0, 59) },
  { index: 1, legend: "Hours", buttons: numberButtons(0, 23) },
  { index: 4, legend: "Days of the week",
    buttons: DAYS.map(([short, full, value]) => ({ value, label: short, aria: full })) },
  { index: 3, legend: "Months", folds: true,
    buttons: MONTHS.map(([short, full], at) => ({ value: at + 1, label: short, aria: full })) },
  { index: 2, legend: "Days of the month", folds: true, buttons: numberButtons(1, 31) },
];

const text = ref(props.value ?? "");
watch(() => props.value, (value) => { if ((value ?? "") !== text.value) text.value = value ?? ""; });
const reading = computed(() => readCron(text.value));
const rows = computed(() => (reading.value.ok ? reading.value.rows : null));
const either = computed(() => Boolean(rows.value) && restricted(rows.value[2], 2) && restricted(rows.value[4], 4));
const disabled = computed(() => props.locked || !rows.value);

function pressed(index, value) {
  return Boolean(rows.value) && restricted(rows.value[index], index) && rows.value[index].has(value);
}
function every(index) {
  return Boolean(rows.value) && !restricted(rows.value[index], index);
}
function quickPressed(values) {
  const row = rows.value?.[0];
  return Boolean(row) && row.size === values.length && values.every((value) => row.has(value));
}

function written(index, change) {
  const next = rows.value.map((row) => new Set(row));
  change(next[index]);
  return writeCron(next);
}
function set(index, value, on) {
  text.value = written(index, (row) => {
    if (!restricted(row, index)) row.clear();  // on a row of every value, a click chooses that one
    if (on) row.add(value);
    else row.delete(value);
  });
}
function commit() {
  emit("update", text.value);
}
function clearRow(index) {
  if (disabled.value) return;
  text.value = written(index, (row) => row.clear());  // an empty row is written `*`
  commit();
}
function quick(values) {
  if (disabled.value) return;
  text.value = written(0, (row) => { row.clear(); values.forEach((value) => row.add(value)); });
  commit();
}

// A click (the keyboard, a finger, a mouse that did not start a drag here) toggles one value.
let painting = null;
let painted = false;
function click(event, index, value) {
  if (disabled.value) return;
  // a key's click (detail 0) is never the end of a drag (review of plan 63, M2)
  if (painted && event.detail !== 0) { painted = false; return; }
  set(index, value, !pressed(index, value));
  commit();
}
// A mouse drag toggles every button it passes to the first one's new state, then saves once.
function down(event, index, value) {
  if (disabled.value || event.pointerType !== "mouse" || event.button !== 0) return;
  painting = { index, on: !pressed(index, value) };
  painted = true;
  set(index, value, painting.on);
  window.addEventListener("pointerup", up, { once: true });
}
function enter(index, value) {
  if (painting && painting.index === index && pressed(index, value) !== painting.on) set(index, value, painting.on);
}
function up() {
  if (!painting) return;
  painting = null;
  commit();
  // a drag that ends on another button sends its click to their parent: the next key or tap must count (review)
  setTimeout(() => { painted = false; });
}
onBeforeUnmount(() => window.removeEventListener("pointerup", up));

// The words and the next runs, from the server (the scheduler's own reading), 300 ms after the last change.
const says = ref("");
const runs = ref([]);
const error = ref("");
let timer = null;
let asked = 0;
function format(stamp, zone) {
  const options = { weekday: "short", day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" };
  try {
    return new Intl.DateTimeFormat(language(), { ...options, timeZone: zone }).format(new Date(stamp));
  } catch {
    return new Intl.DateTimeFormat(language(), options).format(new Date(stamp));
  }
}
async function ask(cron) {
  const mine = ++asked;
  const answer = await api.nextRuns(cron);
  if (mine !== asked) return;  // a newer text is being asked
  says.value = answer.says || "";
  runs.value = (answer.runs || []).map((stamp) => format(stamp, answer.zone));
  error.value = answer.error ?? "";
}
watch(text, (cron) => {
  clearTimeout(timer);
  if (!reading.value.ok) {
    says.value = "";
    runs.value = [];
    error.value = t("This cron cannot be read yet.");
  }
  timer = setTimeout(() => ask(cron), 300);
}, { immediate: true });
onBeforeUnmount(() => clearTimeout(timer));
</script>

<template>
  <div class="cron-field" data-cron>
    <input :id="id" class="cron-text" data-cron-text type="text" spellcheck="false" autocomplete="off"
           :value="text" :readonly="locked" :required="$attrs.required" :aria-invalid="error ? 'true' : $attrs['aria-invalid']"
           :aria-describedby="[`${id}-says`, $attrs['aria-describedby']].filter(Boolean).join(' ')"
           @input="text = $event.target.value" @change="commit">
    <p :id="`${id}-says`" class="cron-says" data-cron-says aria-live="polite">{{ says }}</p>
    <p v-if="error" class="settings-problem" data-cron-error>{{ error }}</p>
    <p v-if="either" class="hint" data-cron-either>
      {{ t("A day that fits either the days of the month or the days of the week runs.") }}</p>
    <template v-for="row in DRAWN" :key="row.index">
      <component :is="row.folds ? 'details' : 'div'" class="cron-fold" :open="row.folds && !every(row.index) ? true : null">
        <summary v-if="row.folds" class="cron-summary">{{ t(row.legend) }}</summary>
        <fieldset class="cron-row" :data-cron-row="ROWS[row.index].name" :disabled="disabled">
          <legend :class="{ 'sr-only': row.folds }">{{ t(row.legend) }}</legend>
          <!-- the minutes' quick choices; their Every minute is their All -->
          <div v-if="row.index === 0" class="cron-quick">
            <button v-for="[key, label, values] in QUICK" :key="key" type="button" class="cron-button"
                    :data-cron-quick="key" :data-cron-all="key === 'every' ? 'minute' : null"
                    :aria-pressed="quickPressed(values)" @click="quick(values)">{{ t(label) }}</button>
          </div>
          <div class="cron-values" :class="`cron-values-${ROWS[row.index].name}`">
            <button v-if="row.index !== 0" type="button" class="cron-button cron-all" :data-cron-all="ROWS[row.index].name"
                    :aria-pressed="every(row.index)" @click="clearRow(row.index)">{{ t("All#of a cron's row") }}</button>
            <button v-for="button in row.buttons" :key="button.value" type="button" class="cron-button"
                    :data-cron-value="button.value" :aria-pressed="pressed(row.index, button.value)"
                    :aria-label="button.aria ? t(button.aria) : null"
                    @click="click($event, row.index, button.value)"
                    @pointerdown="down($event, row.index, button.value)"
                    @pointerenter="enter(row.index, button.value)">{{ button.aria ? t(button.label) : button.label }}</button>
          </div>
        </fieldset>
      </component>
    </template>
    <div class="cron-runs" data-cron-runs>
      <p class="cron-runs-title">{{ t("Next runs") }}</p>
      <ol>
        <li v-for="(run, at) in runs" :key="at">{{ run }}</li>
      </ol>
    </div>
  </div>
</template>

<style>
.cron-field { display: grid; gap: 8px; min-width: 0; }
.cron-text { width: 100%; font-variant-numeric: tabular-nums; }
.cron-says { margin: 0; font-weight: 600; min-height: 1.4em; }
.cron-fold { min-width: 0; }
.cron-summary { cursor: pointer; font-weight: 600; padding: 4px 0; }
.cron-row { border: 0; padding: 0; margin: 0; min-width: 0; display: grid; gap: 6px; }
.cron-row legend { font-weight: 600; padding: 0; margin-bottom: 4px; }
.cron-quick, .cron-values { display: flex; flex-wrap: wrap; gap: 4px; }
.cron-button {
  min-width: 36px; min-height: 32px; padding: 0 8px; border: 1px solid var(--line-strong); border-radius: var(--radius-control);
  background: var(--surface); color: var(--text); font: inherit; font-size: 13px; font-variant-numeric: tabular-nums;
  cursor: pointer; user-select: none; transition: background-color 0.15s ease-out, border-color 0.15s ease-out;
}
.cron-button:hover { background: var(--raised); }
.cron-button[aria-pressed="true"] { border-color: transparent; background: var(--primary); color: var(--on-primary); font-weight: 600; }
.cron-button:disabled { opacity: 0.45; cursor: not-allowed; }
.cron-all { margin-right: 6px; }
.cron-runs-title { margin: 4px 0 2px; font-weight: 600; }
.cron-runs ol { margin: 0; padding-left: 20px; font-variant-numeric: tabular-nums; }
</style>
