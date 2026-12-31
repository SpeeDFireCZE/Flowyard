<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A value put together by clicking (plan 91; the owner, 28. 12.: name, what from, what to do with it, in a window that shows the result):
     over the step's window, a line that leads from what the value is made from through its changes to the result (ValueLine.vue), with the
     value as it is by then after each (the server's preview works them out). A text may be joined from several (plan 92): a strip has its
     texts and values, one of them open on the line. A condition has its comparison under the line and says whether it is met. What the
     window writes is an expression (operations.js), and it reads one back; one it cannot read stays as it is until somebody starts anew.
     Escape, × and Cancel leave everything as it was. -->
<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from "vue";
import { t } from "../texts.js";
import { vScrolled } from "../scrolled.js";
import { touchFirst } from "../touch.js";
import Comparison from "./Comparison.vue";
import ConditionView from "./ConditionView.vue";
import PartsStrip from "./PartsStrip.vue";
import ValueLine from "./ValueLine.vue";
import ValueView from "./ValueView.vue";
import { conditionOf, labelOf, readRight, rightProblem, writeRight } from "./comparison.js";
import { isReady, keyed, lineOf, sourceOf, stagesOf, textOf, wholeOf } from "./lines.js";
import { operation, writeParts } from "./operations.js";
import { NEW, joined, moved, startOf, without } from "./parts.js";
import { defaultName } from "./sources.js";
import { useAnswers } from "./useAnswers.js";
import { useOffers } from "./useOffers.js";
import "./build.css";

const props = defineProps({
  name: { type: String, default: null }, // null: it has none (a condition, Switch's value)
  value: { type: String, default: "" },
  condition: { type: Object, default: null }, // {operator, right} of a condition, whose left side the value is
  operators: { type: Array, default: () => [] }, // [{value, label}] to compare by
  group: { type: Number, default: 1 }, // the condition stands in (plan 94)
  groups: { type: Number, default: 0 }, // how many the step has; 0: the only condition chooses none
  items: { type: Array, default: () => [] }, // of the step's input, as its window shows them
  steps: { type: Array, default: () => [] }, // the steps before it that gave data: [{id, name}]
  itemsOf: { type: Function, required: true }, // (id of such a step) => its {items, reader} (reader: run/schema.js), or null
  variables: { type: Function, required: true }, // () => the names of the project's variables
  ask: { type: Function, required: true }, // ({values, conditions, item}) => {status, body}: the preview (plans 91 and 92)
});
const emit = defineEmits(["use", "close"]);
const box = ref(null);
const name = ref(props.name ?? "");
const start = startOf(props.value);
const unread = ref(!start); // the text is more than the window can show, and nobody started anew
const tried = ref(false);

// The focus on it, once the window is drawn again.
async function focusOn(...selectors) {
  await nextTick();
  selectors.map((one) => box.value?.querySelector(one)).find((one) => one && !one.disabled)?.focus();
}
function startAnew() {
  unread.value = false;
  focusOn("#build-field");
}

// --- the value, and the values it is joined from ---------------------------------------------------------------------------------------

const begun = start ?? startOf(""); // a new one, while the text cannot be read: nothing is asked of it until a source is chosen
const parts = shallowRef({ texts: begun.texts, values: begun.values.map(lineOf) }); // parts.js; its values are lines (lines.js)
const open = ref(0); // the place of the one on the line
const line = computed(() => parts.value.values[open.value]);
const several = computed(() => parts.value.values.length > 1);
function change(next) {
  parts.value = { ...parts.value, values: parts.value.values.map((one) => (one.key === next.key ? next : one)) };
}
function write(at, text) {
  parts.value = { ...parts.value, texts: parts.value.texts.map((one, place) => (place === at ? text : one)) };
}
function join() {
  parts.value = joined(parts.value, lineOf(NEW));
  open.value = parts.value.values.length - 1;
  focusOn("#build-field");
}
function takeAway() {
  const { texts, values } = without(parts.value, open.value);
  parts.value = { texts, values: values.map(keyed) };
  open.value = Math.max(0, open.value - 1);
  focusOn(`[data-part="${open.value}"]`, "[data-join]");
}
function shift(by) {
  parts.value = moved(parts.value, open.value, by);
  open.value += by;
  focusOn(`[data-part-move="${by}"]`, `[data-part-move="${-by}"]`);
}
// what they may be made from; `loaded`: what is known of the data of the steps
const { stepNames, loaded, offered, beside } = useOffers(props, parts, line);

// --- what is written, and what it gives ---------------------------------------------------------------------------------------------------

const stages = computed(() => stagesOf(line.value, loaded.value));
const text = computed(() => wholeOf(parts.value, loaded.value));
// Opened and used without a change, it is what it was, to the letter; and it is that which is asked about: what the window would write for
// the same may give something else (`+` between a number and a text fails, where `~` joins them).
const asOpened = props.value !== "" && start ? writeParts(start) : null;
const made = computed(() => (text.value !== null && text.value === asOpened ? props.value : text.value));

// How a condition compares it, and with what (comparison.js), and the group it goes to
const operator = ref(props.condition?.operator ?? "");
const group = ref(props.group);
const right = shallowRef(readRight(props.condition?.right));
const rightAsOpened = writeRight(readRight(props.condition?.right));
const row = computed(() => {
  if (!props.condition || made.value === null || rightProblem(operator.value, right.value)) return null;
  const written = writeRight(right.value);
  return conditionOf(made.value, operator.value, written === rightAsOpened ? props.condition.right : written);
});

const { item, answer, stages: onLine, values: results, whole, compared } = useAnswers(props.ask, () => ({
  line: line.value.key, stages: stages.value, values: parts.value.values.map((one) => [one.key, textOf(one, loaded.value)]),
  text: made.value, condition: row.value, items: props.items,
}));
// Why there is no result when the mistake stands further up.
const stopped = computed(() => {
  if (!whole.value.result?.error) return "";
  if (several.value) {
    const at = results.value.findIndex(({ result }) => result?.error);
    return at < 0 ? "" : t("It fails at value {number}.", { number: at + 1 });
  }
  const { failedAt } = onLine.value;
  if (failedAt < 0 || failedAt === line.value.changes.length) return "";
  if (failedAt === 0) return t("The source cannot be read.");
  return t("It fails at “{change}”.", { change: t(operation(line.value.changes[failedAt - 1].id).label) });
});
const unfinished = computed(() => parts.value.values.findIndex((one) => !isReady(one)));
// Until the first answer is here, as the input shown in the step's window has it: nothing moves when it comes.
const hasData = computed(() => answer.value.ran ?? props.items.length > 0);
const count = computed(() => (answer.value.ran === null ? props.items.length : answer.value.items));
// The item before, or the next one: at an end its button takes no focus, and the focus would leave the window.
function turn(by) {
  item.value += by;
  if (item.value === 0 || item.value >= count.value - 1) focusOn(`[data-build-item] button:${by > 0 ? "first" : "last"}-child`);
}

// --- using it ---------------------------------------------------------------------------------------------------------------------------

const nameFor = computed(() => (several.value ? "" : defaultName(sourceOf(line.value, loaded.value)))); // when none is written
const nameGiven = computed(() => name.value.trim() || nameFor.value);
const isNamed = props.name !== null;
const nameProblem = computed(() => (isNamed && tried.value && !nameGiven.value ? "Enter the name of the field." : ""));
// What goes into the row: {name, value}, {value} or {left, operator, right, group}; null while something is missing
function given() {
  if (made.value === null || nameProblem.value) return null;
  if (!props.condition) return { value: made.value, ...(isNamed && { name: nameGiven.value }) };
  return row.value && { ...row.value, group: group.value };
}
function use() {
  tried.value = true;
  const found = given();
  if (found) {
    emit("use", found);
    return;
  }
  if (!nameProblem.value && unfinished.value >= 0) open.value = unfinished.value;
  focusOn("[aria-invalid='true']");
}
function useByEnter(event) {
  if (event.isComposing) return;
  event.preventDefault(); // the same key would press the button that gets the focus back
  use();
}
// Its keys are its own: the step's window behind it closes by Escape too.
function onKey(event) {
  event.stopPropagation();
  if (event.key !== "Escape") return;
  event.preventDefault();
  emit("close");
}
onMounted(() => {
  box.value?.showModal();
  box.value?.focus();
  if (!touchFirst()) focusOn("[data-start-anew]", "#build-name", props.value ? "#build-from" : "#build-field");
});
onBeforeUnmount(() => {
  if (box.value?.open) box.value.close();
});
</script>

<template>
  <Teleport to="body">
    <dialog ref="box" class="dialog dialog-wide build-window" tabindex="-1" closedby="closerequest" aria-labelledby="build-title"
            data-build-window @keydown="onKey" @cancel.prevent="emit('close')">
      <div class="dialog-head">
        <h2 class="dialog-title" id="build-title">{{ condition ? t("Build a condition") : t("Build a value") }}</h2>
        <button type="button" class="btn icon ghost dialog-close" :aria-label="t('Close')" @click="emit('close')">×</button>
      </div>
      <section v-if="unread" class="build-unread" aria-labelledby="build-title" data-build-unread>
        <p>{{
          t("This expression is too complex to show here. It stays as it is: keep editing it by hand, or start over by clicking.") }}</p>
        <code v-scrolled class="build-text">{{ value }}</code>
        <div class="dialog-foot">
          <button type="button" class="btn" @click="emit('close')">{{ t("Cancel") }}</button>
          <button type="button" class="btn" data-start-anew @click="startAnew">{{ t("Start over") }}</button>
        </div>
      </section>
      <form v-else class="build-form" novalidate @submit.prevent><!-- Enter sends it from the name alone: elsewhere it picks from a list -->
        <div class="build-body">
          <div class="build-top">
            <div v-if="isNamed" class="field">
              <label for="build-name">{{ t("Name#of a field") }}</label>
              <input id="build-name" v-model="name" type="text" autocomplete="off" :placeholder="nameFor"
                     @keydown.enter="useByEnter"
                     :aria-invalid="nameProblem ? 'true' : null" :aria-describedby="nameProblem ? 'build-name-problem' : null">
              <p v-if="nameProblem" id="build-name-problem" class="settings-problem">{{ t(nameProblem) }}</p>
            </div>
            <div v-if="groups" class="field build-group">
              <label for="build-group">{{ t("Group#of conditions") }}</label>
              <select id="build-group" v-model="group">
                <option v-for="one in groups" :key="one" :value="one">{{ t("Group {number}", { number: one }) }}</option>
                <option :value="groups + 1">{{ t("A new group") }}</option>
              </select>
            </div>
            <div v-if="count > 1" class="build-item" role="group" :aria-label="t('Item shown')" data-build-item>
              <button type="button" class="btn icon ghost" :disabled="item === 0" :aria-label="t('Previous item')"
                      @click="turn(-1)">‹</button>
              <span role="status">{{ t("Item {number} of {count}", { number: item + 1, count }) }}</span>
              <button type="button" class="btn icon ghost" :disabled="item >= count - 1" :aria-label="t('Next item')"
                      @click="turn(1)">›</button>
            </div>
          </div>
          <PartsStrip v-if="several" :texts="parts.texts" :values="parts.values" :results="hasData ? results : []" :open="open" :tried="tried"
                      @open="(at) => { open = at; }" @text="write" @join="join" @move="shift" @remove="takeAway" />
          <ValueLine :key="line.key" :line="line" :steps="stepNames" :offered="offered" :fields="beside" :stages="hasData ? onLine.shown : []"
                     :tried="tried" :alone="!several" :to-the-end="several || condition !== null" @change="change" @join="join" />
          <Comparison v-if="condition" :operator="operator" :right="right" :operators="operators" :fields="beside" :tried="tried"
                      @operator="(one) => { operator = one; }" @right="(one) => { right = one; }" />
        </div>
        <section class="build-result" aria-labelledby="build-result-title" data-build-result>
          <div class="build-said">
            <h3 id="build-result-title">{{ t("Result") }}</h3>
            <p v-if="answer.trouble" class="settings-problem">{{ answer.trouble }}</p>
            <p v-else-if="!several && !stages.length" class="hint">{{ t("Choose a source to see the result.") }}</p>
            <p v-else-if="several && unfinished >= 0" class="hint">{{ t("Finish value {number} to see the result.", { number: unfinished + 1 }) }}</p>
            <p v-else-if="text === null || (condition && !row)" class="hint">{{ t("Fill in what is missing to see the result.") }}</p>
            <p v-else-if="answer.ran === false" class="hint" data-build-no-data>{{
              t("No data here yet. Run the previous steps to see the result; you can use the value anyway.") }}</p>
            <p v-else-if="stopped" class="build-error">{{ stopped }}</p>
            <div v-else v-scrolled class="build-gives" role="group" aria-labelledby="build-result-title" aria-live="polite">
              <ConditionView v-if="condition" v-bind="compared" :operators="operators" />
              <ValueView v-else v-bind="whole" /></div>
            <code v-if="made" v-scrolled class="build-text" data-build-text>{{ made }}<template v-if="row"><span class="build-words">{{
              ` ${labelOf(operator, operators)} ` }}</span>{{ row.right }}</template></code>
          </div>
          <div class="dialog-foot">
            <button type="button" class="btn" @click="emit('close')">{{ t("Cancel") }}</button>
            <button type="button" class="btn primary" data-build-use @click="use">{{ condition ? t("Use this condition") : t("Use this value") }}</button>
          </div>
        </section>
      </form>
    </dialog>
  </Teleport>
</template>
