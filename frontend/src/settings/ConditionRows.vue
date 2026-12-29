<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The conditions of IF and Filter: typed here, or put together by clicking in a window over this one (plan 92), under each whether it is met
     for the first item and for how many of them (plan 93). They stand in groups (plan 94, groups.js), each in a frame once there are more: the
     conditions within one are joined as `combine` has it, the groups the other way round, and the word stands between them. -->
<script setup>
import { computed } from "vue";
import { t } from "../texts.js";
import ConditionView from "../build/ConditionView.vue";
import HowMany from "../build/HowMany.vue";
import Verdict from "../build/Verdict.vue";
import Icon from "../canvas/Icon.vue";
import { BUILD } from "../canvas/icons.js";
import ExprField from "./ExprField.vue";
import { setRow } from "./fields.js";
import { groupsOf, placed } from "./groups.js";
import { conditionIn, conditionsIn, isOlder } from "./preview.js";

const props = defineProps({
  param: { type: Object, required: true },
  rows: { type: Array, required: true },
  combine: { type: String, required: true }, // "all" or "any" of a group
  locked: { type: Boolean, default: false },
  built: { type: Boolean, default: false }, // whether they have the window
  said: { type: Object, default: null }, // {rows: [what ConditionView takes, …], together: {holds, groups, count}} (preview.js)
});
const emit = defineEmits(["change", "remove", "build"]);
const groups = computed(() => (props.rows.length ? groupsOf(props.rows) : [{ group: 1, rows: [] }]));
const several = computed(() => groups.value.length > 1);
const words = computed(() => (props.combine === "any"
  ? { within: t("or#between two conditions"), between: t("and#between two conditions") }
  : { within: t("and#between two conditions"), between: t("or#between two conditions") }));
const isOld = computed(() => isOlder(props.said?.together, conditionsIn(props.rows, props.combine))); // what is said of them together
const put = (index, key, event) => emit("change", setRow(props.rows, index, key, event.target.value));
// Another condition of the group, one past the last: of a new one. In the window; typed where there is none.
const build = (group) => emit("build", props.rows.length, group);
const add = (group) => emit("change", placed(props.rows, props.rows.length, { ...conditionIn(), group }));
const addGroup = () => (props.built ? build : add)(groups.value.at(-1).group + 1);
</script>

<template>
  <span class="field-label">{{ param.label }}<span v-if="param.required" aria-hidden="true"> *</span></span>
  <template v-for="({ group, rows: some }, at) in groups" :key="group">
    <p v-if="at" class="settings-joins">{{ words.between }}</p>
    <div :class="{ 'settings-group': several }" :role="several ? 'group' : null" :aria-label="several ? t('Group {number}', { number: at + 1 }) : null"
         :data-group="group">
      <p v-if="several" class="settings-group-head">{{ t("Group {number}", { number: at + 1 }) }}
        <Verdict v-if="said?.together?.groups[group] !== undefined" :holds="said.together.groups[group]" :class="{ 'is-waiting': isOld }" /></p>
      <template v-for="([index, row], place) in some" :key="index">
        <p v-if="place" class="settings-joins">{{ words.within }}</p>
        <div class="settings-row settings-condition">
          <ExprField :aria-label="`${t('Value')} ${index + 1}`" :value="row.left" :readonly="locked" :placeholder="t('Value')"
                     @change="put(index, 'left', $event)" />
          <select :aria-label="`${t('Comparison')} ${index + 1}`" :value="row.operator" :disabled="locked" @change="put(index, 'operator', $event)">
            <option v-for="choice in param.choices" :key="choice.value" :value="choice.value">{{ choice.label }}</option>
          </select>
          <ExprField :aria-label="`${t('Compare with')} ${index + 1}`" :value="row.right" :readonly="locked" :placeholder="t('Compare with')"
                     @change="put(index, 'right', $event)" />
          <button v-if="built" type="button" class="btn icon ghost" data-build-row :title="t('Build by clicking')" aria-haspopup="dialog"
                  :aria-label="t('Build the condition {number} by clicking', { number: index + 1 })" @click="emit('build', index, group)">
            <Icon :path="BUILD" /></button>
          <button v-if="!locked" type="button" class="btn icon ghost" data-remove-row :aria-label="t('Remove row {number}', { number: index + 1 })"
                  @click="emit('remove', index)">×</button>
        </div>
        <p v-if="said?.rows?.[index]" class="settings-preview settings-condition-preview" :data-row-preview="index"
           :class="{ 'is-waiting': isOlder(said.rows[index], conditionIn(row)) }">
          <template v-if="!row.left">{{ t("Nothing is compared yet: fill in the value.") }}</template>
          <ConditionView v-else :result="said.rows[index]" :operators="param.choices" /></p>
      </template>
      <div v-if="!locked" class="settings-buttons">
        <button v-if="built" type="button" class="btn small" data-build-new aria-haspopup="dialog" @click="build(group)">
          <Icon :path="BUILD" :size="16" /> {{ t("Build a condition") }}</button>
        <button type="button" class="btn small" data-add-row @click="add(group)">+ {{ t("Add a condition") }}</button>
        <button v-if="!several && some.length" type="button" class="btn small ghost" data-add-group @click="addGroup">+ {{ t("Add a group") }}</button>
      </div>
    </div>
  </template>
  <div v-if="several && !locked" class="settings-buttons">
    <button type="button" class="btn small" data-add-group @click="addGroup">+ {{ t("Add a group") }}</button>
  </div>
  <p v-if="said?.together" class="settings-preview" :class="{ 'is-waiting': isOld }" data-together>{{ t("Together#of conditions") }} <Verdict :holds="said.together.holds" /> <HowMany :count="said.together.count" /></p>
</template>
