import { gzipSync } from "node:zlib";
import { defineConfig, type Plugin } from "vite-plus";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const MAP_CHUNK = "vendor-map";

const MINIFIED_KB_BUDGETS = {
  initial: 510,
  map: 1045,
  otherPages: 745,
};

// goal 5 in docs/goals.md
const HOMEPAGE_GZIP_KB_BUDGET = 200;

function bundleBudgets(): Plugin {
  return {
    name: "bundle-budgets",
    apply: "build",
    generateBundle(_options, bundle) {
      const chunks = Object.values(bundle).filter((output) => output.type === "chunk");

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
        (kind) => `${kind} ${sizes[kind].toFixed(1)} of ${MINIFIED_KB_BUDGETS[kind]} kB`,
      );
      if (kinds.some((kind) => sizes[kind] > MINIFIED_KB_BUDGETS[kind])) {
        this.error(`JavaScript bundle is over budget: ${report.join(", ")}`);
      }
      this.info(`JavaScript bundle: ${report.join(", ")}`);
    },
    // index.html joins the bundle after generateBundle has run here
    writeBundle(_options, bundle) {
      const page = bundle["index.html"];
      if (page?.type !== "asset") this.error("index.html is missing from the build");
      const html = page.source.toString();
      const linked = new Set(html.match(/assets\/[^"]+\.(js|css)/g));
      let bytes = gzipSync(html).length;
      for (const fileName of linked) {
        const file = bundle[fileName];
        if (!file) this.error(`index.html links ${fileName}, which is not in the build`);
        bytes += gzipSync(file.type === "chunk" ? file.code : file.source).length;
      }
      const report = `${(bytes / 1000).toFixed(1)} of ${HOMEPAGE_GZIP_KB_BUDGET} kB compressed`;
      if (bytes / 1000 > HOMEPAGE_GZIP_KB_BUDGET) {
        this.error(`homepage is over budget: ${report}`);
      }
      this.info(`homepage: ${report} in ${linked.size + 1} files`);
    },
  };
}

const API = `http://localhost:${process.env.API_PORT ?? "8001"}`;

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
      "/graphql": API,
      "^/live/rail$": API,
      "/api/chat": {
        target: API,
        rewrite: (path) => path.replace(/^\/api\/chat/, "/chat"),
      },
      "/auth": API,
      "/billing": API,
    },
  },
});
