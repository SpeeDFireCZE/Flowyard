// SPDX-License-Identifier: AGPL-3.0-or-later
// What a connection's toolbar may do (design of the editor, E7): FlowView provides it, StepEdge
// injects it. { readOnly: Ref<boolean>, switchEdge(id), remove(id), alone: Ref<boolean> (no step is chosen with it) }; the
// id is the connection's key.
export const EDGE_ACTIONS = Symbol("flowyard edge actions");
