// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor is built into flowyard/static/editor (not committed, design 0.1 M11); the page finds
// its files through Vite's manifest. Vue's runtime-only build: the templates are compiled here,
// so the browser needs no eval (Flowyard's CSP allows none).
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

const { version } = JSON.parse(readFileSync(new URL("package.json", import.meta.url), "utf-8"));

// Which version of Flowyard the editor was built from (web/editor.py): one left by an update may be older than its server.
const saysItsVersion = { name: "says-its-version", generateBundle() {
  this.emitFile({ type: "asset", fileName: ".vite/version.txt", source: version });
} };

export default defineConfig({
  plugins: [vue(), saysItsVersion],
  base: "/static/editor/",
  build: {
    outDir: fileURLToPath(new URL("../flowyard/static/editor", import.meta.url)),
    emptyOutDir: true,
    manifest: true,
    target: ["safari15.4", "chrome100", "firefox100"],  // what src/browsers.test.js asks for: an iPad of iOS 15 opens it
    license: true,  // .vite/license.md: the notices of the packages built in, which their licences want with every copy
    // the editor, and the maker of custom steps (plan 60), sharing their parts
    rollupOptions: { input: { main: fileURLToPath(new URL("src/main.js", import.meta.url)),
      maker: fileURLToPath(new URL("src/maker/main.js", import.meta.url)) } },
  },
  test: { include: ["src/**/*.test.js"] },
});
