<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- How a condition compares its value, and with what (plan 92): the last stop of the line. The other side is a text or a number, or another
     field; one typed by hand that is more stays an expression. What was written for each of these stays while one goes through them. -->
<script setup>
import { computed } from "vue";
import { t } from "../texts.js";
import ExprField from "../settings/ExprField.vue";
import OfferedField from "../settings/OfferedField.vue";
import { isUnary, rightProblem } from "./comparison.js";
import { operandOf, operandText, retyped } from "./sources.js";

const props = defineProps({
  operator: { type: String, required: true },
  right: { type: Object, required: true }, // comparison.js
  operators: { type: Array, required: true }, // [{value, label}]
  fields: { type: Array, required: true }, // to choose another field from
  tried: { type: Boolean, default: false },
});
const emit = defineEmits(["operator", "right"]);
const KINDS = { text: "a text or a number", field: "another field", expression: "an expression" };
const kinds = ["text", "field", ...(props.right.kind === "expression" ? ["expression"] : [])];
const kept = {};
const put = (text) => emit("right", operandOf(props.right.kind, text));
const problem = computed(() => rightProblem(props.operator, props.right));
const isSaid = computed(() => Boolean(problem.value) && (props.tried || operandText(props.right) !== ""));
const attrs = computed(() => ({ id: "build-right", autocomplete: "off", "aria-label": t("Compare with"),
  "aria-invalid": isSaid.value ? "true" : null, "aria-describedby": problem.value ? "build-right-problem" : null }));
</script>

<template>
  <div class="build-stop build-compared">
    <div class="build-change" data-comparison>
      <div class="build-change-head"><h3>{{ t("Comparison") }}</h3></div>
      <div class="build-settings">
        <div class="build-setting">
          <select id="build-operator" :aria-label="t('Comparison')" :value="operator" @change="emit('operator', $event.target.value)">
            <option v-for="one in operators" :key="one.value" :value="one.value">{{ one.label }}</option>
          </select>
        </div>
        <div v-if="!isUnary(operator)" class="build-setting">
          <select :aria-label="t('{setting}: type', { setting: t('Compare with') })" :value="right.kind" data-right-kind
                  @change="emit('right', retyped(kept, right, $event.target.value))">
            <option v-for="kind in kinds" :key="kind" :value="kind">{{ t(KINDS[kind]) }}</option>
          </select>
          <OfferedField v-if="right.kind === 'field'" v-bind="attrs" :value="operandText(right)"
                        :param="{ name: 'right', label: t('Compare with'), suggestions: fields }" @change="put" />
          <ExprField v-else-if="right.kind === 'expression'" v-bind="attrs" :value="right.text" @input="put($event.target.value)" />
          <input v-else v-bind="attrs" type="text" :value="right.text" @input="put($event.target.value)">
          <p v-if="problem" id="build-right-problem" :class="isSaid ? 'settings-problem' : 'hint'">{{ t(problem) }}</p>
        </div>
      </div>
    </div>
  </div>
</template>
