import { defineConfig } from "vite-plus";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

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
          if (id.includes("node_modules/maplibre-gl")) {
            return "vendor-map";
          }
          if (id.includes("node_modules/recharts")) {
            return "vendor-charts";
          }
          if (id.includes("node_modules/@tanstack/react-table")) {
            return "vendor-table";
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
