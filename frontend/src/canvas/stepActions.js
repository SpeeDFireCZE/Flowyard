// SPDX-License-Identifier: AGPL-3.0-or-later
// What the bar over a clicked step may do (plan 19, Task 2): FlowView provides it, StepNode injects it.
// { bar: Ref<boolean>, hovered: Ref<id>, readOnly: Ref<boolean>, mayRunTo: Ref<boolean>, runTo(id), edit(id), unmark(id),
//   switchOff(id), remove(id) }.
// The owner, 4. 12.: the bar shows on a pointer over the step too, with Turn off.
export const STEP_ACTIONS = Symbol("flowyard step actions");
