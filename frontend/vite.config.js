// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor is built into flowyard/static/editor (not committed, design 0.1 M11); the page finds
// its files through Vite's manifest. Vue's runtime-only build: the templates are compiled here,
// so the browser needs no eval (Flowyard's CSP allows none).
import { fileURLToPath } from "node:url";
import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [vue()],
  base: "/static/editor/",
  build: {
    outDir: fileURLToPath(new URL("../flowyard/static/editor", import.meta.url)),
    emptyOutDir: true,
    manifest: true,
    // the editor, and the maker of custom steps (plan 60), sharing their parts
    rollupOptions: { input: { main: fileURLToPath(new URL("src/main.js", import.meta.url)),
      maker: fileURLToPath(new URL("src/maker/main.js", import.meta.url)) } },
  },
  test: { include: ["src/**/*.test.js"] },
});
