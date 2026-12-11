<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- The Code step's JavaScript (plan 81; the owner, 11. 12.: "kde je chyba, aby to člověk nemusel hledat"): line
     numbers beside it, a wavy line under what is wrong (as ExprField's copy behind the field: the field's own text is
     clear above it), and under the field each finding with its line, a button that puts the caret there. The syntax
     is QuickJS's on the server, asked 500 ms after the last key; the names nothing declares and n8n's names are read
     here (codeMarks.js); the last run's failed line is marked too. The field is the one people and readers use. -->
<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useAttrs, watch } from "vue";
import { api } from "../api.js";
import { t } from "../texts.js";
import { nameMarks, offsetOf } from "./codeMarks.js";

defineOptions({ inheritAttrs: false });
const props = defineProps({
  value: { type: String, default: "" },
  rows: { type: Number, default: 12 },
  mode: { type: String, default: "all" },
  locked: { type: Boolean, default: false },
  problems: { type: Array, default: () => [] }, // the check's, with a line: [{line, column, message}]
  runError: { type: Object, default: null }, // the last run's error of this step: {line, message}
});
const emit = defineEmits(["change"]);
const attrs = useAttrs();
const marksId = computed(() => `${attrs.id || "code"}-marks`); // the findings describe the field (its readers hear them)
const text = ref(props.value);
const field = ref(null);
const mirror = ref(null);
const gutter = ref(null);
const live = ref(undefined); // the server's answer for `text` (undefined: not asked yet)
const WAIT = 500;
let timer = null;
let asked = 0;

watch(() => props.value, (value) => {
  if (value !== text.value) {
    text.value = value;
    ask();
  }
});

async function check() {
  const mine = ++asked;
  const said = await api.codeCheck(text.value, props.mode).catch(() => null);
  if (mine === asked) live.value = said;
}
function ask() {
  clearTimeout(timer);
  timer = setTimeout(check, WAIT);
}
watch(() => props.mode, ask);

const syntax = computed(() => {
  if (live.value !== undefined) return live.value;
  return props.problems.find((one) => one.line) || null;
});
const names = computed(() => (syntax.value ? [] : nameMarks(text.value, props.mode)));
const lineCount = computed(() => text.value.split("\n").length);

function wordEnd(at) {
  const rest = text.value.slice(at).match(/^[\w$]+/);
  return at + (rest ? rest[0].length : 1);
}
const marks = computed(() => {
  const found = [];
  if (syntax.value) {
    let start = offsetOf(text.value, syntax.value.line, syntax.value.column || 1);
    if (start >= text.value.length) start = Math.max(0, text.value.length - 1);
    found.push({ kind: "syntax", line: syntax.value.line, column: syntax.value.column || 1, start,
      end: wordEnd(start), message: syntax.value.message });
  }
  for (const one of names.value) {
    found.push({ ...one, message: one.kind === "n8n"
      ? t("Line {line}, column {column}: {name} is n8n's; here the code gets the data itself (items, or item and index).", one)
      : t("Line {line}, column {column}: {name} is not declared.", one) });
  }
  return found;
});
const runMark = computed(() => (props.runError?.line && props.runError.line <= lineCount.value ? props.runError : null));
const marked = computed(() => new Set([...marks.value.map((one) => one.line), ...(runMark.value ? [runMark.value.line] : [])]));
// the text in parts, the marked ones apart (marks never overlap: a name is one, the syntax's word another)
const parts = computed(() => {
  const ranges = [...marks.value].sort((a, b) => a.start - b.start);
  const shown = [];
  let at = 0;
  for (const one of ranges) {
    if (one.start < at) continue;
    if (one.start > at) shown.push({ text: text.value.slice(at, one.start) });
    shown.push({ text: text.value.slice(one.start, one.end), kind: one.kind });
    at = one.end;
  }
  shown.push({ text: text.value.slice(at) });
  return shown;
});

const COPIED = ["fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "paddingTop", "paddingRight",
  "paddingBottom", "paddingLeft", "borderTopWidth", "borderRightWidth", "borderBottomWidth", "borderLeftWidth",
  "tabSize"];
function follow() {
  if (!field.value) return;
  if (mirror.value) {
    mirror.value.scrollTop = field.value.scrollTop;
    mirror.value.scrollLeft = field.value.scrollLeft;
  }
  if (gutter.value) gutter.value.scrollTop = field.value.scrollTop;
}
function measure() {
  if (!field.value) return;
  const style = window.getComputedStyle(field.value);
  if (mirror.value) for (const name of COPIED) mirror.value.style[name] = style[name];
  if (gutter.value) {
    for (const name of ["fontFamily", "fontSize", "lineHeight", "paddingTop", "paddingBottom", "borderTopWidth"]) {
      gutter.value.style[name] = style[name];
    }
  }
  follow();
}
function typed(event) {
  text.value = event.target.value;
  ask();
  nextTick(follow);
}
// The caret at a finding, its word chosen, its line in view.
function jump(mark) {
  const element = field.value;
  if (!element) return;
  const start = mark.start ?? offsetOf(text.value, mark.line, mark.column || 1);
  element.focus();
  element.setSelectionRange(start, mark.end ?? start);
  const lineHeight = parseFloat(window.getComputedStyle(element).lineHeight) || 18;
  element.scrollTop = Math.max(0, (mark.line - 1) * lineHeight - element.clientHeight / 2);
  follow();
}

onMounted(() => {
  measure();
  if (text.value.trim()) ask();
});
onBeforeUnmount(() => clearTimeout(timer));
watch(marks, () => nextTick(follow));
</script>

<template>
  <div class="code-field" data-code-field>
    <div ref="gutter" class="code-gutter" aria-hidden="true">
      <span v-for="number in lineCount" :key="number" :class="{ 'code-gutter-marked': marked.has(number) }">{{
        number }}</span>
    </div>
    <div class="code-area">
      <div ref="mirror" class="code-mirror" aria-hidden="true" data-code-mirror>
        <span v-for="(part, index) in parts" :key="index"
              :class="part.kind ? `code-squiggle code-squiggle-${part.kind}` : null">{{ part.text }}</span>&#8203;
      </div>
      <textarea ref="field" v-bind="$attrs" :rows="rows" class="code" spellcheck="false" wrap="off" :value="text"
                :readonly="locked" :aria-describedby="marks.length || runMark ? marksId : null"
                :aria-invalid="marks.length ? 'true' : $attrs['aria-invalid']" @input="typed" @scroll="follow"
                @change="emit('change', $event.target.value)"></textarea>
    </div>
  </div>
  <ul v-if="marks.length || runMark" :id="marksId" class="code-marks" data-code-marks>
    <li v-for="mark in marks" :key="`${mark.kind}-${mark.start}`">
      <button type="button" class="code-mark" :class="`code-mark-${mark.kind}`" :data-code-mark="mark.kind"
              @click="jump(mark)">{{ mark.message }}</button>
    </li>
    <li v-if="runMark">
      <button type="button" class="code-mark code-mark-run" data-code-mark="run" @click="jump(runMark)">{{
        t("Line {line}: the last run failed here. {message}", runMark) }}</button>
    </li>
  </ul>
</template>
