// SPDX-License-Identifier: AGPL-3.0-or-later
// The preview's answers in the window of a value (useAnswers.js): what is shown of them while a newer one is asked for, and how much is asked
// for at once.
import { MOST, lettersOf } from "../settings/preview.js";

// What the answer says of a text, or of a condition, for the item; null when it is of another item, or was not asked about it.
export const saidFor = (one, item, answer) => (answer.item === item && answer.said.get(one)) || null;

// What was said; while that is not here yet, the last there was in its place, unless that was a mistake: of another text nobody knows it.
export function latest(said, last) {
  return said ? { result: said, waiting: false } : { result: last && !last.error ? last : null, waiting: true };
}

// What stands on a line of the window (plan 91): that of each stage of the value (its text by then), the last ones being of the same line.
// Behind the first mistake (`failedAt`, -1 for none) nothing stands.
export function standing(stages, line, item, answer) {
  const last = answer.line === line ? answer.stages : [];
  const shown = stages.map((text, at) => latest(saidFor(text, item, answer), last[at]));
  const failedAt = shown.findIndex(({ result }) => result?.error);
  return { shown: failedAt < 0 ? shown : shown.slice(0, failedAt + 1), failedAt };
}

// The texts asked about: the last ones, as many as one call takes beside the condition there may be; what the earlier ones give is not
// known then.
export function fitting(texts, condition = null) {
  const most = MOST.letters - (condition ? lettersOf([condition.left, condition.right]) : 0);
  let from = texts.length - 1;
  while (from > 0 && lettersOf(texts.slice(from - 1)) <= most) from -= 1;
  return texts.slice(from);
}
