// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's entry (design of the editor, E2): reads what the page put on #editor, loads the
// texts in the reader's language and mounts the app: the editor (or its preview); the editor reads
// its tab, Editor or Runs, from the address (run/address.js; plan 16, Task 4).
import { createApp } from "vue";
import App from "./App.vue";
import "./editor.css";
import { loadTexts } from "./texts.js";

const root = document.getElementById("editor");
// Framed in the Runs window of the workflow's page (plan 28c): Escape there closes that window, unless a window of
// the editor (a step's data) is open over the runs: that one closes first, by its own Escape.
if (root?.dataset.embed === "true" && window.parent !== window) {
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || document.querySelector(".settings-window, [role='dialog']")) return;
    const outer = window.parent.document.getElementById("runs-window");
    if (outer?.open) outer.close();
  }, true);
}
if (root) {
  const data = root.dataset;
  loadTexts(data.texts).finally(() => {
    createApp(App, {
      workflow: data.workflow, readOnly: data.readOnly === "true", name: data.name || "", project: data.project || "",
      projectHref: data.projectHref || "", back: data.back || "", preview: data.preview === "true",
      editorHref: data.editor || "", mayRun: data.mayRun === "true", origin: data.origin || window.location.origin,
      embed: data.embed === "true", // the tab Runs framed in the workflow's page (plan 28c)
    }).mount(root);
  });
}
