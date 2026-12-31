<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- One value on its line (plan 91): what it is made from, then its changes one after another, with the value as it is by then under each. It
     holds nothing itself: every change of the line (lines.js) goes up. -->
<script setup>
import { computed, nextTick, ref } from "vue";
import { t } from "../texts.js";
import OfferedField from "../settings/OfferedField.vue";
import ChangeCard from "./ChangeCard.vue";
import ChangeMenu from "./ChangeMenu.vue";
import ValueView from "./ValueView.vue";
import { chosenOf, fieldOf, keyed, sourceProblem, withChosen, withSource } from "./lines.js";
import { emptyOf, operation } from "./operations.js";
import { asOffers, namesIn } from "./sources.js";

const props = defineProps({
  line: { type: Object, required: true },
  steps: { type: Array, default: () => [] }, // the names of the steps to choose from
  offered: { type: Array, default: null }, // the fields of its source; null where there is none to choose
  fields: { type: Array, required: true }, // those that may stand beside a number or a text in a change
  stages: { type: Array, required: true }, // [{result, waiting}] of its source and after each change (results.js), [] with no data
  tried: { type: Boolean, default: false },
  alone: { type: Boolean, default: true }, // the only value: another may be joined
  toTheEnd: { type: Boolean, default: false }, // the last value stands on the line too: the result below is another thing
});
const emit = defineEmits(["change", "join"]);
const MOST_CHANGES = 30;
const HERE = Intl.DateTimeFormat().resolvedOptions().timeZone;
const ZONES = asOffers([...new Set([HERE, "UTC", ...Intl.supportedValuesOf("timeZone")])]);
const PATTERNS = ["DD.MM.YYYY", "DD.MM.YYYY HH:mm", "YYYY-MM-DD", "YYYY-MM-DD HH:mm:ss", "DD/MM/YYYY", "MM/DD/YYYY", "HH:mm"];
const SOURCES = { input: "The input of this step", item: "The whole item", variable: "A project variable", text: "Your own text",
  now: "Current date and time", other: "The run and its files" };
const root = ref(null);
const adding = ref(false);
const count = computed(() => props.line.changes.length);
const problem = computed(() => sourceProblem(props.line));
const field = computed(() => fieldOf(props.line));
const isSaid = computed(() => Boolean(problem.value) && (props.tried || field.value !== ""));
// The value after so many changes, where it stands on the line; the last one is the result below
const valueAfter = (some) => (some < count.value || props.toTheEnd ? props.stages[some] : null);

// The focus on the first of `what` in the card of a change that takes it, else on its ×, or on Add when the card is gone.
async function focusAt(key, what) {
  await nextTick();
  const card = root.value?.querySelector(`[data-change-key="${key}"]`);
  const found = [...(card?.querySelectorAll(what) ?? [])].find((one) => !one.disabled) ?? card?.querySelector("[data-change-remove]");
  (found ?? root.value?.querySelector("[data-add-change]"))?.focus();
}
const focusOnAdd = () => focusAt(null, "");
async function choose(text) {
  const countBefore = count.value;
  const isPadded = props.offered.find((one) => one.value === text)?.isPadded;
  emit("change", withChosen(props.line, text, isPadded));
  await new Promise((done) => { setTimeout(done); }); // until the focus is where a click or Tab takes it
  const isFocusLost = document.activeElement === document.body; // the card it was going to went with the field before
  if (isFocusLost && count.value < countBefore) focusOnAdd();
}
function put(changes) {
  const next = keyed({ ...props.line, changes });
  emit("change", next);
  return next.changes;
}
function add(id) {
  adding.value = false;
  const made = put([...props.line.changes, emptyOf(id, { zone: HERE })]).at(-1);
  if (operation(id).settings.length) focusAt(made.key, ".build-settings input, .build-settings select");
  else focusOnAdd();
}
const set = (place, settings) => put(props.line.changes.map((one, at) => (at === place ? { ...one, settings } : one)));
function move(place, by) {
  const next = [...props.line.changes];
  const [one] = next.splice(place, 1);
  next.splice(place + by, 0, one);
  put(next);
  focusAt(one.key, by < 0 ? "[data-change-up]" : "[data-change-down]");
}
function remove(place) {
  const left = put(props.line.changes.filter((_one, at) => at !== place));
  focusAt((left[place] || left[place - 1])?.key, "[data-change-remove]");
}
function closeMenu() {
  adding.value = false;
  focusOnAdd();
}
</script>

<template>
  <ol ref="root" class="build-line">
    <li class="build-stop">
      <div class="build-source" role="group" :aria-label="t('Where the value comes from')">
        <label for="build-from">{{ t("Source#of a value") }}</label>
        <select id="build-from" :value="chosenOf(line)" data-build-from @change="emit('change', withSource(line, $event.target.value))">
          <option v-for="one in ['input', 'item']" :key="one" :value="one">{{ t(SOURCES[one]) }}</option>
          <optgroup v-if="steps.length" :label="t('Earlier steps')">
            <option v-for="one in steps" :key="one" :value="`step:${one}`">{{ one }}</option>
          </optgroup>
          <option v-for="one in ['variable', 'text', 'now', 'other']" :key="one" :value="one">{{ t(SOURCES[one]) }}</option>
        </select>
        <OfferedField v-if="offered" id="build-field" :key="chosenOf(line)" :value="field" autocomplete="off"
                      :param="{ name: 'field', label: t('Field'), suggestions: offered }"
                      :aria-label="t('Field')" :placeholder="t('Choose a field')" :aria-invalid="isSaid ? 'true' : null"
                      :aria-describedby="isSaid ? 'build-field-problem' : null" @change="choose" />
        <input v-else-if="line.from === 'text'" id="build-field" :value="line.own" type="text" autocomplete="off"
               :aria-label="t('Text')" :placeholder="t('Type it here')" @input="emit('change', { ...line, own: $event.target.value })">
      </div>
      <p v-if="isSaid" id="build-field-problem" class="settings-problem">{{ t(problem) }}</p>
      <ValueView v-if="valueAfter(0)" v-bind="valueAfter(0)" data-build-stage="0" />
    </li>
    <li v-for="(change, place) in line.changes" :key="change.key" class="build-stop">
      <ChangeCard :change="change" :place="place" :last="place === count - 1" :tried="tried"
                  :offers="{ fields, patterns: PATTERNS, zones: ZONES,
                             names: asOffers(namesIn(stages[place]?.result, change.id === 'field' ? 'object' : 'list')) }"
                  @settings="(settings) => set(place, settings)" @move="(by) => move(place, by)" @remove="remove(place)" />
      <ValueView v-if="valueAfter(place + 1)" v-bind="valueAfter(place + 1)" :data-build-stage="place + 1" />
    </li>
    <li class="build-stop build-add">
      <ChangeMenu v-if="adding" :kind="stages.at(-1)?.result?.kind ?? null" @pick="add" @close="closeMenu" />
      <template v-else>
        <button v-if="count < MOST_CHANGES" type="button" class="btn small" data-add-change @click="adding = true">+ {{
          count ? t("Add another change") : t("Add a change") }}</button>
        <button v-if="alone" type="button" class="btn small ghost" data-join @click="emit('join')">+ {{ t("Join another value") }}</button>
      </template>
    </li>
  </ol>
</template>
