// SPDX-License-Identifier: AGPL-3.0-or-later
// What the server says of the values in the window (the preview of plan 91), for one item of the input.
import { computed, onBeforeUnmount, ref, shallowRef, watch } from "vue";
import { oneAtATime } from "../oneAtATime.js";
import { whyRefused } from "../saving.js";
import { countOf } from "../settings/preview.js";
import { fitting, latest, saidFor, standing } from "./results.js";

// What the answer says of the condition, with how many of the items meet it in words; nothing without data
const comparedIn = ({ conditions: [one], counted }) => one && { ...one, count: countOf(counted, one.met, one.failed) };

// `ask({values, conditions, item})`: {status, body}. `wanted()`: {line, stages, values, text, condition, items}: the key of the line that is
// open and its stages; [key, text] of every value by itself; the text of the whole; the condition {left, operator, right} there is, or null;
// and the items of the input as they are now (a new run gives others). A text is null while something is missing in it.
export function useAnswers(ask, wanted) {
  const item = ref(0);
  // `said`: what was said of each text, and of the condition. The stages of the `line`, the values by their keys, the whole and the condition
  // as they were `compared`: the last there was in each place, for while a newer one is asked for.
  const answer = shallowRef({ ran: null, items: 0, trouble: "", item: 0, said: new Map(), line: null, stages: [], values: new Map(), whole: null,
    compared: null });
  const asked = computed(() => ({ ...wanted(), item: item.value }));

  async function look({ isStale, isLast }) {
    const now = asked.value;
    const each = now.values.map(([, text]) => text);
    const texts = fitting([...new Set([...now.stages, ...each, now.text])].filter((one) => one !== null), now.condition);
    if (!texts.length) return true;
    const { status, body } = await ask({ values: texts, ...(now.condition && { conditions: [now.condition] }), item: now.item });
    const came = status === 200;
    if (!came && (isStale() || !isLast)) return false;
    const said = new Map(came ? texts.map((text, at) => [text, body.results[at]]) : []);
    if (came && now.condition) said.set(now.condition, comparedIn(body));
    const { values: before } = answer.value;
    answer.value = { ...answer.value, ...(came && { ran: body.ran, items: body.items }), trouble: came ? "" : whyRefused(status, body),
      item: now.item, said, line: now.line, stages: now.stages.map((text) => said.get(text)),
      values: new Map(now.values.map(([key, text]) => [key, text === null ? null : said.get(text) ?? before.get(key)])),
      whole: now.text === null ? answer.value.whole : said.get(now.text), compared: said.get(now.condition) ?? answer.value.compared };
    if (body.items && item.value >= body.items) item.value = body.items - 1; // a newer run gave fewer
    return came;
  }
  const calls = oneAtATime(look);
  watch(asked, () => calls.ask(answer.value.ran === null ? 0 : 250), { immediate: true });
  onBeforeUnmount(calls.stop);

  // What is known of a thing asked for: what was said of it, or the last there was in its place
  const known = (one, last) => latest(saidFor(one, item.value, answer.value), last);
  const stages = computed(() => standing(asked.value.stages, asked.value.line, item.value, answer.value));
  const values = computed(() => asked.value.values.map(([key, text]) => ( // of one that is not finished nothing is known
    text === null ? { result: null, waiting: false } : known(text, answer.value.values.get(key)))));
  const whole = computed(() => known(asked.value.text, answer.value.whole));
  const compared = computed(() => known(asked.value.condition, answer.value.compared));
  return { item, answer, stages, values, whole, compared };
}
