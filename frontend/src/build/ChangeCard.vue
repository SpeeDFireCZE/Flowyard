<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- One change of a value with its settings (plan 91; operations.js says which): a choice, a text with what is often written there to
     click, a whole number, or a value that may be another field. What is wrong with a setting stands under it: a hint while it is
     empty, a mistake once somebody wrote it or wants to go on (`tried`). -->
<script setup>
import { computed } from "vue";
import { t } from "../texts.js";
import OfferedField from "../settings/OfferedField.vue";
import { patternSample } from "../settings/datePattern.js";
import { operation, problemsOf, shownSettings } from "./operations.js";
import { operandOf, operandText, retyped } from "./sources.js";

const props = defineProps({
  change: { type: Object, required: true }, // {key, id, settings}
  place: { type: Number, required: true }, // among the changes, from 0
  last: { type: Boolean, default: false },
  tried: { type: Boolean, default: false },
  offers: { type: Object, required: true }, // {fields: the input's and the variables, names: of the value before it, patterns, zones}
});
const emit = defineEmits(["settings", "move", "remove"]);
const made = computed(() => operation(props.change.id));
const settings = computed(() => shownSettings(props.change));
const problems = computed(() => problemsOf(props.change));
const idOf = (setting) => `build-${props.change.key}-${setting.name}`;
const kept = {}; // by the setting: what was written for each type of it
const OPERANDS = { text: "a text", number: "a number", field: "another field" };

function set(name, value) {
  emit("settings", { ...props.change.settings, [name]: value });
}
const valueOf = (setting) => props.change.settings[setting.name];
const writtenIn = (setting) => (setting.kind === "operand" ? operandText(valueOf(setting)) : valueOf(setting));
const isWrong = (setting) => Boolean(problems.value[setting.name]) && (props.tried || writtenIn(setting) !== "");
function saidOf(setting) {
  const told = [problems.value[setting.name] && `${idOf(setting)}-problem`, setting.hint && `${idOf(setting)}-hint`].filter(Boolean);
  return { "aria-invalid": isWrong(setting) ? "true" : null, "aria-describedby": told.join(" ") || null };
}
// What is often written there: signs by their names, patterns by the way they write now.
function chips({ offered }) {
  if (Array.isArray(offered)) return offered.map(([value, label]) => ({ value, label: t(label) }));
  if (offered !== "patterns") return [];
  return props.offers.patterns.map((value) => ({ value, label: patternSample(value, new Date(), props.change.settings.zone), title: value }));
}
// A setting as the field that offers values takes it (settings/OfferedField.vue)
const asParam = (setting, suggestions) => ({ name: setting.name, label: t(setting.label), suggestions });
</script>

<template>
  <div class="build-change" :data-change="change.id" :data-change-key="change.key">
    <div class="build-change-head">
      <h3>{{ t(made.label) }}</h3>
      <button type="button" class="btn icon ghost" data-change-up :disabled="place === 0"
              :aria-label="t('Move “{name}” up', { name: t(made.label) })" @click="emit('move', -1)">↑</button>
      <button type="button" class="btn icon ghost" data-change-down :disabled="last"
              :aria-label="t('Move “{name}” down', { name: t(made.label) })" @click="emit('move', 1)">↓</button>
      <button type="button" class="btn icon ghost" data-change-remove
              :aria-label="t('Remove “{name}”', { name: t(made.label) })" @click="emit('remove')">×</button>
    </div>
    <div v-if="settings.length" class="build-settings">
      <div v-for="setting in settings" :key="setting.name" class="build-setting"
           :class="{ 'build-short': setting.kind === 'whole' || setting.short }" :data-setting="setting.name">
        <label :for="idOf(setting)">{{ t(setting.label) }}</label>
        <select v-if="setting.kind === 'choice'" :id="idOf(setting)" :value="valueOf(setting)"
                @change="set(setting.name, $event.target.value)">
          <option v-for="[value, label] in setting.choices" :key="value" :value="value">{{ t(label) }}</option>
        </select>
        <!-- a phone's keys for numbers have no minus -->
        <input v-else-if="setting.kind === 'whole'" :id="idOf(setting)" type="text" :inputmode="setting.signed ? null : 'numeric'" autocomplete="off"
               v-bind="saidOf(setting)" :value="valueOf(setting)" @input="set(setting.name, $event.target.value)">
        <template v-else-if="setting.kind === 'operand'">
          <select v-if="setting.kinds.length > 1" :aria-label="t('{setting}: type', { setting: t(setting.label) })"
                  :value="valueOf(setting).kind" data-operand-kind
                  @change="set(setting.name, retyped(kept[setting.name] ??= {}, valueOf(setting), $event.target.value))">
            <option v-for="kind in setting.kinds" :key="kind" :value="kind">{{ t(OPERANDS[kind]) }}</option>
          </select>
          <OfferedField v-if="valueOf(setting).kind === 'field'" :id="idOf(setting)" v-bind="saidOf(setting)"
                        :param="asParam(setting, offers.fields)" autocomplete="off"
                        :value="operandText(valueOf(setting))" @change="(text) => set(setting.name, operandOf('field', text))" />
          <input v-else :id="idOf(setting)" type="text" autocomplete="off" v-bind="saidOf(setting)" :value="valueOf(setting).text"
                 @input="set(setting.name, operandOf(valueOf(setting).kind, $event.target.value))">
        </template>
        <OfferedField v-else-if="setting.offered === 'zones' || setting.offered === 'fields'" :id="idOf(setting)" v-bind="saidOf(setting)"
                      :param="asParam(setting, setting.offered === 'zones' ? offers.zones : offers.names)"
                      autocomplete="off" :value="valueOf(setting)" @change="(text) => set(setting.name, text)" />
        <input v-else :id="idOf(setting)" type="text" autocomplete="off" spellcheck="false" v-bind="saidOf(setting)"
               :value="valueOf(setting)" @input="set(setting.name, $event.target.value)">
        <div v-if="chips(setting).length" class="build-chips" role="group" :aria-label="t('Common values')">
          <button v-for="chip in chips(setting)" :key="chip.value" type="button" class="build-chip"
                  :aria-pressed="valueOf(setting) === chip.value ? 'true' : 'false'" :title="chip.title" :data-chip="chip.value"
                  @click="set(setting.name, chip.value)">{{ chip.label }}</button>
        </div>
        <p v-if="problems[setting.name]" :id="`${idOf(setting)}-problem`" :class="isWrong(setting) ? 'settings-problem' : 'hint'">{{
          t(problems[setting.name]) }}</p>
        <p v-if="setting.hint" :id="`${idOf(setting)}-hint`" class="hint">{{ t(setting.hint) }}</p>
      </div>
    </div>
  </div>
</template>
