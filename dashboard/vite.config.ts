import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";
import { defineConfig } from "vite-plus";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const COMPRESSIBLE_EXTENSIONS = /\.(?:js|css|geojson|svg)$/;

function precompressAssets() {
  let outDir = "dist";
  return {
    name: "precompress-assets",
    apply: "build" as const,
    configResolved(config: { build: { outDir: string } }) {
      outDir = config.build.outDir;
    },
    closeBundle() {
      const assetsDir = join(outDir, "assets");
      let files: string[];
      try {
        files = readdirSync(assetsDir);
      } catch {
        return;
      }
      for (const file of files) {
        if (!COMPRESSIBLE_EXTENSIONS.test(file)) continue;
        const fullPath = join(assetsDir, file);
        const raw = readFileSync(fullPath);
        if (raw.byteLength < 1024) continue;
        const compressed = gzipSync(raw, { level: 9 });
        if (compressed.byteLength < raw.byteLength) {
          writeFileSync(`${fullPath}.gz`, compressed);
        }
      }
    },
  };
}

function packageName(id: string): string | null {
  const parts = id.split("node_modules/");
  const last = parts[parts.length - 1];
  if (!last || parts.length < 2) return null;
  if (last.startsWith("@")) {
    const [scope, name] = last.split("/");
    if (!scope || !name) return null;
    return `${scope}/${name}`;
  }
  const name = last.split("/")[0];
  return name || null;
}

export default defineConfig({
  plugins: [react(), tailwindcss(), precompressAssets()],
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
    chunkSizeWarningLimit: 1100,
    rollupOptions: {
      output: {
        manualChunks(id: string) {
          const name = packageName(id);
          if (name !== "maplibre-gl") return;
          return "vendor-map";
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
