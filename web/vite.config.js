import { defineConfig } from "vite";
import { createHash } from "node:crypto";
import { readFileSync, readdirSync } from "node:fs";

const hash = createHash("sha256");
for (const name of [
  "index.html",
  "package-lock.json",
  "vite.config.js",
  ...readdirSync("src")
    .sort()
    .map((name) => "src/" + name),
]) {
  hash.update(name).update(readFileSync(name, "utf8").replaceAll("\r\n", "\n"));
}
const build = hash.digest("hex").slice(0, 12);
export default defineConfig({
  define: { __DOCVIEWER_BUILD__: JSON.stringify(build) },
  plugins: [
    {
      name: "docviewer-build",
      generateBundle() {
        this.emitFile({ type: "asset", fileName: "build.txt", source: build });
      },
    },
  ],
  build: {
    modulePreload: false,
    rollupOptions: {
      output: {
        entryFileNames: "app.js",
        assetFileNames: "[name][extname]",
        inlineDynamicImports: true,
      },
    },
  },
});
