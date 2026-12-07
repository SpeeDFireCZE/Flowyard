// SPDX-License-Identifier: AGPL-3.0-or-later
// Listening for a test call again after an edit (plan 18, M10): the same step, up to the same step, and without it
// when it was so (review of plan 26, I1: Run the steps before must never run the step itself).
export function listenedWith(listening) {
  return [listening.node, listening.stopAt ?? null, Boolean(listening.stopBefore)];
}
