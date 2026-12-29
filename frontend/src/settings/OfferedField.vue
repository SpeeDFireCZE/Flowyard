<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- A field that offers values (plan 64; the owner, 8. 12.): a list under it opens on focus, on typing (narrowed) and
     by the arrow down; Up and Down move, Enter writes the option moved to (never one not moved to), a click writes
     it; anything else may still be typed, an expression too. Escape with the list open closes the list, not the
     step's window. A text field keeps ExprField (its {{ }} in colour); a number field is a plain field. -->
<script setup>
import { computed, nextTick, ref, watch } from "vue";
import { t } from "../texts.js";
import ExprField from "./ExprField.vue";
import { offeredItems, shownValue, typedValue } from "./offered.js";
import { addName } from "./inputFields.js";
import { FIELD_TYPE, FILE_TYPE } from "../run/schema.js";

defineOptions({ inheritAttrs: false });
const props = defineProps({
  param: { type: Object, required: true },
  value: { type: [String, Number], default: "" },
  locked: { type: Boolean, default: false },
  numeric: { type: Boolean, default: false },
  id: { type: String, required: true },
  several: { type: Boolean, default: false },  // names separated by commas: a pick is added (plan 65)
});
const emit = defineEmits(["change"]);
const root = ref(null);
const open = ref(false);
const narrowed = ref(false);
const typed = ref("");
const active = ref(-1);
const listId = computed(() => `${props.id}-offered`);
// The options listed: all of them when the list opens, those holding what is typed while typing. Several names: those
// there are never offered again (a comma closes the last of them when nothing is typed to narrow by).
const found = computed(() => {
  const query = props.several && !narrowed.value ? `${typed.value},` : typed.value;
  return offeredItems(props.param, query, narrowed.value || props.several, props.several);
});
// The list is shown only with something in it: nothing announced as open, Escape left to the window (review of
// plans 64-67: an empty list held the first Escape)
const shownList = computed(() => open.value && found.value.items.length > 0);
// The field's side of the list, the same on a number's field and a text's
const combobox = computed(() => ({
  role: "combobox",
  "aria-autocomplete": "list",
  "aria-expanded": shownList.value ? "true" : "false",
  "aria-controls": listId.value,
  "aria-activedescendant": shownList.value && active.value >= 0 ? `${listId.value}-${active.value}` : null,
}));
const list = ref(null);
watch(shownList, (open) => open && list.value?.scrollIntoView({ block: "nearest" }), { flush: "post" }); // with its field above it: editor.css
const shown = computed(() => shownValue(props.param, props.value));
// A number's field keeps what is typed until it is left (as ExprField does): a redraw (the list opening) never puts
// the stored value back over it
const text = ref(shown.value);
watch(shown, (value) => { text.value = value; });

function field() {
  return root.value?.querySelector("input");
}
function show(narrow) {
  if (props.locked) return;
  narrowed.value = narrow;
  open.value = true;
  if (!narrow) {
    typed.value = String(field()?.value ?? "");  // several names: those there are not offered again
    active.value = found.value.items.findIndex((one) => String(one.value) === String(props.value));
  }
}
function close() {
  open.value = false;
  active.value = -1;
  narrowed.value = false;
}
async function pick(one) {
  // several names: added to those there (what was typed to narrow them dropped)
  const base = narrowed.value ? typed.value.split(",").slice(0, -1).join(",")
    : String(field()?.value ?? props.value ?? "");
  const value = props.several ? addName(base, String(one.value)) : String(one.value);
  await write(value, props.several ? value : shownValue(props.param, one.value));
}
// A field of the input dropped from the Input panel (plan 65): its plain name, not an expression; a drop of anything
// else (a field of an earlier step, through a list) goes into the field as before.
function onDrop(event) {
  const path = event.dataTransfer?.getData(props.param.from_input === "file" ? FILE_TYPE : FIELD_TYPE);
  if (props.locked || !path || !props.param.from_input) return;
  event.preventDefault();
  const value = props.several ? addName(String(field()?.value ?? ""), path) : path;
  write(value, value);
}
let picking = false;  // while write() tells ExprField the text: the list stays closed
async function write(value, fieldText) {
  close();
  emit("change", value);
  await nextTick();
  const input = field();
  if (input && input.value !== fieldText) {  // the value may be the stored one already: the field shows it anyway
    input.value = fieldText;
    picking = true;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    picking = false;
  }
  input?.focus();
}
function onInput(event) {
  if (picking) return;
  text.value = event.target.value;
  typed.value = event.target.value;
  show(true);
  active.value = -1;  // typing moves to no option: Enter keeps what was typed (review focus 1)
}
function onKey(event) {
  if (props.locked) return;
  const count = found.value.items.length;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    if (!shownList.value) {  // closed, or nothing matched what was typed: the whole list
      show(false);
      return;
    }
    const step = event.key === "ArrowDown" ? 1 : -1;
    if (active.value >= 0) active.value = (active.value + step + count) % count;
    else active.value = step > 0 ? 0 : count - 1;  // none moved to yet: the first, or the last going up
    document.getElementById(`${listId.value}-${active.value}`)?.scrollIntoView({ block: "nearest" });
  } else if (event.key === "Enter" && open.value && active.value >= 0 && active.value < count) {
    event.preventDefault();
    pick(found.value.items[active.value]);
  } else if (event.key === "Escape" && shownList.value) {
    event.preventDefault();
    event.stopPropagation();  // the list closes, the window stays (review focus 2)
    close();
  } else if (event.key === "Tab") {
    close();
  }
}
function onChange(event) {
  emit("change", props.numeric ? event.target.value : typedValue(props.param, event.target.value));
}
function onFocusOut(event) {
  if (!root.value?.contains(event.relatedTarget)) close();
}
</script>

<template>
  <div ref="root" class="offered" :data-offered="param.name" @focusout="onFocusOut" @drop="onDrop">
    <input v-if="numeric" :id="id" v-bind="{ ...$attrs, ...combobox }" type="text" inputmode="numeric" :value="text"
           :readonly="locked" @focus="show(false)" @input="onInput" @keydown="onKey" @change="onChange">
    <ExprField v-else :id="id" v-bind="{ ...$attrs, ...combobox }" :value="shown" :readonly="locked"
               @focus="show(false)" @input="onInput" @keydown="onKey" @change="onChange" />
    <ul v-show="shownList" ref="list" :id="listId" class="offered-list" role="listbox" :aria-label="param.label">
      <li v-for="(one, index) in found.items" :id="`${listId}-${index}`" :key="String(one.value)" role="option"
          class="offered-option" :class="{ 'offered-active': index === active }"
          :aria-selected="index === active ? 'true' : 'false'" :data-offered-value="String(one.value)"
          @mousedown.prevent @click="pick(one)">{{ one.label }}<template v-if="one.hint"> <span class="offered-hint">{{ one.hint }}</span></template></li>
      <li v-if="found.more" class="offered-more" role="presentation">{{
        t("And {count} more: type to narrow them.", { count: found.more }) }}</li>
    </ul>
  </div>
</template>
