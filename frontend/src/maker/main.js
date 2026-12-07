// SPDX-License-Identifier: AGPL-3.0-or-later
// The maker of custom steps (plan 60): a second entry of the editor's bundle, mounted on #maker of the page of a draft
// (templates/custom-step-maker.html); its texts are the editor's.
import { createApp } from "vue";
import Maker from "./Maker.vue";
import "../editor.css";
import "./maker.css";
import { loadTexts } from "../texts.js";

const root = document.getElementById("maker");
if (root) {
  const data = root.dataset;
  loadTexts(data.texts).finally(() => {
    let kinds = [];
    try {
      kinds = JSON.parse(data.kinds || "[]");
    } catch {
      kinds = [];
    }
    createApp(Maker, { draft: Number(data.draft), back: data.back || "/custom-steps",
      mayInstall: data.mayInstall === "true", kinds, guide: data.guide || "/custom-steps/guide" }).mount(root);
  });
}
