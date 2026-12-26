// SPDX-License-Identifier: AGPL-3.0-or-later
// The canvas: the only part of the editor that uses @xyflow/vue (design 0.1, U6). The rest of the
// editor works with this component and its events, so another library or a canvas of our own
// would change this folder only.
export { default as Canvas } from "./FlowView.vue";
