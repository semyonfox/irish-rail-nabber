import { defineConfig } from "vite-plus";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// pnpm nests copies under .pnpm, so the last node_modules segment is the package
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
  plugins: [react(), tailwindcss()],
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
          // Only MapLibre. Giving recharts or react-table their own chunk makes
          // Rolldown put React in that chunk, and the entry then preloads it.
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
