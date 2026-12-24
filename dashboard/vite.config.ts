import { defineConfig, type Plugin } from "vite-plus";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const MAP_CHUNK = "vendor-map";

// minified kB, about 5% above the build of 2026-12-24
const BUNDLE_BUDGETS = {
  initial: 510,
  map: 1045,
  otherPages: 745,
};

function bundleBudgets(): Plugin {
  return {
    name: "bundle-budgets",
    apply: "build",
    generateBundle(_options, bundle) {
      const chunks = Object.values(bundle).filter((output) => output.type === "chunk");

      // the entry and its static imports load on every route
      const initial = new Set(chunks.filter((chunk) => chunk.isEntry).map((c) => c.fileName));
      for (const fileName of initial) {
        const output = bundle[fileName];
        if (output?.type === "chunk") output.imports.forEach((name) => initial.add(name));
      }

      const sizes = { initial: 0, map: 0, otherPages: 0 };
      for (const { name, fileName, code } of chunks) {
        const kind = initial.has(fileName) ? "initial" : name === MAP_CHUNK ? "map" : "otherPages";
        sizes[kind] += Buffer.byteLength(code) / 1000;
      }

      const kinds = ["initial", "map", "otherPages"] as const;
      const report = kinds.map(
        (kind) => `${kind} ${sizes[kind].toFixed(1)} of ${BUNDLE_BUDGETS[kind]} kB`,
      );
      if (kinds.some((kind) => sizes[kind] > BUNDLE_BUDGETS[kind])) {
        this.error(`JavaScript bundle is over budget: ${report.join(", ")}`);
      }
      this.info(`JavaScript bundle: ${report.join(", ")}`);
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), bundleBudgets()],
  lint: {
    rules: {
      // vite-plus wraps vite and vitest, so a direct import bypasses the pinned toolchain
      "no-restricted-imports": [
        "error",
        {
          paths: [
            { name: "vite", message: "Import from vite-plus instead." },
            { name: "vitest", message: "Import from vite-plus/test instead." },
          ],
          patterns: [{ group: ["vitest/*"], message: "Import from vite-plus/test instead." }],
        },
      ],
    },
  },
  build: {
    // bundleBudgets sets the limits, and one global limit has to fit the map chunk
    chunkSizeWarningLimit: Infinity,
    rollupOptions: {
      output: {
        manualChunks(id: string) {
          if (id.includes("node_modules/maplibre-gl")) {
            return MAP_CHUNK;
          }
        },
      },
    },
  },
  server: {
    proxy: {
      "/graphql": "http://localhost:8001",
      "/live/rail": "http://localhost:8001",
      "/api/chat": {
        target: "http://localhost:8001",
        rewrite: (path) => path.replace(/^\/api\/chat/, "/chat"),
      },
      "/auth": "http://localhost:8001",
      "/billing": "http://localhost:8001",
    },
  },
});
